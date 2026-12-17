# SPDX-License-Identifier: GPL-3.0-or-later
"""Fast linear-to-display rendering, custom WB/black-white levels, and film leader base sampling."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import cv2
import numpy as np

if TYPE_CHECKING:
    from studio.it8_calib import It8ColorProfile

FilmMode = Literal["positive", "color_neg", "bw_neg"]

_WB_TEMP_SCALE = 0.65
_WB_TINT_SCALE = 0.45

BLACK_POINT_MIN = -0.25
BLACK_POINT_MAX = 0.45
WHITE_POINT_MIN = 0.55
WHITE_POINT_MAX = 1.00

# Precomputed 16-bit linear -> sRGB LUT (0..1 float32, 256 KB) for 15x faster grading
# with bit-exact preview/export parity.
_LIN_GRID_16 = np.linspace(0.0, 1.0, 65536, dtype=np.float32)
_SRGB_LUT_16 = np.where(
    _LIN_GRID_16 <= 0.0031308,
    _LIN_GRID_16 * 12.92,
    1.055 * np.power(_LIN_GRID_16, 1.0 / 2.4) - 0.055,
).astype(np.float32)


def _srgb_encode_fast(linear: np.ndarray) -> np.ndarray:
    """Fast LUT-accelerated linear -> sRGB (0..1 float32)."""
    x = np.clip(linear, 0.0, 1.0)
    idx = (x * 65535.0 + 0.5).astype(np.uint16)
    return _SRGB_LUT_16[idx]


def build_levels_u8_lut(black_point: float, white_point: float) -> np.ndarray:
    """Build fused 65536-entry linear-uint16 -> sRGB-uint8 LUT with Black/White points.

    Supports negative ``black_point`` (-0.25..0.0) to lift crushed dark floors while
    keeping ``white_point`` anchored at 1.0.
    """
    bp = max(BLACK_POINT_MIN, min(0.49, float(black_point)))
    wp = max(max(0.05, bp + 0.05), min(1.0, float(white_point)))
    if abs(bp) > 1e-4 or wp < 0.9999:
        mapped = (_SRGB_LUT_16 - bp) / (wp - bp)
        return np.clip(mapped * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    return np.clip(_SRGB_LUT_16 * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)


def linear_to_u16_index(lin: np.ndarray) -> np.ndarray:
    """Quantize linear float32 (0..1) into uint16 LUT indices for ultra-fast BP/WP drag."""
    arr = np.asarray(lin, dtype=np.float32)
    clipped = np.clip(arr, 0.0, 1.0)
    return (clipped * 65535.0 + 0.5).astype(np.uint16)


def apply_levels_to_linear_u16(
    toned_u16: np.ndarray,
    black_point: float,
    white_point: float,
) -> np.ndarray:
    """Apply fused sRGB + Black/White Point LUT directly to pre-toned uint16 RGB (~12 ms @ 1280px)."""
    lut = build_levels_u8_lut(black_point, white_point)
    return lut[toned_u16]


@dataclass(frozen=True)
class ColorGrade:
    """User-adjustable color grading & film base parameters (preview + finished JPG/PNG only; never alters RAW)."""

    wb_temp: float = 0.0  # -100..+100 (cool blue <-> warm amber)
    wb_tint: float = 0.0  # -100..+100 (green <-> magenta)
    exposure_ev: float = 0.0  # -3.00..+3.00 EV
    highlights: float = 0.0  # -100..+100 (recover <-> boost highlights)
    shadows: float = 0.0  # -100..+100 (deepen <-> lift shadows)
    black_point: float = 0.0  # -0.25..+0.45 (negative lifts black floor; positive deepens blacks)
    white_point: float = 1.0  # 0.55..1.00 (display tone scale 0..1)
    film_base_rgb: tuple[float, float, float] | None = None  # linear scanner transmittance (0..1)
    film_base_locked: bool = False

    @property
    def is_neutral_grade(self) -> bool:
        return (
            abs(self.wb_temp) < 1e-3
            and abs(self.wb_tint) < 1e-3
            and abs(self.exposure_ev) < 1e-3
            and abs(self.highlights) < 1e-3
            and abs(self.shadows) < 1e-3
            and abs(self.black_point) < 1e-4
            and abs(self.white_point - 1.0) < 1e-4
        )


@dataclass(frozen=True)
class FilmLeaderSample:
    """Result of automatic film-leader (片头) detection and film-base sampling."""

    is_leader: bool
    base_rgb: tuple[float, float, float] | None
    base_area_fraction: float
    uniformity_iqr: float
    confidence: float
    reason: str


def wb_rgb_gains(wb_temp: float, wb_tint: float) -> np.ndarray:
    """Convert (-100..+100) Temp/Tint sliders into luminance-preserving linear RGB gains."""
    t = max(-100.0, min(100.0, float(wb_temp))) / 100.0
    g = max(-100.0, min(100.0, float(wb_tint))) / 100.0
    gr = 2.0 ** (+_WB_TEMP_SCALE * t + 0.5 * _WB_TINT_SCALE * g)
    gg = 2.0 ** (-0.5 * _WB_TINT_SCALE * g)
    gb = 2.0 ** (-_WB_TEMP_SCALE * t + 0.5 * _WB_TINT_SCALE * g)
    luma = 0.2126 * gr + 0.7152 * gg + 0.0722 * gb
    if luma <= 1e-6:
        return np.ones(3, dtype=np.float32)
    return np.array([gr / luma, gg / luma, gb / luma], dtype=np.float32)


def wb_from_neutral_rgb(r: float, g: float, b: float) -> tuple[float, float]:
    """Compute exact (wb_temp, wb_tint) sliders that neutralize a pre-WB linear RGB sample."""
    sr = max(1e-4, float(r))
    sg = max(1e-4, float(g))
    sb = max(1e-4, float(b))
    temp_val = math.log2(sb / sr) / (2.0 * _WB_TEMP_SCALE) * 100.0
    tint_val = math.log2(sg / math.sqrt(sr * sb)) / _WB_TINT_SCALE * 100.0
    return (
        max(-100.0, min(100.0, float(temp_val))),
        max(-100.0, min(100.0, float(tint_val))),
    )


def _srgb_encode(linear: np.ndarray) -> np.ndarray:
    x = np.clip(linear, 0.0, 1.0)
    return np.where(x <= 0.0031308, x * 12.92, 1.055 * np.power(x, 1.0 / 2.4) - 0.055)


def _interior_slice(h: int, w: int, margin: float = 0.06) -> tuple[slice, slice]:
    my = max(1, int(h * margin))
    mx = max(1, int(w * margin))
    if h - 2 * my < 16 or w - 2 * mx < 16:
        return slice(0, h), slice(0, w)
    return slice(my, h - my), slice(mx, w - mx)


def compute_base_linear_positive(
    rgb16: np.ndarray,
    mode: FilmMode = "positive",
    *,
    auto_levels: bool = True,
    icc_profile: It8ColorProfile | None = None,
    film_base_rgb: tuple[float, float, float] | None = None,
    film_base_locked: bool = False,
) -> np.ndarray:
    """Stage 1: Convert 16-bit linear scanner RGB into pre-grade linear positive (float32 0..1).

    Caching this output allows real-time 60fps WB / Black-Point / White-Point dragging
    and zero-feedback-loop eyedropper picking.
    """
    arr = np.asarray(rgb16, dtype=np.float32) / 65535.0
    h, w = arr.shape[:2]
    ys, xs = _interior_slice(h, w, margin=0.07)
    roi = arr[ys, xs]

    if mode == "positive":
        if icc_profile is not None:
            lin = icc_profile.apply_to_linear_rgb(arr)
        elif auto_levels:
            lo = np.percentile(roi, 0.3, axis=(0, 1)).astype(np.float32)
            hi = np.percentile(roi, 99.7, axis=(0, 1)).astype(np.float32)
            lo_scalar = float(np.min(lo))
            hi_scalar = max(float(np.max(hi)), lo_scalar + 0.05)
            lin = (arr - lo_scalar) / (hi_scalar - lo_scalar)
        else:
            lin = arr
    elif mode == "color_neg":
        eps = 1e-4
        use_locked = bool(film_base_locked and film_base_rgb is not None)
        if use_locked and film_base_rgb is not None:
            base = np.maximum(np.asarray(film_base_rgb, dtype=np.float32), 0.02)
        else:
            # Exclude empty white open-light scanner slots (no film) when estimating orange C-41 base
            open_light = (roi.min(axis=2) > 0.92) & ((roi.max(axis=2) - roi.min(axis=2)) < 0.08)
            film_px = roi[~open_light]
            src_base = film_px if len(film_px) >= 64 else roi.reshape(-1, 3)
            base = np.maximum(np.percentile(src_base, 99.0, axis=0).astype(np.float32), 0.02)
        norm_t = np.clip(arr / base[None, None, :], eps, 1.0)
        dens = -np.log10(norm_t)
        dens_roi = dens[ys, xs]
        # Exclude completely opaque black plastic holder pixels (< 1.5% transmittance)
        # so uncropped film borders never blow up D_max to 4.0 and crush image brightness.
        valid_roi = roi.max(axis=2) >= 0.015
        sample_dens = dens_roi[valid_roi] if int(np.count_nonzero(valid_roi)) >= 64 else dens_roi.reshape(-1, 3)
        if use_locked:
            # Film base (D = 0) is physically anchored by the locked leader/rebate sample;
            # normalize each channel's D_max (compensated for C-41 R/G/B dye slope differences)
            # from the physical base floor to keep highlights clean and roll color consistent.
            d_lo = np.clip(np.percentile(sample_dens, 0.5, axis=0).astype(np.float32), 0.0, 0.08)
            d_hi_ch = np.percentile(sample_dens, 99.5, axis=0).astype(np.float32)
            d_hi_mean = float(np.mean(d_hi_ch))
            d_hi = 0.85 * d_hi_ch + 0.15 * d_hi_mean
            span = np.maximum(d_hi - d_lo, 0.18)
            norm_d = np.clip((dens - d_lo[None, None, :]) / span[None, None, :], 0.0, 1.0)
        else:
            d_lo = np.percentile(sample_dens, 0.5, axis=0).astype(np.float32)
            d_hi = np.percentile(sample_dens, 99.5, axis=0).astype(np.float32)
            span = np.maximum(d_hi - d_lo, 0.15)
            norm_d = np.clip((dens - d_lo[None, None, :]) / span[None, None, :], 0.0, 1.0)
        lin = np.power(norm_d, 1.55)
    elif mode == "bw_neg":
        gray = arr.mean(axis=2)
        g_roi = gray[ys, xs]
        if film_base_locked and film_base_rgb is not None:
            base = max(float(np.mean(film_base_rgb)), 0.02)
        else:
            base = max(float(np.percentile(g_roi, 99.0)), 0.02)
        dens = -np.log10(np.clip(gray / base, 1e-4, 1.0))
        d_roi = dens[ys, xs]
        valid_g = g_roi >= 0.015
        sample_g = d_roi[valid_g] if int(np.count_nonzero(valid_g)) >= 64 else d_roi.ravel()
        d_lo = float(np.percentile(sample_g, 0.5))
        d_hi = max(float(np.percentile(sample_g, 99.5)), d_lo + 0.15)
        norm_d = np.clip((dens - d_lo) / (d_hi - d_lo), 0.0, 1.0)
        lin_g = np.power(norm_d, 1.55)
        lin = np.stack([lin_g, lin_g, lin_g], axis=-1)
    else:
        lin = arr

    return np.clip(lin, 0.0, 1.0).astype(np.float32)


def apply_linear_tone(
    base_lin: np.ndarray,
    grade: ColorGrade | None = None,
    *,
    exposure_ev: float = 0.0,
) -> np.ndarray:
    """Apply White Balance, Exposure (EV), Highlights, and Shadows in float32 linear light."""
    lin = np.asarray(base_lin, dtype=np.float32)
    if grade is not None and (abs(grade.wb_temp) > 1e-3 or abs(grade.wb_tint) > 1e-3):
        gains = wb_rgb_gains(grade.wb_temp, grade.wb_tint)
        lin = lin * gains[None, None, :]

    total_ev = float(exposure_ev) + (float(grade.exposure_ev) if grade is not None else 0.0)
    if abs(total_ev) > 1e-3:
        lin = lin * float(2.0 ** max(-3.5, min(3.5, total_ev)))

    hi = max(-100.0, min(100.0, float(grade.highlights))) / 100.0 if grade is not None else 0.0
    sh = max(-100.0, min(100.0, float(grade.shadows))) / 100.0 if grade is not None else 0.0
    if abs(hi) > 1e-3 or abs(sh) > 1e-3:
        y = np.maximum(0.0, 0.2126 * lin[:, :, 0] + 0.7152 * lin[:, :, 1] + 0.0722 * lin[:, :, 2])
        s = _srgb_encode_fast(y)
        ev_shift = np.zeros_like(y, dtype=np.float32)

        if abs(sh) > 1e-3:
            w_sh = np.square(1.0 - s) * (1.0 - 0.5 * s)
            toe = np.clip(s / 0.06, 0.25, 1.0)
            ev_shift += (1.65 * sh) * w_sh * toe

        if abs(hi) > 1e-3:
            w_hi = np.power(np.clip((s - 0.32) / 0.68, 0.0, 1.0), 1.65)
            if hi < 0.0:
                w_hi = np.where(y > 1.0, 1.0, w_hi)
                ev_shift += (1.55 * hi) * w_hi
            else:
                ev_shift += (1.05 * hi) * w_hi

        gain = np.power(2.0, ev_shift).astype(np.float32)
        lin = lin * gain[:, :, None]

    return lin


def apply_color_grade_to_linear(
    base_lin: np.ndarray,
    grade: ColorGrade | None = None,
    *,
    exposure_ev: float = 0.0,
) -> np.ndarray:
    """Stage 2: Apply linear WB + Exposure/Highlights/Shadows + fused sRGB & Black/White Point -> uint8 RGB."""
    lin = apply_linear_tone(base_lin, grade=grade, exposure_ev=exposure_ev)
    bp = float(grade.black_point) if grade is not None else 0.0
    wp = float(grade.white_point) if grade is not None else 1.0
    return apply_levels_to_linear_u16(linear_to_u16_index(lin), bp, wp)


def render_film_preview(
    rgb16: np.ndarray,
    mode: FilmMode = "positive",
    *,
    auto_levels: bool = True,
    exposure_ev: float = 0.0,
    icc_profile: It8ColorProfile | None = None,
    grade: ColorGrade | None = None,
) -> np.ndarray:
    """Render 16-bit linear scanner RGB into an 8-bit sRGB display image."""
    base_lin = compute_base_linear_positive(
        rgb16,
        mode=mode,
        auto_levels=auto_levels,
        icc_profile=icc_profile,
        film_base_rgb=grade.film_base_rgb if grade is not None else None,
        film_base_locked=grade.film_base_locked if grade is not None else False,
    )
    return apply_color_grade_to_linear(base_lin, grade=grade, exposure_ev=exposure_ev)


def suggest_auto_levels(
    base_lin: np.ndarray,
    grade: ColorGrade,
    *,
    crop_norm: tuple[float, float, float, float] | None = None,
    crop_rects: list[tuple[float, float, float, float]] | None = None,
) -> tuple[float, float]:
    """Compute clean (black_point, white_point) in 0..1 sRGB space from active ROI(s)."""
    lin = apply_linear_tone(base_lin, grade=grade)
    srgb = _srgb_encode(lin)
    h, w = srgb.shape[:2]
    rects = crop_rects if crop_rects else ([crop_norm] if crop_norm is not None else None)
    if rects:
        chunks = []
        for rect in rects:
            x0 = max(0, min(w - 2, int(round(rect[0] * w))))
            y0 = max(0, min(h - 2, int(round(rect[1] * h))))
            x1 = max(x0 + 2, min(w, int(round(rect[2] * w))))
            y1 = max(y0 + 2, min(h, int(round(rect[3] * h))))
            patch = srgb[y0:y1, x0:x1]
            if patch.size >= 16:
                chunks.append(patch.reshape(-1, 3))
        if not chunks:
            return (0.0, 1.0)
        flat = np.concatenate(chunks, axis=0)
    else:
        ys, xs = _interior_slice(h, w, margin=0.06)
        flat = srgb[ys, xs].reshape(-1, 3)
    if len(flat) < 64:
        return (0.0, 1.0)
    luma = 0.2126 * flat[:, 0] + 0.7152 * flat[:, 1] + 0.0722 * flat[:, 2]
    bp = float(np.percentile(luma, 0.35))
    wp = float(np.percentile(luma, 99.65))
    bp = max(0.0, min(0.45, round(bp, 3)))
    wp = max(bp + 0.12, min(1.0, round(wp, 3)))
    return (bp, wp)


def sample_film_base_at_point(
    rgb16: np.ndarray,
    nx: float,
    ny: float,
    *,
    radius_px: int = 6,
) -> tuple[float, float, float]:
    """Sample median linear scanner RGB (0..1) around normalized point (nx, ny)."""
    arr = np.asarray(rgb16, dtype=np.float32) / 65535.0
    h, w = arr.shape[:2]
    cx = max(0, min(w - 1, int(round(nx * (w - 1)))))
    cy = max(0, min(h - 1, int(round(ny * (h - 1)))))
    r = max(1, int(radius_px))
    patch = arr[max(0, cy - r) : min(h, cy + r + 1), max(0, cx - r) : min(w, cx + r + 1)]
    med = np.median(patch.reshape(-1, 3), axis=0)
    return (
        float(np.clip(med[0], 0.02, 1.0)),
        float(np.clip(med[1], 0.02, 1.0)),
        float(np.clip(med[2], 0.02, 1.0)),
    )


def detect_film_leader_base(
    rgb16: np.ndarray,
    *,
    ir16: np.ndarray | None = None,
    film_mode: FilmMode = "color_neg",
) -> FilmLeaderSample:
    """Detect whether ``rgb16`` is an unexposed film leader (片头) and sample its film-base RGB.

    Handles:
    - Full unexposed clear leader / tail frame (uniform orange C-41 mask or clear B&W base)
    - Half-fogged 35mm leader (dense dark daylight-exposed tip + uniform clear base)
    - Cut-tongue leader (open white light slot + uniform clear orange base)
    Rejects normal exposed photographs (even frames with large smooth skies) to avoid false locks.
    """
    arr = np.asarray(rgb16, dtype=np.float32) / 65535.0
    h, w = arr.shape[:2]
    if h < 16 or w < 16:
        return FilmLeaderSample(False, None, 0.0, 1.0, 0.0, "图像尺寸过小")

    # Downsample to ~320px wide for fast, noise-resistant spatial analysis
    scale = min(1.0, 320.0 / float(max(h, w)))
    if scale < 0.99:
        sw = max(32, int(round(w * scale)))
        sh = max(32, int(round(h * scale)))
        small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
        small_ir = (
            cv2.resize(np.asarray(ir16, dtype=np.float32) / 65535.0, (sw, sh), interpolation=cv2.INTER_AREA)
            if ir16 is not None
            else None
        )
    else:
        small = arr.copy()
        small_ir = np.asarray(ir16, dtype=np.float32) / 65535.0 if ir16 is not None else None

    # Ignore outermost 5% holder margin
    ys, xs = _interior_slice(small.shape[0], small.shape[1], margin=0.05)
    roi = small[ys, xs]
    roi_ir = small_ir[ys, xs] if small_ir is not None else None
    rh, rw = roi.shape[:2]
    total_px = float(rh * rw)

    ch_max = roi.max(axis=2)
    ch_min = roi.min(axis=2)
    luma = 0.2126 * roi[:, :, 0] + 0.7152 * roi[:, :, 1] + 0.0722 * roi[:, :, 2]

    # Classify non-base zones:
    # 1) Opaque plastic holder or totally daylight-fogged black leader tip
    dark_mask = ch_max < 0.085
    # 2) Pure open scanner light (sprocket hole / empty slot outside cut leader tongue)
    open_light_mask = (ch_min > 0.91) & ((ch_max - ch_min) < 0.09)
    # 3) Candidate film pixels
    film_mask = (~dark_mask) & (~open_light_mask)
    if roi_ir is not None and np.any(film_mask):
        ir_vals = roi_ir[film_mask]
        ir_floor = float(np.percentile(ir_vals, 10.0)) * 0.75
        film_mask = film_mask & (roi_ir >= ir_floor)

    film_count = int(np.count_nonzero(film_mask))
    if film_count < int(total_px * 0.08):
        return FilmLeaderSample(False, None, 0.0, 1.0, 0.0, "有效胶片面积不足，未检测到片基")

    # Local 5x5 standard deviation across RGB channels to find genuinely flat unexposed base
    mean_rgb = cv2.blur(roi, (5, 5))
    mean_sq = cv2.blur(roi * roi, (5, 5))
    var_rgb = np.maximum(0.0, mean_sq - mean_rgb * mean_rgb)
    local_std = np.sqrt(var_rgb.mean(axis=2))

    # For color negatives, C-41 orange mask absorbs blue strongly (R > B * 1.10);
    # keep neutral open-light / non-mask highlights excluded.
    if film_mode == "color_neg":
        color_ok = (roi[:, :, 0] > roi[:, :, 2] * 1.08) & (roi[:, :, 0] >= roi[:, :, 1] * 0.95)
    else:
        color_ok = np.ones((rh, rw), dtype=bool)

    flat_film = film_mask & color_ok & (local_std < 0.022)
    if np.count_nonzero(flat_film) < 32:
        # Fallback sample for manual button: upper-brightest valid film pixels
        cand = roi[film_mask & color_ok] if np.any(film_mask & color_ok) else roi[film_mask]
        hi_cut = float(np.percentile(cand.mean(axis=1), 92.0))
        bright = cand[cand.mean(axis=1) >= hi_cut]
        med = np.median(bright, axis=0) if len(bright) else np.median(cand, axis=0)
        return FilmLeaderSample(
            is_leader=False,
            base_rgb=(float(np.clip(med[0], 0.02, 1.0)), float(np.clip(med[1], 0.02, 1.0)), float(np.clip(med[2], 0.02, 1.0))),
            base_area_fraction=0.0,
            uniformity_iqr=1.0,
            confidence=0.0,
            reason="画面细节丰富，判定为正常照片而非片头",
        )

    # Unexposed film base is the brightest uniform transmittance plateau on a negative
    flat_luma = luma[flat_film]
    top_luma = float(np.percentile(flat_luma, 90.0))
    plateau_mask = flat_film & (np.abs(luma - top_luma) <= max(0.06, top_luma * 0.14))

    # Extract the largest contiguous connected component of the bright uniform plateau
    n_lbl, labels, stats, _ = cv2.connectedComponentsWithStats(plateau_mask.astype(np.uint8), connectivity=8)
    if n_lbl <= 1:
        return FilmLeaderSample(False, None, 0.0, 1.0, 0.0, "未找到连续均匀片基区域")
    largest_id = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    comp_mask = labels == largest_id
    comp_area = int(stats[largest_id, cv2.CC_STAT_AREA])
    base_frac = comp_area / total_px

    comp_pixels = roi[comp_mask]
    med = np.median(comp_pixels, axis=0)
    p25 = np.percentile(comp_pixels, 25.0, axis=0)
    p75 = np.percentile(comp_pixels, 75.0, axis=0)
    iqr_rgb = float(np.max(p75 - p25))
    base_rgb = (
        float(np.clip(med[0], 0.02, 1.0)),
        float(np.clip(med[1], 0.02, 1.0)),
        float(np.clip(med[2], 0.02, 1.0)),
    )

    # Compute fraction of interior that is "non-scene" (base + fogged dark tip + open light slot)
    dark_frac = float(np.count_nonzero(dark_mask)) / total_px
    open_frac = float(np.count_nonzero(open_light_mask)) / total_px
    non_scene_frac = base_frac + dark_frac + open_frac

    # Global flatness check across ALL film pixels:
    # A real leader has either mostly uniform base, or uniform base + dark fogged tip / open slot.
    # A normal photo with a bright sky has rich midtone scene content occupying >22% of the frame,
    # and its sky still has larger gradient/color spread than pure film base.
    film_std_med = float(np.median(local_std[film_mask]))
    film_luma_p10, film_luma_p90 = np.percentile(luma[film_mask], [10.0, 90.0])
    film_luma_span = float(film_luma_p90 - film_luma_p10)

    is_full_blank = base_frac >= 0.58 and iqr_rgb <= 0.045 and film_luma_span <= 0.16 and film_std_med <= 0.015
    is_partial_leader = (
        base_frac >= 0.28
        and non_scene_frac >= 0.80
        and iqr_rgb <= 0.040
        and (dark_frac >= 0.12 or open_frac >= 0.08)
    )
    # Require realistic clear-base transmittance (not heavily exposed dark negative)
    transmittance_ok = (base_rgb[0] >= 0.28) if film_mode == "color_neg" else (float(np.mean(base_rgb)) >= 0.28)
    is_leader = bool((is_full_blank or is_partial_leader) and transmittance_ok)

    if is_leader:
        conf = min(1.0, 0.55 + 0.45 * base_frac - 4.0 * iqr_rgb)
        kind = "半曝光片头" if (is_partial_leader and not is_full_blank) else "空白片头/片基"
        reason = f"已识别{kind}（均匀片基占 {int(round(base_frac * 100))}%）"
    else:
        conf = 0.0
        reason = f"判定为正常影像画面（均匀区 {int(round(base_frac * 100))}%，动态跨度 {film_luma_span:.2f}）"

    return FilmLeaderSample(
        is_leader=is_leader,
        base_rgb=base_rgb,
        base_area_fraction=float(base_frac),
        uniformity_iqr=float(iqr_rgb),
        confidence=float(max(0.0, conf)),
        reason=reason,
    )


def render_ir_preview(ir16: np.ndarray) -> np.ndarray:
    """Render 16-bit IR grayscale plane into high-contrast 8-bit RGB preview."""
    arr = np.asarray(ir16, dtype=np.float32)
    if arr.ndim == 3:
        arr = arr[:, :, 0]
    p1 = float(np.percentile(arr, 1.0))
    p995 = max(float(np.percentile(arr, 99.5)), p1 + 10.0)
    norm = np.clip((arr - p1) / (p995 - p1), 0.0, 1.0)
    g = np.clip(np.rint(np.power(norm, 0.85) * 255.0), 0, 255).astype(np.uint8)
    return np.stack([g, g, g], axis=-1)


def render_mask_overlay(base_rgb8: np.ndarray, mask_u8: np.ndarray) -> np.ndarray:
    """Overlay detected IR dust mask in vivid vermilion red on top of preview RGB8."""
    out = base_rgb8.copy()
    m = mask_u8 > 0
    if not np.any(m):
        return out
    out[m, 0] = np.clip(out[m, 0].astype(np.float32) * 0.28 + 255.0 * 0.72, 0, 255).astype(np.uint8)
    out[m, 1] = np.clip(out[m, 1].astype(np.float32) * 0.28 + 59.0 * 0.72, 0, 255).astype(np.uint8)
    out[m, 2] = np.clip(out[m, 2].astype(np.float32) * 0.28 + 48.0 * 0.72, 0, 255).astype(np.uint8)
    return out
