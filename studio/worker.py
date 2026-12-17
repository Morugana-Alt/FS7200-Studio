# SPDX-License-Identifier: GPL-3.0-or-later
"""Background QThread worker for hardware scanning, IR dust removal, geometry/perspective warp, and export."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path

import studio.paths  # noqa: F401  # Registers portable PYOPTICFILM_CACHE_DIR before pyopticfilm loads

import numpy as np
import tifffile
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from pyopticfilm.device.select import model_for_device, model_is_scan_ready
from pyopticfilm.exceptions import ScanCancelled
from pyopticfilm.image import load_rgb16_tiff
from pyopticfilm.scan.calibrate import default_cache_path
from pyopticfilm.scan.geometry import compute_geometry
from pyopticfilm.scanner import Scanner
from pyopticfilm.usb.device import UsbDeviceInfo, find_devices
from studio.auto_crop import (
    GeometryTransform,
    HalfFrameSplit,
    Quad,
    apply_geometry_transform,
    detect_auto_crop,
    detect_half_frame_split,
    extract_quad_region,
)
from studio.film_preview import (
    ColorGrade,
    FilmMode,
    apply_color_grade_to_linear,
    compute_base_linear_positive,
    render_film_preview,
)
from studio.ir_dust import IrDustResult, remove_ir_dust
from studio.it8_calib import It8ColorProfile
from studio.raw_export import (
    save_hdri_tiff64,
    save_linear_dng,
    save_linear_tiff16,
    save_positive_image,
)


@dataclass(frozen=True)
class DeviceSummary:
    device_id: str
    model_name: str
    vendor: str
    resolutions_dpi: tuple[int, ...]
    supports_infrared: bool
    supports_me: bool
    scan_ready: bool


@dataclass(frozen=True)
class ScanJob:
    device_id: str | None
    dpi: int
    is_prescan: bool
    area: tuple[float, float, float, float] | None
    infrared: bool
    multi_exposure: bool
    auto_exposure: bool
    ir_strength: float
    ir_force: bool
    film_mode: FilmMode
    icc_profile: It8ColorProfile | None
    transform: GeometryTransform
    half_frame: bool
    auto_export: bool
    export_dir: Path
    save_dng: bool
    save_tiff: bool
    save_hdri: bool
    save_png: bool
    save_jpg: bool
    jpg_quality: int
    grade: ColorGrade = ColorGrade()
    single_quad: Quad | None = None
    half_quads: tuple[Quad | None, Quad | None] = (None, None)


@dataclass(frozen=True)
class ScanPayload:
    rgb16: np.ndarray
    ir16: np.ndarray | None
    cleaned_rgb16: np.ndarray | None
    dust_result: IrDustResult | None
    half_split: HalfFrameSplit | None
    dpi: int
    is_prescan: bool
    model_name: str
    exported_paths: tuple[Path, ...]
    applied_transform: GeometryTransform | None = None
    applied_single_quad: Quad | None = None
    applied_half_quads: tuple[Quad | None, Quad | None] = (None, None)
    was_cropped_area: bool = False


@dataclass(frozen=True)
class ExportJob:
    rgb16: np.ndarray
    ir16: np.ndarray | None
    cleaned_rgb16: np.ndarray | None
    dpi: int
    model_name: str
    film_mode: FilmMode
    icc_profile: It8ColorProfile | None
    export_dir: Path
    save_dng: bool
    save_tiff: bool
    save_hdri: bool
    save_png: bool
    save_jpg: bool
    jpg_quality: int
    use_cleaned: bool
    transform: GeometryTransform = GeometryTransform()
    single_quad: Quad | None = None
    half_frame: bool = False
    half_quads: tuple[Quad | None, Quad | None] = (None, None)
    grade: ColorGrade = ColorGrade()


def _next_frame_stem(folder: Path, prefix: str = "FS7200") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    idx = 1
    existing = set()
    for p in folder.iterdir():
        if p.is_file() and p.name.startswith(f"{prefix}_"):
            stem = p.stem
            parts = stem.split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                existing.add(int(parts[1]))
    if existing:
        idx = max(existing) + 1
    return folder / f"{prefix}_{idx:04d}"


def _write_one_frame(
    *,
    stem: Path,
    raw_rgb16: np.ndarray,
    primary_rgb16: np.ndarray,
    ir16: np.ndarray | None,
    dpi: int,
    model_name: str,
    film_mode: FilmMode,
    active_icc: It8ColorProfile | None,
    save_dng: bool,
    save_tiff: bool,
    save_hdri: bool,
    save_png: bool,
    save_jpg: bool,
    jpg_quality: int,
    grade: ColorGrade | None = None,
    finished_rgb8: np.ndarray | None = None,
) -> list[Path]:
    written: list[Path] = []
    icc_bytes = active_icc.icc_bytes if active_icc is not None else None

    if save_dng:
        written.append(
            save_linear_dng(
                primary_rgb16,
                stem.with_suffix(".dng"),
                dpi=dpi,
                model=model_name,
                ir16=None,
                color_matrix1=active_icc.color_matrix1 if active_icc is not None else None,
                forward_matrix1=active_icc.forward_matrix1 if active_icc is not None else None,
                illuminant1=active_icc.illuminant1 if active_icc is not None else 21,
                profile_name=active_icc.name if active_icc is not None else None,
            )
        )

    if save_tiff:
        written.append(
            save_linear_tiff16(
                primary_rgb16,
                stem.with_suffix(".tif"),
                dpi=dpi,
                model=model_name,
                icc_profile=icc_bytes,
            )
        )

    if save_hdri and ir16 is not None:
        written.append(
            save_hdri_tiff64(
                raw_rgb16,
                ir16,
                stem.parent / f"{stem.name}_HDRi.tif",
                dpi=dpi,
                model=model_name,
                icc_profile=icc_bytes,
            )
        )

    if save_png or save_jpg:
        if finished_rgb8 is not None:
            rgb8 = finished_rgb8
        else:
            rgb8 = render_film_preview(
                primary_rgb16,
                film_mode,
                auto_levels=True,
                icc_profile=active_icc,
                grade=grade,
            )
        if save_png:
            written.append(save_positive_image(rgb8, stem.with_suffix(".png"), dpi=dpi))
        if save_jpg:
            written.append(
                save_positive_image(
                    rgb8,
                    stem.with_suffix(".jpg"),
                    dpi=dpi,
                    jpeg_quality=jpg_quality,
                )
            )
    return written


def _perform_export(
    *,
    rgb16: np.ndarray,
    ir16: np.ndarray | None,
    cleaned_rgb16: np.ndarray | None,
    dpi: int,
    model_name: str,
    film_mode: FilmMode,
    icc_profile: It8ColorProfile | None,
    export_dir: Path,
    save_dng: bool,
    save_tiff: bool,
    save_hdri: bool,
    save_png: bool,
    save_jpg: bool,
    jpg_quality: int,
    use_cleaned: bool,
    transform: GeometryTransform = GeometryTransform(),
    single_quad: Quad | None = None,
    half_frame: bool = False,
    half_quads: tuple[Quad | None, Quad | None] = (None, None),
    grade: ColorGrade | None = None,
) -> tuple[Path, ...]:
    raw_t = apply_geometry_transform(rgb16, transform)
    primary_base = cleaned_rgb16 if (use_cleaned and cleaned_rgb16 is not None) else rgb16
    primary_t = raw_t if primary_base is rgb16 else apply_geometry_transform(primary_base, transform)
    ir_t = apply_geometry_transform(ir16, transform) if ir16 is not None else None

    stem = _next_frame_stem(export_dir)
    active_icc = icc_profile if film_mode == "positive" else None

    # Render finished 8-bit positive ONCE on the full primary_base (identical Stage-1 + Stage-2
    # + geometry pipeline as the GUI canvas preview) BEFORE cropping single_quad or half-frame
    # boxes, guaranteeing bit-for-bit WYSIWYG parity between preview and exported JPG/PNG.
    finished_full_u8_t: np.ndarray | None = None
    if save_png or save_jpg:
        base_lin_full = compute_base_linear_positive(
            primary_base,
            film_mode,
            auto_levels=True,
            icc_profile=active_icc,
            film_base_rgb=grade.film_base_rgb if grade is not None else None,
            film_base_locked=grade.film_base_locked if grade is not None else False,
        )
        graded_u8 = apply_color_grade_to_linear(base_lin_full, grade=grade)
        finished_full_u8_t = apply_geometry_transform(graded_u8, transform)

    if half_frame:
        q1, q2 = half_quads
        if q1 is None and q2 is None:
            ac = detect_auto_crop(primary_t, ir16=ir_t, film_mode=film_mode, display_rgb8=finished_full_u8_t)
            split = detect_half_frame_split(primary_t, crop_norm=ac.crop_norm if ac.found_border else None)
            q1, q2 = split.box1, split.box2

        written: list[Path] = []
        for idx, q in enumerate((q1, q2), start=1):
            if q is None:
                continue
            r_f = extract_quad_region(raw_t, q)
            p_f = extract_quad_region(primary_t, q)
            i_f = extract_quad_region(ir_t, q) if ir_t is not None else None
            u8_f = extract_quad_region(finished_full_u8_t, q) if finished_full_u8_t is not None else None
            sub_stem = stem.parent / f"{stem.name}_{idx}"
            written.extend(
                _write_one_frame(
                    stem=sub_stem,
                    raw_rgb16=r_f,
                    primary_rgb16=p_f,
                    ir16=i_f,
                    dpi=dpi,
                    model_name=model_name,
                    film_mode=film_mode,
                    active_icc=active_icc,
                    save_dng=save_dng,
                    save_tiff=save_tiff,
                    save_hdri=save_hdri,
                    save_png=save_png,
                    save_jpg=save_jpg,
                    jpg_quality=jpg_quality,
                    grade=grade,
                    finished_rgb8=u8_f,
                )
            )
        return tuple(written)

    raw_c = extract_quad_region(raw_t, single_quad)
    pri_c = extract_quad_region(primary_t, single_quad)
    ir_c = extract_quad_region(ir_t, single_quad) if ir_t is not None else None
    u8_c = extract_quad_region(finished_full_u8_t, single_quad) if finished_full_u8_t is not None else None
    return tuple(
        _write_one_frame(
            stem=stem,
            raw_rgb16=raw_c,
            primary_rgb16=pri_c,
            ir16=ir_c,
            dpi=dpi,
            model_name=model_name,
            film_mode=film_mode,
            active_icc=active_icc,
            save_dng=save_dng,
            save_tiff=save_tiff,
            save_hdri=save_hdri,
            save_png=save_png,
            save_jpg=save_jpg,
            jpg_quality=jpg_quality,
            grade=grade,
            finished_rgb8=u8_c,
        )
    )


def _find_sidecar_ir(rgb_path: Path) -> Path | None:
    stem = rgb_path.stem
    parent = rgb_path.parent
    candidates = [
        parent / f"{stem}_IR.tif",
        parent / f"{stem}_ir.tif",
        parent / f"{stem}-ir.tif",
        parent / f"{stem}_ir16.tif",
    ]
    for old, new in [
        ("rgb16", "ir16"),
        ("RGB16", "IR16"),
        ("colour", "ir_plane"),
        ("color", "ir_plane"),
        ("rgb", "ir"),
    ]:
        if old in stem:
            candidates.append(parent / f"{stem.replace(old, new)}{rgb_path.suffix}")
            candidates.append(parent / f"{stem.replace(old, new)}.tif")
    for c in candidates:
        if c.exists() and c.resolve() != rgb_path.resolve():
            return c
    return None


def load_offline_scan(path: Path) -> tuple[np.ndarray, np.ndarray | None, int]:
    """Load a 16-bit RGB TIFF / HDRi multi-page TIFF / DNG and optional IR sidecar."""
    ext = path.suffix.lower()
    if ext == ".dng":
        with tifffile.TiffFile(path) as tif:
            rgb = None
            ir = None
            dpi = 1800
            for page in tif.pages:
                if page.ndim == 3 and page.shape[2] == 3 and page.dtype == np.uint16:
                    rgb = np.ascontiguousarray(page.asarray())
                for sub_off in getattr(page, "subifds", None) or ():
                    tif.filehandle.seek(sub_off)
                    sub = tifffile.TiffPage(tif, index=0)
                    if sub.ndim == 3 and sub.shape[2] == 3 and sub.dtype == np.uint16:
                        rgb = np.ascontiguousarray(sub.asarray())
                if page.ndim == 2 and page.dtype == np.uint16 and rgb is not None and page.shape == rgb.shape[:2]:
                    ir = np.ascontiguousarray(page.asarray())
            if rgb is None:
                raise ValueError("未在 DNG 中找到 16-bit LinearRaw RGB 图像数据")
            return rgb, ir, dpi

    with tifffile.TiffFile(path) as tif:
        if len(tif.pages) >= 2:
            p0 = tif.pages[0]
            p1 = tif.pages[1]
            arr0 = np.asarray(p0.asarray())
            arr1 = np.asarray(p1.asarray())
            if arr0.ndim == 3 and arr0.shape[2] == 3 and arr1.ndim == 2 and arr1.shape == arr0.shape[:2]:
                rgb, dpi = load_rgb16_tiff(path)
                return rgb, np.ascontiguousarray(arr1.astype(np.uint16)), dpi

    rgb, dpi = load_rgb16_tiff(path)
    ir = None
    ir_path = _find_sidecar_ir(path)
    if ir_path is not None:
        arr_ir = np.asarray(tifffile.imread(ir_path))
        if arr_ir.ndim == 3:
            arr_ir = arr_ir[:, :, 0]
        if arr_ir.shape == rgb.shape[:2]:
            ir = np.ascontiguousarray(arr_ir.astype(np.uint16))
    return rgb, ir, dpi


class StudioWorker(QObject):
    """Runs blocking USB scanning, IR dust cleaning, and file export off the GUI thread."""

    devices_ready = pyqtSignal(list, object)
    stage_changed = pyqtSignal(str)
    progress_changed = pyqtSignal(int)
    scan_finished = pyqtSignal(object)
    dust_finished = pyqtSignal(object)
    export_finished = pyqtSignal(tuple)
    park_finished = pyqtSignal(str)
    error_occurred = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    @pyqtSlot()
    def refresh_devices(self) -> None:
        try:
            infos: list[UsbDeviceInfo] = find_devices(supported_only=True)
            summaries: list[DeviceSummary] = []
            for info in infos:
                model = model_for_device(info.product_id, getattr(info, "bcd_device", 0))
                summaries.append(
                    DeviceSummary(
                        device_id=info.device_id,
                        model_name=model.model,
                        vendor=model.vendor,
                        resolutions_dpi=tuple(sorted(model.resolutions_dpi)),
                        supports_infrared=bool(getattr(model, "supports_infrared", False)),
                        supports_me=bool(getattr(model, "supports_multi_exposure", False)),
                        scan_ready=bool(model_is_scan_ready(model)),
                    )
                )
            diag = None
            if not summaries:
                try:
                    from pyopticfilm.usb.win_usbscan import diagnose_usbscan_problem

                    diag = diagnose_usbscan_problem()
                except Exception:  # noqa: BLE001
                    diag = None
            self.devices_ready.emit(summaries, diag)
        except Exception as exc:  # noqa: BLE001
            self.devices_ready.emit([], None)
            self.error_occurred.emit(f"枚举设备失败：{exc}")

    @pyqtSlot(object)
    def run_scan(self, job: ScanJob) -> None:
        self._cancel_event.clear()
        try:
            self.stage_changed.emit("连接并预热扫描仪…")
            self.progress_changed.emit(2)
            with Scanner.open(job.device_id) as scanner:
                scanner.calibrator.cache.reuse_saved = True
                scanner.calibrator.cache.load()

                scanner.warmup(home=True, lamp=True, cancel=self._cancel_event)
                if self._cancel_event.is_set():
                    self.cancelled.emit()
                    return

                scan_area = None if job.is_prescan else job.area
                use_multi = False if job.is_prescan else job.multi_exposure
                use_ir = False if job.is_prescan else job.infrared

                geo = compute_geometry(job.dpi, model=scanner.model, area=scan_area)
                has_color_calib = scanner.calibrator.find_for_scan(method="transparency", geometry=geo) is not None
                has_ir_calib = (not use_ir) or (
                    scanner.calibrator.find_for_scan(method="infrared", geometry=geo) is not None
                )
                has_calib = has_color_calib and has_ir_calib

                # When a cropped scan is the very first scan at a new DPI, calibrate
                # the full TA width once so every future crop/full-frame scan reuses it.
                if scan_area is not None and not has_calib and getattr(scanner.model, "asic", "") != "GL128":
                    if not has_color_calib:
                        self.stage_changed.emit(f"首次 {job.dpi} dpi 全幅校准（一次缓存，后续裁切免重校）…")
                        scanner.calibrator.run(
                            resolution=job.dpi,
                            mode="color",
                            area=None,
                            cancel=self._cancel_event,
                        )
                    if use_ir and not has_ir_calib:
                        self.stage_changed.emit(f"首次 {job.dpi} dpi 红外全幅校准（一次缓存）…")
                        scanner.calibrator.run(
                            resolution=job.dpi,
                            mode="infrared",
                            area=None,
                            cancel=self._cancel_event,
                        )
                    has_calib = True

                if not has_calib:
                    label = f"首次 {job.dpi} dpi 校准与扫描（仅首遍较慢）…"
                elif job.is_prescan:
                    label = "快速预扫中…"
                elif use_ir:
                    label = f"扫描 {job.dpi} dpi (RGB + IR)…"
                else:
                    label = f"扫描 {job.dpi} dpi…"
                self.stage_changed.emit(label)

                def _on_prog(frac: float) -> None:
                    pct = 5 + int(max(0.0, min(1.0, frac)) * 75)
                    self.progress_changed.emit(pct)

                base_lperiod = int(getattr(scanner.model, "exposure_lperiod", 14000))
                single_exp = None if (use_multi or (not job.is_prescan and job.auto_exposure)) else base_lperiod

                img = scanner.scan(
                    resolution=job.dpi,
                    mode="color",
                    area=scan_area,
                    progress=_on_prog,
                    cancel=self._cancel_event,
                    apply_calib=True,
                    multi_exposure=use_multi,
                    infrared=use_ir,
                    single_pass_exposure=single_exp,
                )
                model_name = scanner.model.model

                if not use_ir and not use_multi:
                    self.stage_changed.emit("扫描头回位…")
                    self.progress_changed.emit(84)
                    scanner.park()

            if self._cancel_event.is_set():
                self.cancelled.emit()
                return

            cleaned_rgb: np.ndarray | None = None
            dust_res: IrDustResult | None = None
            if not job.is_prescan and use_ir and img.ir is not None:
                self.stage_changed.emit("IR 红外自动除尘修复中…")
                self.progress_changed.emit(88)
                dust_res = remove_ir_dust(
                    img.rgb,
                    img.ir,
                    strength=job.ir_strength,
                    dpi=img.dpi,
                    force=job.ir_force,
                )
                cleaned_rgb = dust_res.cleaned_rgb

            half_split: HalfFrameSplit | None = None
            export_half_quads: tuple[Quad | None, Quad | None] = (None, None)
            if not job.is_prescan and job.half_frame:
                if job.half_quads[0] is not None or job.half_quads[1] is not None:
                    # Honor the exact user-selected half-frame boxes from prescan without re-cropping.
                    export_half_quads = job.half_quads
                else:
                    target_rgb = apply_geometry_transform(cleaned_rgb if cleaned_rgb is not None else img.rgb, job.transform)
                    ir_t = apply_geometry_transform(img.ir, job.transform) if img.ir is not None else None
                    ac = detect_auto_crop(target_rgb, ir16=ir_t, film_mode=job.film_mode)
                    half_split = detect_half_frame_split(
                        target_rgb,
                        crop_norm=ac.crop_norm if ac.found_border else None,
                    )
                    export_half_quads = (half_split.box1, half_split.box2)

            exported: tuple[Path, ...] = ()
            export_error: str | None = None
            if not job.is_prescan and job.auto_export and (
                job.save_dng or job.save_tiff or job.save_hdri or job.save_png or job.save_jpg
            ):
                self.stage_changed.emit("正在保存文件…")
                self.progress_changed.emit(95)
                try:
                    exported = _perform_export(
                        rgb16=img.rgb,
                        ir16=img.ir,
                        cleaned_rgb16=cleaned_rgb,
                        dpi=img.dpi,
                        model_name=model_name,
                        film_mode=job.film_mode,
                        icc_profile=job.icc_profile,
                        export_dir=job.export_dir,
                        save_dng=job.save_dng,
                        save_tiff=job.save_tiff,
                        save_hdri=job.save_hdri,
                        save_png=job.save_png,
                        save_jpg=job.save_jpg,
                        jpg_quality=job.jpg_quality,
                        use_cleaned=cleaned_rgb is not None,
                        transform=job.transform,
                        single_quad=job.single_quad,
                        half_frame=job.half_frame,
                        half_quads=export_half_quads,
                        grade=job.grade,
                    )
                except Exception as exc:  # noqa: BLE001
                    export_error = str(exc)

            self.progress_changed.emit(100)
            self.stage_changed.emit("就绪")
            self.scan_finished.emit(
                ScanPayload(
                    rgb16=img.rgb,
                    ir16=img.ir,
                    cleaned_rgb16=cleaned_rgb,
                    dust_result=dust_res,
                    half_split=half_split,
                    dpi=img.dpi,
                    is_prescan=job.is_prescan,
                    model_name=model_name,
                    exported_paths=exported,
                    applied_transform=None if job.is_prescan else job.transform,
                    applied_single_quad=None if job.is_prescan else job.single_quad,
                    applied_half_quads=(None, None) if job.is_prescan else export_half_quads,
                    was_cropped_area=(not job.is_prescan and scan_area is not None),
                )
            )
            if export_error is not None:
                self.error_occurred.emit(
                    f"扫描已完成并载入画布，但自动保存文件失败：{export_error}\n\n"
                    "无需重新扫描，可直接点击左侧「导出」重试保存。"
                )
        except ScanCancelled:
            self.stage_changed.emit("已安全停止")
            self.progress_changed.emit(0)
            self.cancelled.emit()
        except Exception as exc:  # noqa: BLE001
            self.stage_changed.emit("出错")
            self.progress_changed.emit(0)
            msg = str(exc)
            if "timed out" in msg.lower() or "usbscan" in msg.lower() or "link status" in msg.lower():
                msg += "\n\n如扫描仪无响应，请关闭扫描仪电源等待 5 秒后重新开机，再点击右上角 ↻ 刷新连接。"
            self.error_occurred.emit(msg)

    @pyqtSlot(object, object, float, int, bool)
    def run_ir_dust(self, rgb16: np.ndarray, ir16: np.ndarray, strength: float, dpi: int, force: bool) -> None:
        try:
            self.stage_changed.emit("计算 IR 除尘…")
            res = remove_ir_dust(rgb16, ir16, strength=strength, dpi=dpi, force=force)
            self.stage_changed.emit("就绪")
            self.dust_finished.emit(res)
        except Exception as exc:  # noqa: BLE001
            self.stage_changed.emit("出错")
            self.error_occurred.emit(f"IR 除尘失败：{exc}")

    @pyqtSlot(object)
    def run_export(self, job: ExportJob) -> None:
        try:
            self.stage_changed.emit("正在导出…")
            paths = _perform_export(
                rgb16=job.rgb16,
                ir16=job.ir16,
                cleaned_rgb16=job.cleaned_rgb16,
                dpi=job.dpi,
                model_name=job.model_name,
                film_mode=job.film_mode,
                icc_profile=job.icc_profile,
                export_dir=job.export_dir,
                save_dng=job.save_dng,
                save_tiff=job.save_tiff,
                save_hdri=job.save_hdri,
                save_png=job.save_png,
                save_jpg=job.save_jpg,
                jpg_quality=job.jpg_quality,
                use_cleaned=job.use_cleaned,
                transform=job.transform,
                single_quad=job.single_quad,
                half_frame=job.half_frame,
                half_quads=job.half_quads,
                grade=job.grade,
            )
            self.stage_changed.emit("就绪")
            self.export_finished.emit(paths)
        except Exception as exc:  # noqa: BLE001
            self.stage_changed.emit("出错")
            self.error_occurred.emit(f"导出失败：{exc}")

    @pyqtSlot(object)
    def park_scanner(self, device_id: str | None) -> None:
        try:
            self.stage_changed.emit("正在回位并关灯…")
            with Scanner.open(device_id) as scanner:
                scanner.park()
                scanner.lamp_off()
            self.stage_changed.emit("就绪")
            self.park_finished.emit("扫描头已回位并关闭光源")
        except Exception as exc:  # noqa: BLE001
            self.stage_changed.emit("出错")
            self.error_occurred.emit(f"回位失败：{exc}")

    @pyqtSlot()
    def clear_calib_cache(self) -> None:
        try:
            p = default_cache_path()
            if p.exists():
                p.unlink()
            self.park_finished.emit("校准缓存已清除，下次扫描将重新测量")
        except Exception as exc:  # noqa: BLE001
            self.error_occurred.emit(f"清除缓存失败：{exc}")
