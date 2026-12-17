# SPDX-License-Identifier: GPL-3.0-or-later
"""Automatic 35mm film/slide border detection, half-frame dual boxes, and 16-bit geometry transforms.

Combines:
- Display-space clipped white/black border detection (catches tilted white borders in
  inverted color/B&W negative previews as well as black slide mounts in positives).
- IR-assisted opaque mount detection when an aligned infrared plane is present.
- Negative clear-base rebate trimming.
- NegPy-inspired half-frame center gutter detection returning two independent frame boxes.
- Full 16-bit precision rotation (90° + free straighten angle), horizontal/vertical flip,
  axis-aligned lossless cropping, and free 4-corner perspective rectification.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from studio.film_preview import FilmMode, render_film_preview

Quad = tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]


@dataclass(frozen=True)
class GeometryTransform:
    """Global non-destructive orientation & straighten settings."""

    rot90_steps: int = 0  # 0, 1, 2, 3 clockwise 90° steps
    flip_h: bool = False
    flip_v: bool = False
    angle_deg: float = 0.0  # -15.0 .. +15.0 fine straighten (positive = clockwise)

    @property
    def is_identity(self) -> bool:
        return (
            (self.rot90_steps % 4) == 0
            and not self.flip_h
            and not self.flip_v
            and abs(self.angle_deg) < 1e-3
        )


@dataclass(frozen=True)
class AutoCropResult:
    """Detected normalized crop box ``(x1, y1, x2, y2)`` in ``[0, 1]``."""

    crop_norm: tuple[float, float, float, float]
    found_border: bool
    used_ir: bool
    trimmed_white_or_black: bool
    trimmed_rebate: bool


@dataclass(frozen=True)
class HalfFrameSplit:
    """Normalized split inside a frame plus two ready-to-edit independent quads."""

    split_pos: float
    gutter: float
    axis: str  # "x" or "y"
    detected: bool
    strength: float
    box1: Quad
    box2: Quad


# ---- Quad helpers ----


def quad_from_rect(rect: tuple[float, float, float, float]) -> Quad:
    x0, y0, x1, y1 = rect
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def quad_bounding_rect(quad: Quad) -> tuple[float, float, float, float]:
    xs = [p[0] for p in quad]
    ys = [p[1] for p in quad]
    x0 = max(0.0, min(0.98, min(xs)))
    y0 = max(0.0, min(0.98, min(ys)))
    x1 = max(x0 + 0.02, min(1.0, max(xs)))
    y1 = max(y0 + 0.02, min(1.0, max(ys)))
    return (x0, y0, x1, y1)


def is_axis_aligned_rect(quad: Quad, tol: float = 1e-4) -> bool:
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = quad
    return (
        abs(y0 - y1) <= tol
        and abs(y2 - y3) <= tol
        and abs(x0 - x3) <= tol
        and abs(x1 - x2) <= tol
        and x1 > x0
        and y2 > y0
    )


def clamp_quad(quad: Quad) -> Quad:
    return tuple((max(0.0, min(1.0, float(x))), max(0.0, min(1.0, float(y)))) for x, y in quad)  # type: ignore[return-value]


def remap_quad_to_rect(
    quad: Quad | None,
    rect: tuple[float, float, float, float],
) -> Quad | None:
    """Remap a normalized full-frame quad into coordinates relative to sub-rect ``(x0, y0, x1, y1)``."""
    if quad is None:
        return None
    x0, y0, x1, y1 = rect
    rw = max(1e-6, float(x1) - float(x0))
    rh = max(1e-6, float(y1) - float(y0))
    return clamp_quad(
        tuple(((float(px) - x0) / rw, (float(py) - y0) / rh) for px, py in quad)  # type: ignore[arg-type]
    )


def is_full_frame_quad(quad: Quad | None, tol: float = 1e-3) -> bool:
    """True if ``quad`` is an axis-aligned rectangle covering the full ``[0, 1] x [0, 1]`` frame."""
    if quad is None or not is_axis_aligned_rect(quad, tol=tol):
        return False
    x0, y0, x1, y1 = quad_bounding_rect(quad)
    return x0 <= tol and y0 <= tol and x1 >= (1.0 - tol) and y1 >= (1.0 - tol)


# ---- Full 16-bit geometry transforms & perspective/rect extraction ----


def apply_geometry_transform(arr: np.ndarray, xf: GeometryTransform) -> np.ndarray:
    """Apply 90° rotation, H/V flip, and optional fine straighten angle with full bit depth."""
    if xf.is_identity:
        return arr

    out = arr
    k = xf.rot90_steps % 4
    if k:
        out = np.rot90(out, k=-k)
    if xf.flip_h:
        out = out[:, ::-1]
    if xf.flip_v:
        out = out[::-1, :]
    out = np.ascontiguousarray(out)

    if abs(xf.angle_deg) >= 0.01:
        h, w = out.shape[:2]
        # OpenCV getRotationMatrix2D uses counter-clockwise positive angle, so negate for CW positive.
        mat = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), -float(xf.angle_deg), 1.0)
        if out.dtype == np.uint16:
            f32 = out.astype(np.float32)
            warped = cv2.warpAffine(
                f32,
                mat,
                (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )
            out = np.clip(np.rint(warped), 0, 65535).astype(np.uint16)
        else:
            out = cv2.warpAffine(
                out,
                mat,
                (w, h),
                flags=cv2.INTER_CUBIC,
                borderMode=cv2.BORDER_REPLICATE,
            )
    return np.ascontiguousarray(out)


def untransform_norm_rect(
    rect: tuple[float, float, float, float],
    xf: GeometryTransform,
) -> tuple[float, float, float, float]:
    """Map a normalized crop box in transformed display space back to raw scanner coordinates."""
    x0, y0, x1, y1 = rect
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]

    # Undo fine angle roughly around center (0.5, 0.5)
    if abs(xf.angle_deg) >= 0.01:
        rad = math.radians(-xf.angle_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        pts = [
            (0.5 + (x - 0.5) * ca - (y - 0.5) * sa, 0.5 + (x - 0.5) * sa + (y - 0.5) * ca)
            for x, y in pts
        ]

    # Undo flip_v, then flip_h
    if xf.flip_v:
        pts = [(x, 1.0 - y) for x, y in pts]
    if xf.flip_h:
        pts = [(1.0 - x, y) for x, y in pts]

    # Undo clockwise rot90_steps (apply counter-clockwise: (x, y) -> (y, 1 - x))
    k = xf.rot90_steps % 4
    for _ in range(k):
        pts = [(y, 1.0 - x) for x, y in pts]

    xs = [max(0.0, min(1.0, p[0])) for p in pts]
    ys = [max(0.0, min(1.0, p[1])) for p in pts]
    rx0, rx1 = min(xs), max(xs)
    ry0, ry1 = min(ys), max(ys)
    if (rx1 - rx0) < 0.04 or (ry1 - ry0) < 0.04:
        return (0.0, 0.0, 1.0, 1.0)
    return (rx0, ry0, rx1, ry1)


def crop_array_norm(
    arr: np.ndarray,
    crop_norm: tuple[float, float, float, float] | None,
) -> np.ndarray:
    """Losslessly crop an HxW or HxWxC array using normalized ``(x1, y1, x2, y2)``."""
    if crop_norm is None:
        return arr
    h, w = arr.shape[:2]
    x1, y1, x2, y2 = crop_norm
    ix0 = max(0, min(w - 2, int(round(x1 * w))))
    iy0 = max(0, min(h - 2, int(round(y1 * h))))
    ix1 = max(ix0 + 2, min(w, int(round(x2 * w))))
    iy1 = max(iy0 + 2, min(h, int(round(y2 * h))))
    return np.ascontiguousarray(arr[iy0:iy1, ix0:ix1])


def extract_quad_region(arr: np.ndarray, quad: Quad | None) -> np.ndarray:
    """Extract a rectangular or free 4-corner perspective region at full 16-bit precision."""
    if quad is None:
        return arr
    if is_axis_aligned_rect(quad):
        return crop_array_norm(arr, quad_bounding_rect(quad))

    h, w = arr.shape[:2]
    src = np.array([[x * (w - 1), y * (h - 1)] for x, y in quad], dtype=np.float32)

    w_top = float(np.linalg.norm(src[1] - src[0]))
    w_bot = float(np.linalg.norm(src[2] - src[3]))
    h_lft = float(np.linalg.norm(src[3] - src[0]))
    h_rgt = float(np.linalg.norm(src[2] - src[1]))
    out_w = max(8, int(round(0.5 * (w_top + w_bot))))
    out_h = max(8, int(round(0.5 * (h_lft + h_rgt))))

    dst = np.array(
        [[0.0, 0.0], [out_w - 1.0, 0.0], [out_w - 1.0, out_h - 1.0], [0.0, out_h - 1.0]],
        dtype=np.float32,
    )
    mat = cv2.getPerspectiveTransform(src, dst)

    if arr.dtype == np.uint16:
        warped = cv2.warpPerspective(
            arr.astype(np.float32),
            mat,
            (out_w, out_h),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )
        return np.ascontiguousarray(np.clip(np.rint(warped), 0, 65535).astype(np.uint16))

    warped = cv2.warpPerspective(
        arr,
        mat,
        (out_w, out_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return np.ascontiguousarray(warped)


# ---- Border & Auto-Crop Detection ----


def _smooth_1d(arr: np.ndarray, k: int) -> np.ndarray:
    k = max(3, int(k) | 1)
    kernel = np.ones(k, dtype=np.float32) / float(k)
    pad = k // 2
    padded = np.pad(arr.astype(np.float32), (pad, pad), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _walk_dark_mount(profile_hi: np.ndarray, *, dark_thr: float) -> tuple[int, int]:
    """Find [lo, hi) pixel indices of the bright film interior along one 1D axis."""
    n = len(profile_hi)
    if n < 32:
        return 0, n

    smooth = _smooth_1d(profile_hi, max(3, n // 120))
    bright = smooth >= dark_thr
    if not np.any(bright):
        return 0, n

    # Bridge narrow internal dark bars (e.g. half-frame black divider) without bridging outer mount.
    gap_k = max(3, int(round(n * 0.08)) | 1)
    bright_u8 = bright.astype(np.uint8).reshape(1, n)
    closed = cv2.morphologyEx(bright_u8, cv2.MORPH_CLOSE, np.ones((1, gap_k), dtype=np.uint8)).ravel() > 0

    padded = np.concatenate(([False], closed, [False]))
    starts = np.flatnonzero(~padded[:-1] & padded[1:])
    ends = np.flatnonzero(padded[:-1] & ~padded[1:])
    lengths = ends - starts
    best = int(np.argmax(lengths))
    lo, hi = int(starts[best]), int(ends[best])

    if (hi - lo) < int(0.25 * n):
        return 0, n

    grad = np.gradient(smooth)
    band = max(4, n // 45)
    inset = max(2, int(round(n * 0.006)))

    if lo > 2:
        s0, s1 = max(0, lo - band), min(n - 1, lo + band)
        peak = s0 + int(np.argmax(grad[s0 : s1 + 1]))
        lo = min(hi - 16, peak + inset)
    if hi < n - 2:
        s0, s1 = max(0, hi - band), min(n - 1, hi + band)
        peak = s0 + int(np.argmin(grad[s0 : s1 + 1]))
        hi = max(lo + 16, peak - inset)

    return lo, hi


def _walk_clipped_display_edge(
    axis_len: int,
    white_fracs: np.ndarray,
    black_fracs: np.ndarray,
    max_frac: float,
) -> int:
    """Walk inward past a pure-white (inverted holder) or pure-black (mount) border, handling tilt."""
    cap = max(8, int(axis_len * max_frac))
    probe = min(max(5, axis_len // 80), cap)
    init_w = float(np.max(white_fracs[:probe]))
    init_b = float(np.max(black_fracs[:probe]))

    if init_w >= 0.50:
        start = int(np.argmax(white_fracs[:probe]))
        inner = white_fracs[cap : min(axis_len, cap * 2)]
        base = float(np.percentile(inner, 25)) if len(inner) >= 8 else 0.0
        thr = max(0.16, min(0.45, base + 0.10))
        i = start
        while i < cap and white_fracs[i] >= thr:
            i += 1
        return i

    if init_b >= 0.65:
        start = int(np.argmax(black_fracs[:probe]))
        inner = black_fracs[cap : min(axis_len, cap * 2)]
        base = float(np.percentile(inner, 25)) if len(inner) >= 8 else 0.0
        thr = max(0.25, min(0.55, base + 0.12))
        i = start
        while i < cap and black_fracs[i] >= thr:
            i += 1
        return i

    return 0


def _walk_clear_rebate(
    lum: np.ndarray,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    max_trim_frac: float = 0.10,
) -> tuple[int, int, int, int, bool]:
    """Trim uniform bright clear-base rebate along each side for negative film."""
    sub = lum[y0:y1, x0:x1]
    h, w = sub.shape
    if h < 48 or w < 48:
        return x0, y0, x1, y1, False

    base_level = float(np.percentile(sub, 99.0))
    if base_level <= 0.05:
        return x0, y0, x1, y1, False

    def _is_rebate_lines(axis: int) -> np.ndarray:
        med = np.percentile(sub, 50.0, axis=axis)
        p90 = np.percentile(sub, 90.0, axis=axis)
        p10 = np.percentile(sub, 10.0, axis=axis)
        return (med >= base_level * 0.91) & ((p90 - p10) <= base_level * 0.09)

    col_reb = _is_rebate_lines(axis=0)
    row_reb = _is_rebate_lines(axis=1)
    max_x, max_y = int(w * max_trim_frac), int(h * max_trim_frac)

    dx_l = 0
    while dx_l < max_x and col_reb[dx_l]:
        dx_l += 1
    dx_r = 0
    while dx_r < max_x and col_reb[w - 1 - dx_r]:
        dx_r += 1
    dy_t = 0
    while dy_t < max_y and row_reb[dy_t]:
        dy_t += 1
    dy_b = 0
    while dy_b < max_y and row_reb[h - 1 - dy_b]:
        dy_b += 1

    pad_x = max(1, int(round(w * 0.004)))
    pad_y = max(1, int(round(h * 0.004)))
    trimmed = False
    if dx_l >= 3:
        x0 += min(max_x, dx_l + pad_x)
        trimmed = True
    if dx_r >= 3:
        x1 -= min(max_x, dx_r + pad_x)
        trimmed = True
    if dy_t >= 3:
        y0 += min(max_y, dy_t + pad_y)
        trimmed = True
    if dy_b >= 3:
        y1 -= min(max_y, dy_b + pad_y)
        trimmed = True

    return x0, y0, x1, y1, trimmed


def detect_auto_crop(
    rgb16: np.ndarray,
    *,
    ir16: np.ndarray | None = None,
    film_mode: FilmMode = "positive",
    display_rgb8: np.ndarray | None = None,
) -> AutoCropResult:
    """Detect film frame bounds inside a scan, stripping black mounts, inverted white holder edges, and rebates."""
    rgb = np.asarray(rgb16)
    h, w = rgb.shape[:2]
    if h < 32 or w < 32:
        return AutoCropResult((0.0, 0.0, 1.0, 1.0), False, False, False, False)

    scale = min(1.0, 900.0 / float(max(h, w)))
    dw = max(32, int(round(w * scale)))
    dh = max(32, int(round(h * scale)))

    rgb_small16 = cv2.resize(rgb, (dw, dh), interpolation=cv2.INTER_AREA)
    rgb_small = rgb_small16.astype(np.float32) / 65535.0
    lum = 0.2126 * rgb_small[:, :, 0] + 0.7152 * rgb_small[:, :, 1] + 0.0722 * rgb_small[:, :, 2]

    # Pass 1: IR or raw-linear dark mount detection (median-based so slight tilt doesn't fool it).
    used_ir = False
    if ir16 is not None:
        ir = np.asarray(ir16)
        if ir.ndim == 3:
            ir = ir[:, :, 0]
        ir_small = cv2.resize(ir, (dw, dh), interpolation=cv2.INTER_AREA).astype(np.float32)
        ir_p99 = float(np.percentile(ir_small, 99.0))
        if ir_p99 > 50.0:
            ir_norm = ir_small / ir_p99
            col_hi = np.percentile(ir_norm, 65.0, axis=0)
            row_hi = np.percentile(ir_norm, 65.0, axis=1)
            x0, x1 = _walk_dark_mount(col_hi, dark_thr=0.30)
            y0, y1 = _walk_dark_mount(row_hi, dark_thr=0.30)
            used_ir = True

    if not used_ir:
        peak = max(float(np.percentile(lum, 99.0)), 0.05)
        lum_norm = lum / peak
        cy0, cy1 = int(dh * 0.10), int(dh * 0.90)
        col_hi = np.percentile(lum_norm[cy0:cy1, :], 75.0, axis=0)
        dark_thr = max(0.065, min(0.15, float(np.percentile(col_hi, 50.0)) * 0.24))
        x0, x1 = _walk_dark_mount(col_hi, dark_thr=dark_thr)

        row_hi = np.percentile(lum_norm[:, x0:x1], 75.0, axis=1)
        dark_thr_y = max(0.065, min(0.15, float(np.percentile(row_hi, 50.0)) * 0.24))
        y0, y1 = _walk_dark_mount(row_hi, dark_thr=dark_thr_y)

    # Pass 2: Display-space pure-white / pure-black clipped border walk (handles tilted
    # white film-holder borders in negative mode and thin black borders in positive mode).
    if display_rgb8 is not None:
        disp_small = cv2.resize(display_rgb8, (dw, dh), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    else:
        disp_small = render_film_preview(rgb_small16, film_mode, auto_levels=True).astype(np.float32) / 255.0

    min_ch = disp_small.min(axis=2)
    max_ch = disp_small.max(axis=2)
    # In negative modes, opaque film holders invert to PURE WHITE (not pure black — dark
    # edges in inverted negatives are real dark foreground/shadows like roads or night skies).
    # Conversely, in positive slide mode, opaque mounts are PURE BLACK (not white skies).
    is_neg = film_mode in ("color_neg", "bw_neg")
    wf_y = (min_ch > 0.91).mean(axis=1) if is_neg else np.zeros(dh, dtype=np.float32)
    bf_y = np.zeros(dh, dtype=np.float32) if is_neg else (max_ch < 0.05).mean(axis=1)
    wf_x = (min_ch > 0.91).mean(axis=0) if is_neg else np.zeros(dw, dtype=np.float32)
    bf_x = np.zeros(dw, dtype=np.float32) if is_neg else (max_ch < 0.05).mean(axis=0)

    pad_y = max(2, int(round(dh * 0.005)))
    pad_x = max(2, int(round(dw * 0.005)))
    t_cut = _walk_clipped_display_edge(dh, wf_y, bf_y, 0.22)
    b_cut = _walk_clipped_display_edge(dh, wf_y[::-1], bf_y[::-1], 0.22)
    l_cut = _walk_clipped_display_edge(dw, wf_x, bf_x, 0.28)
    r_cut = _walk_clipped_display_edge(dw, wf_x[::-1], bf_x[::-1], 0.28)

    trimmed_wb = False
    if t_cut > 0:
        ny0 = min(y1 - 24, t_cut + pad_y)
        if ny0 > y0:
            y0 = ny0
            trimmed_wb = True
    if b_cut > 0:
        ny1 = max(y0 + 24, dh - (b_cut + pad_y))
        if ny1 < y1:
            y1 = ny1
            trimmed_wb = True
    if l_cut > 0:
        nx0 = min(x1 - 24, l_cut + pad_x)
        if nx0 > x0:
            x0 = nx0
            trimmed_wb = True
    if r_cut > 0:
        nx1 = max(x0 + 24, dw - (r_cut + pad_x))
        if nx1 < x1:
            x1 = nx1
            trimmed_wb = True

    # Pass 3: Negative clear-base rebate trim
    trimmed_rebate = False
    if film_mode in ("color_neg", "bw_neg"):
        x0, y0, x1, y1, trimmed_rebate = _walk_clear_rebate(lum, x0, y0, x1, y1)

    nx0 = max(0.0, min(0.95, x0 / float(dw)))
    ny0 = max(0.0, min(0.95, y0 / float(dh)))
    nx1 = max(nx0 + 0.05, min(1.0, x1 / float(dw)))
    ny1 = max(ny0 + 0.05, min(1.0, y1 / float(dh)))

    found = (nx0 > 0.005) or (ny0 > 0.005) or (nx1 < 0.995) or (ny1 < 0.995)
    return AutoCropResult(
        crop_norm=(nx0, ny0, nx1, ny1),
        found_border=found,
        used_ir=used_ir,
        trimmed_white_or_black=trimmed_wb,
        trimmed_rebate=trimmed_rebate,
    )


# ---- Half-frame gutter detection & independent dual-box generation ----

_MAX_GUTTER_THICKNESS = 0.10
_AXIS_MARGIN = 1.5


def _subpixel_extreme(seg: np.ndarray, offset: int, want_max: bool) -> float:
    idx = int(np.argmax(seg)) if want_max else int(np.argmin(seg))
    if 0 < idx < len(seg) - 1:
        y0, y1, y2 = float(seg[idx - 1]), float(seg[idx]), float(seg[idx + 1])
        denom = y0 - 2.0 * y1 + y2
        frac = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-9 else 0.0
    else:
        frac = 0.0
    return offset + idx + max(-0.5, min(0.5, frac))


def _gutter_scan_1d(luma_2d: np.ndarray) -> tuple[float, float, float, bool]:
    h, w = luma_2d.shape[:2]
    if w < 64 or h < 16:
        return 0.5, 0.025, 0.0, False
    peak_val = float(luma_2d.max())
    if peak_val <= 1e-6:
        return 0.5, 0.025, 0.0, False

    my = max(1, int(h * 0.06))
    core = luma_2d[my : h - my, :] if h - 2 * my >= 16 else luma_2d
    step = max(1, core.shape[0] // 512)
    sampled = core[::step, :]
    col = sampled.mean(axis=0).astype(np.float32) / peak_val

    k = max(3, w // 150)
    sm = _smooth_1d(col, k)
    win = max(9, (w // 8) | 1)
    padded = np.pad(sm, win // 2, mode="edge")
    bg = np.median(np.lib.stride_tricks.sliding_window_view(padded, win), axis=1)
    dev = np.abs(sm - bg)

    lo, hi = int(w * 0.35), int(w * 0.65)
    peak = lo + int(np.argmax(dev[lo:hi]))

    rad = max(int(w * 0.055), 6 * k)
    s0, s1 = max(0, peak - rad), min(w - 1, peak + rad)
    grad = np.gradient(sm[s0 : s1 + 1])
    peak_rel = peak - s0
    bright = sm[peak] >= bg[peak]
    rising, falling = (True, False) if bright else (False, True)
    left_edge = _subpixel_extreme(grad[: peak_rel + 1], s0, rising)
    right_edge = _subpixel_extreme(grad[peak_rel:], peak, falling)
    if right_edge < left_edge:
        left_edge, right_edge = right_edge, left_edge

    center_f = 0.5 * (left_edge + right_edge)
    center = max(0, min(w - 1, int(round(center_f))))

    delta = max(3, int(w * 0.05))
    d1 = float(sm[center] - sm[max(0, center - delta)])
    d2 = float(sm[center] - sm[min(w - 1, center + delta)])
    strength = min(abs(d1), abs(d2))
    if strength < 0.04 or d1 * d2 <= 0:
        return 0.5, 0.025, 0.0, False

    if float((sampled[:, center] / peak_val).std()) > 0.12:
        return 0.5, 0.025, 0.0, False

    raw_thick = max(0.0, (right_edge - left_edge) / float(w))
    thickness = min(_MAX_GUTTER_THICKNESS, raw_thick + 0.005)
    return float(center_f / w), float(thickness), float(strength), True


def _split_rect_to_dual_quads(
    outer_rect: tuple[float, float, float, float],
    split_pos: float,
    gutter: float,
    axis: str,
) -> tuple[Quad, Quad]:
    x0, y0, x1, y1 = outer_rect
    cw, ch = x1 - x0, y1 - y0
    if axis == "y":
        cut1 = y0 + ch * max(0.05, split_pos - gutter * 0.5)
        cut2 = y0 + ch * min(0.95, split_pos + gutter * 0.5)
        return quad_from_rect((x0, y0, x1, cut1)), quad_from_rect((x0, cut2, x1, y1))
    cut1 = x0 + cw * max(0.05, split_pos - gutter * 0.5)
    cut2 = x0 + cw * min(0.95, split_pos + gutter * 0.5)
    return quad_from_rect((x0, y0, cut1, y1)), quad_from_rect((cut2, y0, x1, y1))


def detect_half_frame_split(
    rgb16: np.ndarray,
    *,
    crop_norm: tuple[float, float, float, float] | None = None,
) -> HalfFrameSplit:
    """Auto-detect inter-frame gutter and return two independent editable half-frame quads."""
    outer = crop_norm if crop_norm is not None else (0.0, 0.0, 1.0, 1.0)
    sub = crop_array_norm(rgb16, crop_norm)
    h, w = sub.shape[:2]
    scale = min(1.0, 900.0 / float(max(h, w)))
    dw = max(32, int(round(w * scale)))
    dh = max(32, int(round(h * scale)))
    small = cv2.resize(sub, (dw, dh), interpolation=cv2.INTER_AREA).astype(np.float32)
    luma = small.mean(axis=2) if small.ndim == 3 else small

    xs, xt, xstr, xok = _gutter_scan_1d(luma)
    ys, yt, ystr, yok = _gutter_scan_1d(np.ascontiguousarray(luma.T))

    if yok and (not xok or ystr > _AXIS_MARGIN * xstr):
        sp, gt, ax, det, st = ys, yt, "y", True, ystr
    elif xok:
        sp, gt, ax, det, st = xs, xt, "x", True, xstr
    else:
        ax = "x" if w >= h else "y"
        sp, gt, det, st = 0.5, 0.025, False, 0.0

    b1, b2 = _split_rect_to_dual_quads(outer, sp, gt, ax)
    return HalfFrameSplit(split_pos=sp, gutter=gt, axis=ax, detected=det, strength=st, box1=b1, box2=b2)
