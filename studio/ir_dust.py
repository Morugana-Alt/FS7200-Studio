# SPDX-License-Identifier: GPL-3.0-or-later
"""16-bit linear infrared (ICE) automatic dust & scratch removal.

Combines proven open-source techniques for film scanners:
- Silver B&W safety detection via ``pyopticfilm.image.infrared_tracks_image``.
- Opaque film-holder / slide-mount exclusion so dark borders stay untouched.
- Morphological-closing local background ratio (robust to LED falloff and thick fibers).
- Visible-to-IR dye crosstalk decontamination (adapted from NegPy's retouch logic).
- Robust MAD noise-adaptive hysteresis defect segmentation.
- Per-component tile-based 32-bit float Telea inpainting (``cv2.inpaint``) with
  feathered boundary blending — full 16-bit precision with zero 8-bit quantization.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import cv2
import numpy as np

from pyopticfilm.image import infrared_tracks_image


@dataclass(frozen=True)
class IrDustResult:
    """Output of automatic IR dust & scratch removal."""

    cleaned_rgb: np.ndarray
    mask: np.ndarray  # HxW uint8, 255 = repaired defect
    defect_pixels: int
    live_pixels: int
    coverage: float  # defect_pixels / max(live_pixels, 1)
    component_count: int
    skipped_silver_film: bool = False
    excessive_coverage: bool = False
    crosstalk_slope: float = 0.0
    elapsed_s: float = 0.0


def _odd(n: int, lo: int = 3, hi: int = 65) -> int:
    v = max(lo, min(hi, int(round(n))))
    return v if (v % 2 == 1) else v + 1


def _compute_live_mask(ir_norm: np.ndarray) -> np.ndarray:
    """Identify transparent film pixels, excluding opaque plastic holder/mount borders."""
    h, w = ir_norm.shape
    # Solid opaque mounts/holders stay dark (<0.28) across a broad region,
    # whereas dust specks are narrow and get removed by morphological opening.
    dark = (ir_norm < 0.28).astype(np.uint8)
    open_k = _odd(min(h, w) * 0.025, lo=15, hi=55)
    kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_k, open_k))
    solid_mount = cv2.morphologyEx(dark, cv2.MORPH_OPEN, kernel_open)

    # Dilate solid mounts past their optical shadow/penumbra edge (~1.1% of short side).
    margin_px = _odd(min(h, w) * 0.018, lo=11, hi=45)
    kernel_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (margin_px, margin_px))
    mount_zone = cv2.dilate(solid_mount, kernel_dil, iterations=1)

    live = mount_zone == 0
    if int(live.sum()) < int(0.05 * h * w):
        return np.ones((h, w), dtype=bool)
    return live


def _local_ir_ratio(ir_norm: np.ndarray, live: np.ndarray) -> np.ndarray:
    """Compute local clean-film IR transmission ratio (<= 1.0 at dust/scratches)."""
    h, w = ir_norm.shape
    # Downscale background estimation when huge (e.g. 7200 dpi) for speed.
    max_work = 1800
    scale = min(1.0, max_work / float(max(h, w)))
    if scale < 1.0:
        ww = max(64, int(round(w * scale)))
        wh = max(64, int(round(h * scale)))
        ir_work = cv2.resize(ir_norm, (ww, wh), interpolation=cv2.INTER_AREA)
    else:
        ir_work = ir_norm

    win = _odd(max(ir_work.shape) / 60.0, lo=11, hi=37)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (win, win))
    # Morphological closing fills dark dust/hairs up to local clean-film transmittance.
    bg_work = cv2.morphologyEx(ir_work, cv2.MORPH_CLOSE, kernel)
    sigma = max(2.0, win * 0.45)
    bg_work = cv2.GaussianBlur(bg_work, (0, 0), sigmaX=sigma, borderType=cv2.BORDER_REPLICATE)

    if scale < 1.0:
        bg = cv2.resize(bg_work, (w, h), interpolation=cv2.INTER_LINEAR)
    else:
        bg = bg_work

    ratio = np.ones((h, w), dtype=np.float32)
    valid = live & (bg > 0.03)
    ratio[valid] = np.clip(ir_norm[valid] / bg[valid], 0.0, 1.5)
    return ratio


def _decontaminate_crosstalk(
    ratio: np.ndarray,
    rgb_f: np.ndarray,
    live: np.ndarray,
) -> tuple[np.ndarray, float]:
    """Remove mild visible-dye ghosting from IR ratio via clean-pixel log regression."""
    h, w = ratio.shape
    vis = rgb_f.mean(axis=2)
    win = _odd(max(h, w) / 60.0, lo=11, hi=37)
    vis_bg = cv2.GaussianBlur(vis, (0, 0), sigmaX=max(2.0, win * 0.45), borderType=cv2.BORDER_REPLICATE)
    vis_ratio = np.clip(vis / np.maximum(vis_bg, 1e-3), 0.15, 2.0)

    live_idx = np.flatnonzero(live)
    if live_idx.size < 500:
        return ratio, 0.0

    # Subsample up to 80k pixels for fast regression.
    if live_idx.size > 80_000:
        step = max(1, live_idx.size // 80_000)
        live_idx = live_idx[::step]

    r_s = ratio.ravel()[live_idx]
    v_s = vis_ratio.ravel()[live_idx]
    # Trim bottom 10% IR dips (dust) and bright glare outliers.
    lo_r = float(np.percentile(r_s, 10))
    clean = (r_s >= lo_r) & (r_s <= 1.15) & (v_s >= 0.2) & (v_s <= 1.8)
    if int(clean.sum()) < 200:
        return ratio, 0.0

    lx = np.log(v_s[clean])
    ly = np.log(np.maximum(r_s[clean], 1e-4))
    vx = float(np.var(lx))
    if vx < 1e-4:
        return ratio, 0.0

    cov = float(np.mean((lx - lx.mean()) * (ly - ly.mean())))
    slope = float(np.clip(cov / vx, 0.0, 0.45))
    if slope < 0.025:
        return ratio, 0.0

    out = ratio.copy()
    out[live] = np.clip(ratio[live] / np.power(vis_ratio[live], slope), 0.0, 1.5)
    return out, slope


def _inpaint_tiled_float32(
    rgb_f: np.ndarray,
    mask_u8: np.ndarray,
    *,
    radius: float,
    feather_px: float,
) -> tuple[np.ndarray, int]:
    """Inpaint only bounding boxes of defect clusters in full float32 precision."""
    h, w, _ = rgb_f.shape
    num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask_u8, connectivity=8)
    if num_labels <= 1:
        return rgb_f, 0

    out = rgb_f.copy()
    # Group nearby tiny specks into merged tile boxes to minimize OpenCV call overhead.
    tile_size = 512
    pad = max(20, int(round(radius * 4 + feather_px * 3 + 8)))
    dirty_tiles: set[tuple[int, int]] = set()
    for lbl in range(1, num_labels):
        x = int(stats[lbl, cv2.CC_STAT_LEFT])
        y = int(stats[lbl, cv2.CC_STAT_TOP])
        bw = int(stats[lbl, cv2.CC_STAT_WIDTH])
        bh = int(stats[lbl, cv2.CC_STAT_HEIGHT])
        tx0, tx1 = x // tile_size, (x + bw - 1) // tile_size
        ty0, ty1 = y // tile_size, (y + bh - 1) // tile_size
        for ty in range(ty0, ty1 + 1):
            for tx in range(tx0, tx1 + 1):
                dirty_tiles.add((tx, ty))

    for tx, ty in dirty_tiles:
        cx0 = tx * tile_size
        cy0 = ty * tile_size
        cx1 = min(w, cx0 + tile_size)
        cy1 = min(h, cy0 + tile_size)

        x0 = max(0, cx0 - pad)
        y0 = max(0, cy0 - pad)
        x1 = min(w, cx1 + pad)
        y1 = min(h, cy1 + pad)

        sub_mask = mask_u8[y0:y1, x0:x1]
        if not np.any(sub_mask):
            continue

        # Feather alpha slightly on the outer rim while keeping core at 1.0.
        if feather_px > 0.1:
            alpha = cv2.GaussianBlur(
                sub_mask.astype(np.float32) / 255.0,
                (0, 0),
                sigmaX=feather_px,
                borderType=cv2.BORDER_REPLICATE,
            )
            alpha = np.maximum(alpha, (sub_mask > 0).astype(np.float32))
            alpha = np.clip(alpha, 0.0, 1.0)
        else:
            alpha = (sub_mask > 0).astype(np.float32)

        # Slice inside core tile region to write back without double-blending overlaps.
        ry0, ry1 = cy0 - y0, cy1 - y0
        rx0, rx1 = cx0 - x0, cx1 - x0
        a_core = alpha[ry0:ry1, rx0:rx1]
        if not np.any(a_core > 0):
            continue

        for c in range(3):
            plane = np.ascontiguousarray(rgb_f[y0:y1, x0:x1, c], dtype=np.float32)
            filled = cv2.inpaint(plane, sub_mask, float(radius), cv2.INPAINT_TELEA)
            orig_core = rgb_f[cy0:cy1, cx0:cx1, c]
            fill_core = filled[ry0:ry1, rx0:rx1]
            out[cy0:cy1, cx0:cx1, c] = orig_core * (1.0 - a_core) + fill_core * a_core

    return out, num_labels - 1


def remove_ir_dust(
    rgb16: np.ndarray,
    ir16: np.ndarray,
    *,
    strength: float = 0.55,
    dpi: int | None = None,
    force: bool = False,
    max_coverage: float = 0.15,
) -> IrDustResult:
    """Detect and repair dust & scratches in 16-bit linear RGB using the aligned IR plane.

    Args:
        rgb16: ``(H, W, 3)`` uint16 linear RGB scan.
        ir16: ``(H, W)`` uint16 infrared plane aligned to ``rgb16``.
        strength: Sensitivity in ``[0.0, 1.0]`` (0.0 conservative, 0.55 standard, 1.0 aggressive).
        dpi: Optional scan DPI for resolution-aware halo padding & inpaint radius.
        force: Bypass silver B&W film safety detection when ``True``.
        max_coverage: Abort repair if mask exceeds this fraction of live film area.
    """
    t0 = time.perf_counter()
    rgb = np.asarray(rgb16, dtype=np.uint16)
    ir = np.asarray(ir16, dtype=np.uint16)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError(f"Expected HxWx3 RGB array, got {rgb.shape}")
    if ir.ndim == 3:
        ir = ir[:, :, 0]
    if ir.shape != rgb.shape[:2]:
        ir = cv2.resize(ir, (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_LINEAR)

    h, w = ir.shape
    strength = float(np.clip(strength, 0.0, 1.0))

    # 1. Silver B&W safety guard (built-in pyopticfilm detector).
    if not force and infrared_tracks_image(rgb, ir):
        return IrDustResult(
            cleaned_rgb=rgb.copy(),
            mask=np.zeros((h, w), dtype=np.uint8),
            defect_pixels=0,
            live_pixels=h * w,
            coverage=0.0,
            component_count=0,
            skipped_silver_film=True,
            elapsed_s=time.perf_counter() - t0,
        )

    # 2. Normalize IR and locate live transparent film interior.
    p995 = float(np.percentile(ir, 99.5))
    if p995 <= 1.0:
        return IrDustResult(
            cleaned_rgb=rgb.copy(),
            mask=np.zeros((h, w), dtype=np.uint8),
            defect_pixels=0,
            live_pixels=0,
            coverage=0.0,
            component_count=0,
            elapsed_s=time.perf_counter() - t0,
        )
    ir_norm = np.clip(ir.astype(np.float32) / p995, 0.0, 1.5)
    live = _compute_live_mask(ir_norm)
    live_pixels = int(live.sum())

    # 3. Local clean-background ratio + dye crosstalk decontamination.
    ratio = _local_ir_ratio(ir_norm, live)
    rgb_f = rgb.astype(np.float32)
    ratio, xtalk = _decontaminate_crosstalk(ratio, rgb_f, live)

    # Re-center clean-film median to 1.0 and measure robust MAD noise sigma.
    live_vals = ratio[live]
    med = float(np.median(live_vals))
    if med > 1e-4:
        ratio = np.where(live, ratio / med, 1.0)
        live_vals = ratio[live]
    sigma = max(1.4826 * float(np.median(np.abs(live_vals - 1.0))), 0.004)

    # 4. Adaptive threshold + hysteresis segmentation.
    # strength 0.0 -> k=8.5, min_dip=0.090 | 0.55 -> k=4.8, min_dip=0.036 | 1.0 -> k=2.8, min_dip=0.016
    seed_k = 8.5 - 5.7 * strength
    min_dip = 0.090 * (0.18 ** strength)
    seed_dip = max(seed_k * sigma, min_dip)
    grow_dip = max(seed_dip * 0.45, 2.2 * sigma)

    dip = np.where(live, 1.0 - ratio, 0.0)
    seed_mask = dip >= seed_dip
    grow_mask = (dip >= grow_dip).astype(np.uint8)

    if not np.any(seed_mask):
        return IrDustResult(
            cleaned_rgb=rgb.copy(),
            mask=np.zeros((h, w), dtype=np.uint8),
            defect_pixels=0,
            live_pixels=live_pixels,
            coverage=0.0,
            component_count=0,
            crosstalk_slope=xtalk,
            elapsed_s=time.perf_counter() - t0,
        )

    # Keep only grow components that contain at least one strong seed pixel.
    num_g, labels_g = cv2.connectedComponents(grow_mask, connectivity=8)
    seeded_labels = np.unique(labels_g[seed_mask])
    seeded_labels = seeded_labels[seeded_labels > 0]
    keep_lut = np.zeros(num_g, dtype=np.uint8)
    keep_lut[seeded_labels] = 255
    mask_u8 = keep_lut[labels_g]

    # Resolution-scaled soft halo dilation (catches optical diffraction skirt).
    eff_dpi = dpi if dpi else max(900, int(round(max(h, w) / 1.42)))
    halo_px = 1 if eff_dpi <= 1800 else (2 if eff_dpi <= 3600 else 3)
    if halo_px > 0:
        dk = 2 * halo_px + 1
        dil_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dk, dk))
        mask_u8 = cv2.dilate(mask_u8, dil_kernel, iterations=1)
        mask_u8[~live] = 0

    defect_pixels = int(np.count_nonzero(mask_u8))
    coverage = defect_pixels / float(max(live_pixels, 1))

    # 5. Coverage safety cap (prevents wiping out misaligned or unsupported film).
    if coverage > max_coverage and not force:
        return IrDustResult(
            cleaned_rgb=rgb.copy(),
            mask=mask_u8,
            defect_pixels=defect_pixels,
            live_pixels=live_pixels,
            coverage=coverage,
            component_count=int(seeded_labels.size),
            excessive_coverage=True,
            crosstalk_slope=xtalk,
            elapsed_s=time.perf_counter() - t0,
        )

    # 6. Full float32 linear Telea inpainting with feathered edges.
    inpaint_radius = 2.6 if eff_dpi <= 1800 else (4.0 if eff_dpi <= 3600 else 5.5)
    feather = 0.55 if eff_dpi <= 1800 else 0.85
    repaired_f, comp_count = _inpaint_tiled_float32(
        rgb_f,
        mask_u8,
        radius=inpaint_radius,
        feather_px=feather,
    )
    cleaned_u16 = np.clip(np.rint(repaired_f), 0, 65535).astype(np.uint16)

    return IrDustResult(
        cleaned_rgb=cleaned_u16,
        mask=mask_u8,
        defect_pixels=defect_pixels,
        live_pixels=live_pixels,
        coverage=coverage,
        component_count=comp_count,
        crosstalk_slope=xtalk,
        elapsed_s=time.perf_counter() - t0,
    )
