# SPDX-License-Identifier: GPL-3.0-or-later
"""IT8.7/1-1993 (ISO 12641-1) scanner color calibration via ArgyllCMS.

Provides:
- CGATS.5 / IT8.7/1-1993 reference file parsing & validation (LaserSoft, Kodak, Fuji, Wolf Faust).
- Automatic & 4-corner manual fiducial patch extraction via ArgyllCMS ``scanin``.
- Standard ICC v2 input profile generation via ArgyllCMS ``colprof`` (XYZ cLUT or shaper+matrix).
- Audited CIEDE2000 verification via ArgyllCMS ``profcheck``.
- Calibrated D50 ``ColorMatrix1`` / ``ForwardMatrix1`` computation for Photoshop/ACR Linear DNG.
- Full-precision 33x33x33 float32 3D LUT evaluation via ``icclu`` for zero-banding 16-bit preview.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

import numpy as np
import tifffile
from PIL import Image

from studio.paths import ARGYLL_DIR, PROFILES_DIR, WORK_TMP_DIR

# CIE D50 PCS white point (ICC v2 / DNG standard)
_D50_XYZ = np.array([0.96422, 1.00000, 0.82521], dtype=np.float64)

# Bradford chromatic adaptation XYZ(D50) -> XYZ(D65) -> linear sRGB
_XYZ_D50_TO_LINEAR_SRGB = np.array(
    [
        [3.1338561, -1.6168667, -0.4906146],
        [-0.9787684, 1.9161415, 0.0334540],
        [0.0719453, -0.2289914, 1.4052427],
    ],
    dtype=np.float64,
)


_EXE_SUFFIX = ".exe" if os.name == "nt" else ""


def _argyll_bin(name: str) -> Path:
    return ARGYLL_DIR / "bin" / f"{name}{_EXE_SUFFIX}"


def argyll_available() -> bool:
    return (
        _argyll_bin("scanin").exists()
        and _argyll_bin("colprof").exists()
        and _argyll_bin("profcheck").exists()
        and (ARGYLL_DIR / "ref" / "it8.cht").exists()
    )


@dataclass(frozen=True)
class It8ReferenceInfo:
    path: Path
    originator: str
    manufacturer: str
    descriptor: str
    created: str
    batch_id: str
    num_sets: int
    has_xyz: bool
    has_lab: bool
    suggested_chart: str  # "it8.cht" or "it8Wolf.cht"


@dataclass(frozen=True)
class It8CalibrationResult:
    icc_path: Path
    meta_path: Path
    diag_png_path: Path | None
    profile_name: str
    batch_id: str
    patch_count: int
    avg_de2000: float | None
    rms_de2000: float | None
    peak_de2000: float | None
    color_matrix1: np.ndarray  # 3x3 XYZ(D50) -> camera linear RGB
    forward_matrix1: np.ndarray  # 3x3 camera linear RGB -> XYZ(D50)
    log_text: str


@dataclass
class It8ColorProfile:
    """Loaded scanner ICC profile with cached 33^3 float32 LUT & DNG matrices."""

    icc_path: Path
    name: str
    batch_id: str
    avg_de2000: float | None
    peak_de2000: float | None
    color_matrix1: np.ndarray | None
    forward_matrix1: np.ndarray | None
    illuminant1: int = 23  # D50
    _icc_bytes: bytes | None = None
    _lut3d: np.ndarray | None = None  # (N, N, N, 3) float32 linear RGB -> linear sRGB

    @property
    def icc_bytes(self) -> bytes:
        if self._icc_bytes is None:
            self._icc_bytes = self.icc_path.read_bytes()
        return self._icc_bytes

    def ensure_lut3d(self, grid_size: int = 33) -> np.ndarray:
        if self._lut3d is not None:
            return self._lut3d
        lut_cache = self.icc_path.with_suffix(".lut33.npy")
        if lut_cache.exists() and lut_cache.stat().st_mtime >= self.icc_path.stat().st_mtime:
            try:
                arr = np.load(lut_cache)
                if arr.shape == (grid_size, grid_size, grid_size, 3):
                    self._lut3d = arr.astype(np.float32)
                    return self._lut3d
            except Exception:  # noqa: BLE001
                pass

        lut = _build_icc_lut3d_via_icclu(self.icc_path, grid_size=grid_size)
        self._lut3d = lut
        try:
            np.save(lut_cache, lut)
        except OSError:
            pass
        return lut

    def apply_to_linear_rgb(self, rgb_lin: np.ndarray) -> np.ndarray:
        """Apply ICC profile to linear float32 RGB in [0, 1] -> linear sRGB in [0, 1]."""
        lut = self.ensure_lut3d()
        return _trilinear_lookup(np.clip(rgb_lin, 0.0, 1.0), lut)


def parse_it8_reference(path: str | Path) -> It8ReferenceInfo:
    """Parse and validate a standard ANSI IT8.7/1-1993 / CGATS.5 reference text file."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"找不到 IT8 参考文件：{p}")
    text = p.read_text(encoding="utf-8", errors="replace")

    def _get_kw(key: str) -> str:
        m = re.search(rf"^\s*{key}\s+\"([^\"]*)\"", text, re.MULTILINE | re.IGNORECASE)
        if m:
            return m.group(1).strip()
        m2 = re.search(rf"^\s*{key}\s+(\S+)", text, re.MULTILINE | re.IGNORECASE)
        return m2.group(1).strip() if m2 else ""

    originator = _get_kw("ORIGINATOR")
    manufacturer = _get_kw("MANUFACTURER")
    descriptor = _get_kw("DESCRIPTOR")
    created = _get_kw("CREATED")
    serial = _get_kw("SERIAL")

    m_sets = re.search(r"^\s*NUMBER_OF_SETS\s+(\d+)", text, re.MULTILINE | re.IGNORECASE)
    num_sets = int(m_sets.group(1)) if m_sets else 0

    m_fmt = re.search(r"BEGIN_DATA_FORMAT(.*?)END_DATA_FORMAT", text, re.DOTALL | re.IGNORECASE)
    if not m_fmt or "BEGIN_DATA" not in text.upper():
        raise ValueError("所选文件不是有效的 CGATS / IT8.7/1 参考数据文件（缺少 BEGIN_DATA_FORMAT / BEGIN_DATA）")
    fields = m_fmt.group(1).upper().split()
    has_xyz = all(f in fields for f in ("XYZ_X", "XYZ_Y", "XYZ_Z"))
    has_lab = all(f in fields for f in ("LAB_L", "LAB_A", "LAB_B"))
    if not (has_xyz or has_lab):
        raise ValueError("参考文件缺少 XYZ_X/Y/Z 或 LAB_L/A/B 标准色度数据列")

    batch_id = serial or p.stem
    combined = f"{originator} {manufacturer} {descriptor}".lower()
    chart = "it8Wolf.cht" if ("faust" in combined or "wolf" in combined) else "it8.cht"

    return It8ReferenceInfo(
        path=p,
        originator=originator,
        manufacturer=manufacturer,
        descriptor=descriptor,
        created=created,
        batch_id=batch_id,
        num_sets=num_sets,
        has_xyz=has_xyz,
        has_lab=has_lab,
        suggested_chart=chart,
    )


