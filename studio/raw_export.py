# SPDX-License-Identifier: GPL-3.0-or-later
"""RAW / Linear DNG, 48-bit Linear TIFF, 64-bit HDRi TIFF, and positive export."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import struct

import numpy as np
import tifffile
from PIL import Image

# Adobe DNG 1.4 standard D65 XYZ -> linear sRGB color matrix (scaled x10000 as SRATIONAL)
# Ensures Lightroom, Camera Raw, Photoshop, Negative Lab Pro, Darktable, and LibRaw
# interpret the scanner's 16-bit linear RGB neutrally without color cast.
_SRGB_D65_COLOR_MATRIX_1 = (
    32405, 10000, -15371, 10000, -4985, 10000,
    -9693, 10000, 18760, 10000, 416, 10000,
    556, 10000, -2040, 10000, 10572, 10000,
)


def _mat3x3_to_srational(mat: np.ndarray, scale: int = 10000) -> tuple[int, ...]:
    arr = np.asarray(mat, dtype=np.float64).reshape(9)
    out: list[int] = []
    for v in arr:
        out.append(int(round(float(v) * scale)))
        out.append(scale)
    return tuple(out)


def _linear_to_srgb_u8(rgb16: np.ndarray) -> np.ndarray:
    """Fast 16-bit linear RGB -> 8-bit sRGB thumbnail."""
    f = np.clip(rgb16.astype(np.float32) / 65535.0, 0.0, 1.0)
    srgb = np.where(f <= 0.0031308, f * 12.92, 1.055 * np.power(f, 1.0 / 2.4) - 0.055)
    return np.clip(np.rint(srgb * 255.0), 0, 255).astype(np.uint8)


def _make_thumbnail(rgb16: np.ndarray, max_edge: int = 512) -> np.ndarray:
    h, w = rgb16.shape[:2]
    step = max(1, int(np.ceil(max(h, w) / float(max_edge))))
    small = rgb16[::step, ::step]
    return _linear_to_srgb_u8(small)


def save_linear_dng(
    rgb16: np.ndarray,
    path: str | Path,
    *,
    dpi: int = 1800,
    make: str = "UNIS",
    model: str = "Uniscan FS7200 ICE",
    software: str = "FS7200 Studio",
    ir16: np.ndarray | None = None,
    color_matrix1: np.ndarray | None = None,
    forward_matrix1: np.ndarray | None = None,
    illuminant1: int = 21,
    profile_name: str | None = None,
) -> Path:
    """Write a standards-compliant 16-bit Adobe LinearRaw DNG (``.dng``).

    Validated with Adobe DNG Converter 16.4 (same Camera Raw engine as Photoshop 2025)
    and LibRaw (``rawpy``):
    - IFD 0: 8-bit sRGB thumbnail (``NewSubfileType=1``) + DNG 1.4 tags
    - SubIFD 0: Full-resolution 16-bit uncompressed ``LinearRaw``
      (``PhotometricInterpretation=34892``, ``SamplesPerPixel=3``, **no** ``ExtraSamples``)
    """
    arr = np.ascontiguousarray(rgb16, dtype=np.uint16)
    if arr.ndim != 3 or arr.shape[2] != 3:
        raise ValueError(f"Expected HxWx3 uint16 RGB, got {arr.shape}")

    out = Path(path)
    if out.suffix.lower() != ".dng":
        out = out.with_suffix(".dng")
    out.parent.mkdir(parents=True, exist_ok=True)

    h, w, _ = arr.shape
    thumb = _make_thumbnail(arr, max_edge=512)
    now_str = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
    unique_model = f"{make} {model}".strip()
    cm1 = _mat3x3_to_srational(color_matrix1) if color_matrix1 is not None else _SRGB_D65_COLOR_MATRIX_1

    ifd0_tags: list[tuple] = [
        (271, "s", 0, make, True),  # Make
        (272, "s", 0, model, True),  # Model
        (306, "s", 0, now_str, True),  # DateTime
        (274, "H", 1, 1, True),  # Orientation = TopLeft
        (50706, "B", 4, (1, 4, 0, 0), True),  # DNGVersion 1.4.0.0
        (50707, "B", 4, (1, 1, 0, 0), True),  # DNGBackwardVersion 1.1.0.0
        (50708, "s", 0, unique_model, True),  # UniqueCameraModel
        (50721, "2i", 9, cm1, True),  # ColorMatrix1
        (50778, "H", 1, int(illuminant1), True),  # CalibrationIlluminant1 (21=D65, 23=D50)
        (50728, "2I", 3, (1, 1, 1, 1, 1, 1), True),  # AsShotNeutral = (1, 1, 1)
        (50730, "2i", 1, (0, 1), True),  # BaselineExposure = 0
        (50734, "2I", 1, (1, 1), True),  # LinearResponseLimit = 1.0
    ]
    if forward_matrix1 is not None:
        fwd = np.asarray(forward_matrix1, dtype=np.float64).reshape(3, 3)
        d50 = np.array([0.96422, 1.00000, 0.82521], dtype=np.float64)
        rs = fwd @ np.ones(3, dtype=np.float64)
        if np.all(rs > 0.05):
            fwd = (d50 / rs)[:, None] * fwd
        ifd0_tags.append((50964, "2i", 9, _mat3x3_to_srational(fwd), True))  # ForwardMatrix1
    if profile_name:
        ifd0_tags.append((50936, "s", 0, profile_name, True))  # ProfileName

    subifd_tags = [
        (50713, "H", 2, (1, 1), True),  # BlackLevelRepeatDim
        (50714, "H", 3, (0, 0, 0), True),  # BlackLevel
        (50717, "I", 3, (65535, 65535, 65535), True),  # WhiteLevel
        (50718, "2I", 2, (1, 1, 1, 1), True),  # DefaultScale
        (50719, "2I", 2, (0, 1, 0, 1), True),  # DefaultCropOrigin
        (50720, "2I", 2, (w, 1, h, 1), True),  # DefaultCropSize
        (50829, "I", 4, (0, 0, h, w), True),  # ActiveArea (top, left, bottom, right)
    ]

    # Write SubIFD with photometric="rgb" so tifffile keeps SamplesPerPixel=3 without
    # injecting spurious ExtraSamples tags, then patch tag 262 -> LinearRaw (34892).
    with tifffile.TiffWriter(out, bigtiff=False) as tw:
        tw.write(
            thumb,
            photometric="rgb",
            software=software,
            metadata=None,
            subfiletype=1,
            subifds=1,
            extratags=ifd0_tags,
        )
        tw.write(
            arr,
            photometric="rgb",
            software=None,
            metadata=None,
            subfiletype=0,
            planarconfig="contig",
            rowsperstrip=16,
            resolution=(dpi, dpi),
            resolutionunit="INCH",
            extratags=subifd_tags,
        )
        if ir16 is not None:
            ir_arr = np.ascontiguousarray(ir16, dtype=np.uint16)
            if ir_arr.ndim == 3:
                ir_arr = ir_arr[:, :, 0]
            tw.write(
                ir_arr,
                photometric="minisblack",
                software=None,
                metadata=None,
                subfiletype=0,
                resolution=(dpi, dpi),
                resolutionunit="INCH",
                description="Infrared",
            )

    with tifffile.TiffFile(out) as tif:
        sub_off = tif.pages[0].subifds[0]
        tif.filehandle.seek(sub_off)
        sp = tifffile.TiffPage(tif, index=0)
        val_off = sp.tags[262].valueoffset
        byteorder = tif.byteorder
    with open(out, "r+b") as fh:
        fh.seek(val_off)
        fh.write(struct.pack(byteorder + "H", 34892))

    return out


def save_linear_tiff16(
    rgb16: np.ndarray,
    path: str | Path,
    *,
    dpi: int = 1800,
    make: str = "UNIS",
    model: str = "Uniscan FS7200 ICE",
    software: str = "FS7200 Studio",
    icc_profile: bytes | None = None,
) -> Path:
    """Write a lossless 48-bit (16-bit/ch) linear RGB TIFF with optional embedded ICC profile."""
    arr = np.ascontiguousarray(rgb16, dtype=np.uint16)
    out = Path(path)
    if out.suffix.lower() not in {".tif", ".tiff"}:
        out = out.with_suffix(".tif")
    out.parent.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
    tags = [
        (271, "s", 0, make, True),
        (272, "s", 0, model, True),
        (306, "s", 0, now_str, True),
    ]
    tifffile.imwrite(
        out,
        arr,
        photometric="rgb",
        software=software,
        metadata=None,
        compression="zlib",
        predictor=True,
        resolution=(dpi, dpi),
        resolutionunit="INCH",
        iccprofile=icc_profile,
        extratags=tags,
    )
    return out


def save_hdri_tiff64(
    rgb16: np.ndarray,
    ir16: np.ndarray,
    path: str | Path,
    *,
    dpi: int = 1800,
    make: str = "UNIS",
    model: str = "Uniscan FS7200 ICE",
    software: str = "FS7200 Studio",
    icc_profile: bytes | None = None,
) -> Path:
    """Write a SilverFast HDRi / NegPy compatible multi-page 64-bit RGB+IR TIFF.

    Page 0: 48-bit linear RGB (uint16)
    Page 1: 16-bit grayscale IR plane
    """
    rgb_arr = np.ascontiguousarray(rgb16, dtype=np.uint16)
    ir_arr = np.ascontiguousarray(ir16, dtype=np.uint16)
    if ir_arr.ndim == 3:
        ir_arr = ir_arr[:, :, 0]
    out = Path(path)
    if out.suffix.lower() not in {".tif", ".tiff"}:
        out = out.with_suffix(".tif")
    out.parent.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
    tags = [
        (271, "s", 0, make, True),
        (272, "s", 0, model, True),
        (306, "s", 0, now_str, True),
    ]
    with tifffile.TiffWriter(out, bigtiff=False) as tw:
        tw.write(
            rgb_arr,
            photometric="rgb",
            software=software,
            metadata=None,
            compression="zlib",
            predictor=True,
            resolution=(dpi, dpi),
            resolutionunit="INCH",
            iccprofile=icc_profile,
            extratags=tags,
        )
        tw.write(
            ir_arr,
            photometric="minisblack",
            software=None,
            metadata=None,
            subfiletype=0,
            compression="zlib",
            predictor=True,
            resolution=(dpi, dpi),
            resolutionunit="INCH",
            description="Infrared",
        )
    return out


def save_positive_image(
    rgb8: np.ndarray,
    path: str | Path,
    *,
    dpi: int = 1800,
    jpeg_quality: int = 95,
    icc_profile: bytes | None = None,
) -> Path:
    """Save an 8-bit sRGB rendered image (PNG or JPEG)."""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img = Image.fromarray(np.ascontiguousarray(rgb8, dtype=np.uint8), mode="RGB")
    ext = out.suffix.lower()
    safe_dpi = max(1, min(65535, int(round(dpi))))
    extra = {"icc_profile": icc_profile} if icc_profile else {}
    if ext not in {".jpg", ".jpeg"} and ext != ".png":
        out = out.with_suffix(".png")
        ext = ".png"

    tmp = out.with_name(f".{out.name}.tmp")
    try:
        if ext in {".jpg", ".jpeg"}:
            q = max(50, min(100, int(jpeg_quality)))
            subsampling = 0 if q >= 90 else 2
            # Keep optimize=False so libjpeg streams incrementally instead of
            # requiring a fixed single-shot RAM buffer (Pillow's 1x/2x W*H
            # estimate overflows on grainy 4:4:4 film scans with
            # "broken data stream when writing image file").
            img.save(
                tmp,
                format="JPEG",
                quality=q,
                subsampling=subsampling,
                optimize=False,
                dpi=(safe_dpi, safe_dpi),
                **extra,
            )
        else:
            img.save(tmp, format="PNG", dpi=(safe_dpi, safe_dpi), **extra)
        tmp.replace(out)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return out