def _run_hidden(cmd: list[str], *, cwd: Path, input_bytes: bytes | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
        startupinfo=startupinfo,
        creationflags=creationflags,
    )


def _parse_ti3_rgb_xyz(ti3_path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Parse measured linear RGB (0..1) and reference XYZ (0..1) pairs from Argyll .ti3."""
    text = ti3_path.read_text(encoding="utf-8", errors="replace")
    m_fmt = re.search(r"BEGIN_DATA_FORMAT(.*?)END_DATA_FORMAT", text, re.DOTALL | re.IGNORECASE)
    m_data = re.search(r"BEGIN_DATA\s*\r?\n(.*?)END_DATA", text, re.DOTALL | re.IGNORECASE)
    if not m_fmt or not m_data:
        raise ValueError("无法解析 Argyll .ti3 测量数据")
    fields = m_fmt.group(1).upper().split()
    try:
        ir, ig, ib = fields.index("RGB_R"), fields.index("RGB_G"), fields.index("RGB_B")
        ix, iy, iz = fields.index("XYZ_X"), fields.index("XYZ_Y"), fields.index("XYZ_Z")
    except ValueError as exc:
        raise ValueError(f".ti3 缺少 RGB/XYZ 列：{fields}") from exc

    rgbs: list[list[float]] = []
    xyzs: list[list[float]] = []
    for line in m_data.group(1).splitlines():
        parts = line.strip().split()
        if len(parts) < max(ir, ig, ib, ix, iy, iz) + 1:
            continue
        try:
            rgb = [float(parts[ir]) / 100.0, float(parts[ig]) / 100.0, float(parts[ib]) / 100.0]
            xyz = [float(parts[ix]) / 100.0, float(parts[iy]) / 100.0, float(parts[iz]) / 100.0]
        except ValueError:
            continue
        # Exclude clipped or pitch-black outliers from linear matrix fit
        if all(0.002 < c < 0.995 for c in rgb) and xyz[1] > 0.002:
            rgbs.append(rgb)
            xyzs.append(xyz)

    if len(rgbs) < 12:
        raise ValueError(f"有效色块数量不足（仅 {len(rgbs)} 块），请检查色卡曝光与框选对齐")
    return np.asarray(rgbs, dtype=np.float64), np.asarray(xyzs, dtype=np.float64)


def _fit_dng_matrices(rgb: np.ndarray, xyz_d50: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Fit D50 ForwardMatrix1 (RGB -> XYZ D50) and ColorMatrix1 (XYZ D50 -> RGB)."""
    # Weighted least squares (higher weight on mid-tones & brights to avoid dark noise skew)
    w = np.sqrt(np.clip(xyz_d50[:, 1], 0.02, 1.0))[:, None]
    a = rgb * w
    b = xyz_d50 * w
    # Solve a @ M^T = b  ->  M (3x3) maps RGB -> XYZ_D50
    mt, *_ = np.linalg.lstsq(a, b, rcond=None)
    fwd = mt.T

    # Adobe DNG 1.4 ForwardMatrix1 rule: row sums MUST equal D50 PCS white [0.96422, 1.0, 0.82521]
    row_sums = fwd @ np.ones(3, dtype=np.float64)
    if np.all(row_sums > 0.05):
        fwd = (_D50_XYZ / row_sums)[:, None] * fwd

    cm1 = np.linalg.inv(fwd)
    return cm1, fwd


def _parse_profcheck_de(output: str) -> tuple[float | None, float | None, float | None]:
    """Extract peak, avg, RMS CIEDE2000 from Argyll profcheck output."""
    # Example: "Profile check complete, errors (CIEDE2000): max. = 2.41, avg. = 0.68, RMS = 0.85"
    peak = avg = rms = None
    m_peak = re.search(r"max\.?\s*=\s*([0-9]+(?:\.[0-9]+)?)", output, re.IGNORECASE)
    m_avg = re.search(r"avg\.?\s*=\s*([0-9]+(?:\.[0-9]+)?)", output, re.IGNORECASE)
    m_rms = re.search(r"RMS\s*=\s*([0-9]+(?:\.[0-9]+)?)", output, re.IGNORECASE)
    if m_peak:
        peak = float(m_peak.group(1))
    if m_avg:
        avg = float(m_avg.group(1))
    if m_rms:
        rms = float(m_rms.group(1))
    return avg, rms, peak


def _build_icc_lut3d_via_icclu(icc_path: Path, *, grid_size: int = 33) -> np.ndarray:
    """Evaluate a 33^3 linear RGB grid through an ICC input profile via Argyll ``icclu``."""
    icclu = _argyll_bin("icclu")
    if not icclu.exists():
        raise FileNotFoundError(f"找不到 ArgyllCMS icclu：{icclu}")

    axis = np.linspace(0.0, 1.0, grid_size, dtype=np.float64)
    rr, gg, bb = np.meshgrid(axis, axis, axis, indexing="ij")
    pts = np.stack([rr.ravel(), gg.ravel(), bb.ravel()], axis=1)
    in_lines = "\n".join(f"{r:.6f} {g:.6f} {b:.6f}" for r, g, b in pts) + "\n"

    # -ff = forward (Device -> PCS), -ir = relative colorimetric, -px = output XYZ (0..1)
    proc = _run_hidden(
        [str(icclu), "-ff", "-ir", "-px", str(icc_path)],
        cwd=icc_path.parent,
        input_bytes=in_lines.encode("ascii"),
        timeout=60,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace")
        raise RuntimeError(f"icclu 评估 ICC 失败：{err}")

    out_text = proc.stdout.decode("utf-8", "replace")
    # icclu lines look like: "0.000000 0.000000 0.000000 [RGB] -> MatrixFwd -> 0.001 0.001 0.001 [XYZ]"
    xyz_vals = np.zeros((pts.shape[0], 3), dtype=np.float64)
    pat = re.compile(r"->\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*\[XYZ\]")
    idx = 0
    for line in out_text.splitlines():
        m = pat.search(line)
        if m and idx < pts.shape[0]:
            xyz_vals[idx, 0] = float(m.group(1))
            xyz_vals[idx, 1] = float(m.group(2))
            xyz_vals[idx, 2] = float(m.group(3))
            idx += 1
    if idx != pts.shape[0]:
        raise RuntimeError(f"icclu 输出点数不匹配：期望 {pts.shape[0]}，实际 {idx}")

    # Convert XYZ (D50 PCS) -> linear sRGB
    lin_srgb = xyz_vals @ _XYZ_D50_TO_LINEAR_SRGB.T
    lin_srgb = np.clip(lin_srgb, 0.0, 1.0).astype(np.float32)
    return lin_srgb.reshape(grid_size, grid_size, grid_size, 3)


def _trilinear_lookup(rgb: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """Fast vectorized trilinear 3D LUT interpolation on (H, W, 3) float32 in [0, 1]."""
    n = lut.shape[0]
    scaled = np.clip(rgb, 0.0, 1.0) * float(n - 1)
    i0 = np.floor(scaled).astype(np.int32)
    i0 = np.clip(i0, 0, n - 2)
    f = (scaled - i0).astype(np.float32)

    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    r1, g1, b1 = r0 + 1, g0 + 1, b0 + 1
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]

    c000 = lut[r0, g0, b0]
    c001 = lut[r0, g0, b1]
    c010 = lut[r0, g1, b0]
    c011 = lut[r0, g1, b1]
    c100 = lut[r1, g0, b0]
    c101 = lut[r1, g0, b1]
    c110 = lut[r1, g1, b0]
    c111 = lut[r1, g1, b1]

    c00 = c000 * (1.0 - fb) + c001 * fb
    c01 = c010 * (1.0 - fb) + c011 * fb
    c10 = c100 * (1.0 - fb) + c101 * fb
    c11 = c110 * (1.0 - fb) + c111 * fb
    c0 = c00 * (1.0 - fg) + c01 * fg
    c1 = c10 * (1.0 - fg) + c11 * fg
    return c0 * (1.0 - fr) + c1 * fr


def calibrate_it8_target(
    rgb16: np.ndarray,
    ref_path: str | Path,
    *,
    profile_name: str | None = None,
    quality: Literal["medium", "high"] = "high",
    profile_type: Literal["clut", "shaper_matrix"] = "clut",
    fiducials: tuple[tuple[float, float], ...] | None = None,
    chart_template: str = "auto",
) -> It8CalibrationResult:
    """Run full ArgyllCMS IT8.7/1-1993 scanner ICC calibration."""
    if not argyll_available():
        raise FileNotFoundError(f"未在 {ARGYLL_DIR} 找到 ArgyllCMS 工具（scanin / colprof / profcheck）")

    ref_info = parse_it8_reference(ref_path)
    cht_name = ref_info.suggested_chart if chart_template == "auto" else chart_template
    cht_path = ARGYLL_DIR / "ref" / cht_name
    if not cht_path.exists():
        cht_path = ARGYLL_DIR / "ref" / "it8.cht"

    safe_batch = re.sub(r"[^A-Za-z0-9._-]+", "_", ref_info.batch_id).strip("_") or "IT8"
    if not profile_name:
        profile_name = f"FS7200_{safe_batch}"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", profile_name).strip("_") or "FS7200_IT8"

    WORK_TMP_DIR.mkdir(parents=True, exist_ok=True)
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="it8_", dir=str(WORK_TMP_DIR)))
    logs: list[str] = []

    try:
        in_tif = work / "target.tif"
        diag_tif = work / "diag.tif"
        ti3_path = work / "target.ti3"
        ref_copy = work / "reference.txt"
        shutil.copy2(ref_info.path, ref_copy)

        # Save uncompressed 16-bit linear RGB TIFF for Argyll scanin
        tifffile.imwrite(
            in_tif,
            np.ascontiguousarray(rgb16, dtype=np.uint16),
            photometric="rgb",
            compression=None,
            metadata=None,
        )

        # 1. Argyll scanin: extract all 288 IT8.7/1-1993 patches
        scanin_cmd = [
            str(_argyll_bin("scanin")),
            "-v",
            "-p",
            "-G",
            "1.0",
            "-dipn",
        ]
        if fiducials is not None and len(fiducials) == 4:
            coords = ",".join(f"{x:.1f},{y:.1f}" for x, y in fiducials)
            scanin_cmd.extend(["-F", coords])
        scanin_cmd.extend([str(in_tif), str(cht_path), str(ref_copy), str(diag_tif)])

        p_scanin = _run_hidden(scanin_cmd, cwd=work, timeout=120)
        scanin_log = (p_scanin.stdout + p_scanin.stderr).decode("utf-8", "replace")
        logs.append("=== scanin ===\n" + scanin_log.strip())
        if p_scanin.returncode != 0 or not ti3_path.exists():
            raise RuntimeError(
                "IT8 色卡识别失败（请确认完整拍入 22 列色块及 4 个角落定位标，或使用手动 4 角定位）：\n"
                + scanin_log[-1200:]
            )

        # 2. Argyll colprof: build standard ICC input profile
        q_flag = "-qh" if quality == "high" else "-qm"
        a_flag = "-ax" if profile_type == "clut" else "-as"
        colprof_cmd = [
            str(_argyll_bin("colprof")),
            "-v",
            q_flag,
            a_flag,
            "-Z",
            "t",
            "-u",
            "-V",
            "1.5",
            "-A",
            "UNIS",
            "-M",
            "Uniscan FS7200 ICE",
            "-D",
            profile_name,
            "-C",
            "FS7200 Studio (ArgyllCMS)",
            str(work / "target"),
        ]
        p_col = _run_hidden(colprof_cmd, cwd=work, timeout=180)
        col_log = (p_col.stdout + p_col.stderr).decode("utf-8", "replace")
        logs.append("=== colprof ===\n" + col_log.strip())

        built_icc = work / "target.icm"
        if not built_icc.exists():
            built_icc = work / "target.icc"
        if p_col.returncode != 0 or not built_icc.exists():
            raise RuntimeError("生成 ICC 配置文件失败：\n" + col_log[-1200:])

        # 3. Argyll profcheck: compute CIEDE2000 verification accuracy
        p_chk = _run_hidden(
            [str(_argyll_bin("profcheck")), "-k", "-v1", str(ti3_path), str(built_icc)],
            cwd=work,
            timeout=60,
        )
        chk_log = (p_chk.stdout + p_chk.stderr).decode("utf-8", "replace")
        logs.append("=== profcheck ===\n" + chk_log.strip())
        avg_de, rms_de, peak_de = _parse_profcheck_de(chk_log)

        # 4. Fit D50 DNG ColorMatrix1 / ForwardMatrix1 from measured .ti3
        rgbs, xyzs = _parse_ti3_rgb_xyz(ti3_path)
        cm1, fwd1 = _fit_dng_matrices(rgbs, xyzs)

        # 5. Persist .icc, .json metadata, and diagnostic overlay .png in PROFILES_DIR
        final_icc = PROFILES_DIR / f"{safe_name}.icc"
        final_meta = PROFILES_DIR / f"{safe_name}.json"
        final_diag = PROFILES_DIR / f"{safe_name}_diag.png"
        shutil.copy2(built_icc, final_icc)

        # Clear stale cached 3D LUT if overwriting an existing profile name
        old_lut = final_icc.with_suffix(".lut33.npy")
        if old_lut.exists():
            old_lut.unlink(missing_ok=True)

        diag_saved: Path | None = None
        if diag_tif.exists():
            try:
                d_arr = tifffile.imread(diag_tif)
                if d_arr.dtype == np.uint16:
                    d_arr = (d_arr >> 8).astype(np.uint8)
                Image.fromarray(d_arr).save(final_diag, format="PNG")
                diag_saved = final_diag
            except Exception:  # noqa: BLE001
                diag_saved = None

        meta = {
            "profile_name": profile_name,
            "batch_id": ref_info.batch_id,
            "originator": ref_info.originator,
            "manufacturer": ref_info.manufacturer,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "chart_template": cht_path.name,
            "profile_type": profile_type,
            "quality": quality,
            "patch_count": int(len(rgbs)),
            "avg_de2000": avg_de,
            "rms_de2000": rms_de,
            "peak_de2000": peak_de,
            "illuminant1": 23,  # D50
            "color_matrix1": cm1.tolist(),
            "forward_matrix1": fwd1.tolist(),
        }
        final_meta.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")

        return It8CalibrationResult(
            icc_path=final_icc,
            meta_path=final_meta,
            diag_png_path=diag_saved,
            profile_name=profile_name,
            batch_id=ref_info.batch_id,
            patch_count=int(len(rgbs)),
            avg_de2000=avg_de,
            rms_de2000=rms_de,
            peak_de2000=peak_de,
            color_matrix1=cm1,
            forward_matrix1=fwd1,
            log_text="\n\n".join(logs),
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)


def list_saved_profiles() -> list[It8ColorProfile]:
    """List all .icc / .icm profiles available in ``PROFILES_DIR``."""
    PROFILES_DIR.mkdir(parents=True, exist_ok=True)
    profiles: list[It8ColorProfile] = []
    for p in sorted(PROFILES_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.suffix.lower() not in {".icc", ".icm"} or not p.is_file():
            continue
        meta_p = p.with_suffix(".json")
        meta: dict = {}
        if meta_p.exists():
            try:
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                meta = {}
        cm1 = np.asarray(meta["color_matrix1"], dtype=np.float64) if "color_matrix1" in meta else None
        fwd1 = np.asarray(meta["forward_matrix1"], dtype=np.float64) if "forward_matrix1" in meta else None
        profiles.append(
            It8ColorProfile(
                icc_path=p,
                name=str(meta.get("profile_name") or p.stem),
                batch_id=str(meta.get("batch_id") or ""),
                avg_de2000=meta.get("avg_de2000"),
                peak_de2000=meta.get("peak_de2000"),
                color_matrix1=cm1,
                forward_matrix1=fwd1,
                illuminant1=int(meta.get("illuminant1", 23)),
            )
        )
    return profiles
