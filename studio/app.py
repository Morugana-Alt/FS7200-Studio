# SPDX-License-Identifier: GPL-3.0-or-later
"""FS7200 Studio — Darkroom-grade PyQt6 scanning & IR dust removal workstation."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPropertyAnimation,
    QSize,
    Qt,
    QThread,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedLayout,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from studio import __version__ as STUDIO_VERSION
from studio.auto_crop import (
    GeometryTransform,
    Quad,
    apply_geometry_transform,
    detect_auto_crop,
    detect_half_frame_split,
    is_full_frame_quad,
    quad_bounding_rect,
    remap_quad_to_rect,
    untransform_norm_rect,
)
from studio.canvas import FilmCanvas
from studio.film_preview import (
    ColorGrade,
    FilmMode,
    apply_color_grade_to_linear,
    apply_levels_to_linear_u16,
    apply_linear_tone,
    compute_base_linear_positive,
    detect_film_leader_base,
    linear_to_u16_index,
    render_film_preview,
    render_ir_preview,
    render_mask_overlay,
    sample_film_base_at_point,
    suggest_auto_levels,
    wb_from_neutral_rgb,
    wb_rgb_gains,
)
from studio.histogram import HistogramWidget
from studio.ir_dust import IrDustResult
from studio.it8_calib import It8CalibrationResult, It8ColorProfile, list_saved_profiles
from studio.it8_dialog import It8CalibrationDialog
from studio.paths import DEFAULT_BROWSE_DIR, DEFAULT_EXPORT_DIR, get_cache_dir
from studio.worker import (
    DeviceSummary,
    ExportJob,
    ScanJob,
    ScanPayload,
    StudioWorker,
    load_offline_scan,
)

ViewMode = Literal["original", "cleaned", "split", "mask", "ir"]


def _prefs_path() -> Path:
    return get_cache_dir() / "studio_prefs.json"


def _load_prefs() -> dict[str, Any]:
    path = _prefs_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_prefs(updates: dict[str, Any]) -> None:
    path = _prefs_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        merged = _load_prefs()
        merged.update(updates)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001
        pass

STYLESHEET = """
QMainWindow {
    background-color: #0E1014;
    color: #E6EAF0;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QWidget {
    background-color: transparent;
    color: #E6EAF0;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

#RootStage {
    background-color: #0E1014;
}

#Sidebar {
    background-color: #151820;
    border-right: 1px solid #232834;
}

#RightPanel {
    background-color: #151820;
    border-left: 1px solid #232834;
}

QScrollArea#RightScroll,
QScrollArea#SideScroll {
    background-color: transparent;
    border: none;
}

QScrollArea#RightScroll QScrollBar:vertical,
QScrollArea#SideScroll QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 2px 0;
}

QScrollArea#RightScroll QScrollBar::handle:vertical,
QScrollArea#SideScroll QScrollBar::handle:vertical {
    background: #2C3344;
    border-radius: 3px;
    min-height: 24px;
}

QScrollArea#RightScroll QScrollBar::handle:vertical:hover,
QScrollArea#SideScroll QScrollBar::handle:vertical:hover {
    background: #444F68;
}

QScrollArea#RightScroll QScrollBar::add-line:vertical,
QScrollArea#RightScroll QScrollBar::sub-line:vertical,
QScrollArea#RightScroll QScrollBar::add-page:vertical,
QScrollArea#RightScroll QScrollBar::sub-page:vertical,
QScrollArea#SideScroll QScrollBar::add-line:vertical,
QScrollArea#SideScroll QScrollBar::sub-line:vertical,
QScrollArea#SideScroll QScrollBar::add-page:vertical,
QScrollArea#SideScroll QScrollBar::sub-page:vertical {
    background: transparent;
    height: 0px;
}

#BaseCard {
    background-color: #1B1F29;
    border: 1px solid #272D3B;
    border-radius: 9px;
}

QSlider#TempSlider::groove:horizontal {
    height: 4px;
    border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #3B82F6, stop:0.5 #2B3242, stop:1 #E59A3D);
}

QSlider#TempSlider::sub-page:horizontal {
    background: transparent;
}

QSlider#TintSlider::groove:horizontal {
    height: 4px;
    border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #22C55E, stop:0.5 #2B3242, stop:1 #D946EF);
}

QSlider#TintSlider::sub-page:horizontal {
    background: transparent;
}

QSlider#BipolarSlider::groove:horizontal {
    height: 4px;
    border-radius: 2px;
    background: #252B38;
}

QSlider#BipolarSlider::sub-page:horizontal {
    background: transparent;
}

#TopBar {
    background-color: #13161D;
    border-bottom: 1px solid #232834;
}

#CropBar {
    background-color: #151922;
    border-bottom: 1px solid #222734;
}

QToolButton#HalfBtn1 {
    background-color: #1D212C;
    color: #B4BCCB;
    border: 1px solid #2B3140;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 500;
}

QToolButton#HalfBtn1:checked {
    background-color: #2C2217;
    color: #F5B056;
    border-color: #DF912E;
    font-weight: 600;
}

QToolButton#HalfBtn2 {
    background-color: #1D212C;
    color: #B4BCCB;
    border: 1px solid #2B3140;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 500;
}

QToolButton#HalfBtn2:checked {
    background-color: #162633;
    color: #38BDF8;
    border-color: #38BDF8;
    font-weight: 600;
}

#StatusBar {
    background-color: #12151B;
    border-top: 1px solid #232834;
}

#DeviceCard {
    background-color: #1B1F29;
    border: 1px solid #272D3B;
    border-radius: 10px;
}

QLabel#SectionTitle {
    color: #7D8799;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.8px;
}

QLabel#DeviceTitle {
    color: #F2F5FA;
    font-size: 13px;
    font-weight: 600;
}

QLabel#DeviceMeta {
    color: #8892A6;
    font-size: 11px;
}

QLabel#PathLabel {
    background-color: #1B1F29;
    border: 1px solid #262C3A;
    border-radius: 6px;
    padding: 5px 8px;
    color: #B8C1D1;
    font-size: 11px;
}

QLabel#InfoBadge {
    background-color: #232836;
    color: #8E99AD;
    border: 1px solid #30374A;
    border-radius: 8px;
    font-size: 10px;
    font-weight: 700;
    min-width: 16px;
    max-width: 16px;
    min-height: 16px;
    max-height: 16px;
}

QLabel#InfoBadge:hover {
    color: #E59A3D;
    border-color: #E59A3D;
}

QFrame#Divider {
    background-color: #222733;
    max-height: 1px;
    min-height: 1px;
}

QPushButton {
    background-color: #1E232E;
    color: #DCE2EC;
    border: 1px solid #2D3342;
    border-radius: 7px;
    padding: 7px 12px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #262C3A;
    border-color: #3A4256;
}

QPushButton:pressed {
    background-color: #1A1E28;
}

QPushButton:disabled {
    background-color: #171A22;
    color: #555E70;
    border-color: #20242F;
}

QPushButton#PrimaryBtn {
    background-color: #DF912E;
    color: #0E1014;
    border: 1px solid #EB9E3B;
    font-weight: 700;
    padding: 9px 14px;
    border-radius: 8px;
}

QPushButton#PrimaryBtn:hover {
    background-color: #EB9F3E;
    border-color: #F3AE54;
}

QPushButton#PrimaryBtn:pressed {
    background-color: #C77D20;
}

QPushButton#PrimaryBtn:disabled {
    background-color: #3A2E1F;
    color: #7D6A52;
    border-color: #463723;
}

QPushButton#SecondaryBtn {
    background-color: #202532;
    color: #E8ECF4;
    border: 1px solid #32394A;
    font-weight: 600;
    padding: 9px 14px;
    border-radius: 8px;
}

QPushButton#SecondaryBtn:hover {
    background-color: #2A3142;
    border-color: #434D64;
}

QPushButton#CancelBtn {
    background-color: #2A191B;
    color: #FF7670;
    border: 1px solid #632B2E;
    font-weight: 600;
    padding: 9px 14px;
    border-radius: 8px;
}

QPushButton#CancelBtn:hover {
    background-color: #3A2023;
    border-color: #88383C;
}

QPushButton#SegBtn {
    background-color: #1A1E28;
    color: #9BA5B7;
    border: 1px solid #262C3A;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#SegBtn:hover {
    color: #E6EAF0;
    background-color: #222735;
}

QPushButton#SegBtn:checked {
    background-color: #2A3142;
    color: #F5B056;
    border-color: #D98B2B;
    font-weight: 600;
}

QPushButton#ChipBtn {
    background-color: #191D26;
    color: #95A0B2;
    border: 1px solid #262C3A;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
}

QPushButton#ChipBtn:hover {
    background-color: #212634;
    color: #E2E7F0;
}

QPushButton#ChipBtn:checked {
    background-color: #26211A;
    color: #F5B056;
    border-color: #C97F24;
    font-weight: 600;
}

QPushButton#TopPill {
    background-color: transparent;
    color: #8F99AC;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 9px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#TopPill:hover {
    background-color: #1E2330;
    color: #E6EAF0;
}

QPushButton#TopPill:checked {
    background-color: #262C3B;
    color: #F5B056;
    border-color: #384056;
    font-weight: 600;
}

QPushButton#TopPill:disabled, QPushButton#TopPill:checked:disabled {
    background-color: transparent;
    border-color: transparent;
    color: #424A59;
    font-weight: 500;
}

QToolButton#IconBtn {
    background-color: #1E232F;
    color: #BAC3D4;
    border: 1px solid #2A3040;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 12px;
}

QToolButton#IconBtn:hover {
    background-color: #282F40;
    color: #FFFFFF;
    border-color: #3D465E;
}

QToolButton#IconBtn:disabled {
    background-color: #171A22;
    color: #485060;
    border-color: #212530;
}

QToolButton#IconBtn:checked {
    background-color: #2B241A;
    color: #F5B056;
    border-color: #D98B2B;
}

QToolButton#GhostBtn {
    background-color: transparent;
    color: #8892A6;
    border: none;
    padding: 2px 6px;
    font-size: 11px;
}

QToolButton#GhostBtn:hover {
    color: #E59A3D;
}

QCheckBox {
    spacing: 8px;
    color: #DCE2EC;
    font-size: 13px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #394256;
    background-color: #181C24;
}

QCheckBox::indicator:hover {
    border-color: #D98B2B;
}

QCheckBox::indicator:checked {
    background-color: #DF912E;
    border-color: #EB9E3B;
}

QCheckBox::indicator:disabled {
    background-color: #14171E;
    border-color: #252A36;
}

QSlider::groove:horizontal {
    height: 4px;
    background: #252B38;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background: #DF912E;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    background: #F2F5FA;
    border: 2px solid #DF912E;
    width: 12px;
    height: 12px;
    margin: -5px 0;
    border-radius: 7px;
}

QSlider::handle:horizontal:disabled {
    background: #4A5263;
    border-color: #363C4A;
}

QProgressBar {
    background-color: #1D222D;
    border: none;
    border-radius: 3px;
    max-height: 5px;
    min-height: 5px;
}

QProgressBar::chunk {
    background-color: #DF912E;
    border-radius: 3px;
}

QComboBox {
    background-color: #1B1F29;
    border: 1px solid #2A3040;
    border-radius: 6px;
    padding: 5px 22px 5px 8px;
    color: #DCE2EC;
    font-size: 12px;
}

QComboBox:hover {
    border-color: #3D465E;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 20px;
    border: none;
}

QComboBox::down-arrow {
    width: 0;
    height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid #8892A6;
}

QComboBox QAbstractItemView {
    background-color: #1B1F29;
    color: #E6EAF0;
    border: 1px solid #30374A;
    selection-background-color: #2A3142;
    selection-color: #F5B056;
}

QToolTip {
    background-color: #1F2430;
    color: #E6EAF0;
    border: 1px solid #384154;
    padding: 6px 8px;
    border-radius: 6px;
    font-size: 12px;
}
"""


class ToggleSwitch(QAbstractButton):
    """Smooth animated darkroom toggle switch."""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(36, 20)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"thumb_pos", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def _get_pos(self) -> float:
        return self._pos

    def _set_pos(self, val: float) -> None:
        self._pos = float(val)
        self.update()

    thumb_pos = pyqtProperty(float, _get_pos, _set_pos)

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if self.signalsBlocked():
            self._anim.stop()
            self._pos = 1.0 if checked else 0.0
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self.width(), self.height()
        r = h / 2.0
        enabled = self.isEnabled()

        # Interpolate track color from charcoal to amber
        if not enabled:
            track = QColor("#222631")
            thumb = QColor("#545D6E")
        else:
            t = self._pos
            c0 = QColor("#293040")
            c1 = QColor("#DF912E")
            track = QColor(
                int(c0.red() + (c1.red() - c0.red()) * t),
                int(c0.green() + (c1.green() - c0.green()) * t),
                int(c0.blue() + (c1.blue() - c0.blue()) * t),
            )
            thumb = QColor("#F5F7FA")

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(0, 0, w, h, r, r)

        margin = 2.5
        d = h - 2 * margin
        x = margin + self._pos * (w - 2 * margin - d)
        p.setBrush(thumb)
        p.drawEllipse(int(round(x)), int(round(margin)), int(round(d)), int(round(d)))


def _info_badge(tooltip: str) -> QLabel:
    lbl = QLabel("i")
    lbl.setObjectName("InfoBadge")
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setToolTip(tooltip)
    return lbl


def _make_app_icon() -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setBrush(QColor("#181C24"))
    p.setPen(QColor("#DF912E"))
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    # Minimalist film frame sprocket motif
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#DF912E"))
    for y in (14, 28, 42):
        p.drawRoundedRect(10, y, 6, 8, 2, 2)
        p.drawRoundedRect(48, y, 6, 8, 2, 2)
    p.setBrush(QColor("#293040"))
    p.drawRoundedRect(20, 14, 24, 36, 3, 3)
    p.setBrush(QColor("#F2F5FA"))
    p.drawEllipse(26, 26, 12, 12)
    p.end()
    return QIcon(pm)


class FS7200StudioWindow(QMainWindow):
    """Main darkroom workstation window for Uniscan FS7200 ICE."""

    _sig_refresh_devices = pyqtSignal()
    _sig_run_scan = pyqtSignal(object)
    _sig_run_ir_dust = pyqtSignal(object, object, float, int, bool)
    _sig_run_export = pyqtSignal(object)
    _sig_park = pyqtSignal(object)
    _sig_clear_calib = pyqtSignal()

    def __init__(self, initial_file: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"FS7200 Studio v{STUDIO_VERSION}")
        self.setWindowIcon(_make_app_icon())
        self.resize(1480, 860)
        self.setMinimumSize(1280, 780)

        # State
        self._devices: list[DeviceSummary] = []
        self._active_device: DeviceSummary | None = None
        self._busy: bool = False
        self._export_dir: Path = DEFAULT_EXPORT_DIR

        self._rgb16: np.ndarray | None = None
        self._ir16: np.ndarray | None = None
        self._cleaned_rgb16: np.ndarray | None = None
        self._dust_result: IrDustResult | None = None
        self._image_dpi: int = 900
        self._image_model: str = "Uniscan FS7200 ICE"
        self._is_prescan_image: bool = False
        self._is_offline_image: bool = False
        self._canvas_is_full_ta: bool = True

        prefs = _load_prefs()
        self._auto_mirror_h: bool = bool(prefs.get("auto_mirror_h", False))

        self._film_mode: FilmMode = "positive"
        self._view_mode: ViewMode = "cleaned"
        self._prefer_cleaned_on_next_dust: bool = False
        self._profiles: list[It8ColorProfile] = []
        self._active_profile: It8ColorProfile | None = None
        self._transform: GeometryTransform = GeometryTransform(flip_h=self._auto_mirror_h)
        self._grade: ColorGrade = ColorGrade()

        # Preview cache: stage-1 pre-grade float32 linear positive + stage-2 8-bit buffers
        self._base_lin_orig: np.ndarray | None = None
        self._base_lin_clean: np.ndarray | None = None
        self._base_orig_u8: np.ndarray | None = None
        self._base_clean_u8: np.ndarray | None = None
        self._base_mask_u8: np.ndarray | None = None
        self._base_ir_u8: np.ndarray | None = None
        self._orig_u8: np.ndarray | None = None
        self._clean_u8: np.ndarray | None = None
        self._mask_u8: np.ndarray | None = None
        self._ir_u8: np.ndarray | None = None

        # Fast interactive proxy cache (<= 1280 px) for silky 60fps dragging on 3600/7200 dpi scans
        self._proxy_lin_orig: np.ndarray | None = None
        self._proxy_lin_clean: np.ndarray | None = None
        self._proxy_mask_raw: np.ndarray | None = None
        self._proxy_toned_key: tuple[float, float, float, float, float] | None = None
        self._proxy_toned_orig_u16: np.ndarray | None = None
        self._proxy_toned_clean_u16: np.ndarray | None = None
        self._proxy_hist_u8: np.ndarray | None = None
        self._fullres_dirty: bool = False

        # Background thread & worker
        self._thread = QThread(self)
        self._worker = StudioWorker()
        self._worker.moveToThread(self._thread)
        self._thread.start()

        self._sig_refresh_devices.connect(self._worker.refresh_devices)
        self._sig_run_scan.connect(self._worker.run_scan)
        self._sig_run_ir_dust.connect(self._worker.run_ir_dust)
        self._sig_run_export.connect(self._worker.run_export)
        self._sig_park.connect(self._worker.park_scanner)
        self._sig_clear_calib.connect(self._worker.clear_calib_cache)

        self._worker.devices_ready.connect(self._on_devices_ready)
        self._worker.stage_changed.connect(self._on_stage_changed)
        self._worker.progress_changed.connect(self._on_progress_changed)
        self._worker.scan_finished.connect(self._on_scan_finished)
        self._worker.dust_finished.connect(self._on_dust_finished)
        self._worker.export_finished.connect(self._on_export_finished)
        self._worker.park_finished.connect(self._on_notice)
        self._worker.error_occurred.connect(self._on_error)
        self._worker.cancelled.connect(self._on_cancelled)

        # Debounce live IR strength slider recomputation
        self._ir_debounce = QTimer(self)
        self._ir_debounce.setSingleShot(True)
        self._ir_debounce.setInterval(180)
        self._ir_debounce.timeout.connect(self._recompute_ir_dust)

        # Frame-coalesced 60fps interactive grading timer + idle full-res commit timer
        self._grade_drag_timer = QTimer(self)
        self._grade_drag_timer.setSingleShot(True)
        self._grade_drag_timer.setInterval(16)
        self._grade_drag_timer.timeout.connect(self._render_interactive_grade)

        self._grade_commit_timer = QTimer(self)
        self._grade_commit_timer.setSingleShot(True)
        self._grade_commit_timer.setInterval(220)
        self._grade_commit_timer.timeout.connect(self._commit_fullres_if_needed)

        self._build_ui()
        self._sync_transform_widgets()
        self._reload_profiles()
        self._bind_shortcuts()
        self._update_controls_state()

        # Kick off initial hardware detection after event loop starts
        QTimer.singleShot(80, self._sig_refresh_devices.emit)
        if initial_file is not None and initial_file.exists():
            QTimer.singleShot(140, lambda: self.load_file(initial_file))

    def _build_ui(self) -> None:
        root = QWidget(self)
        root.setObjectName("RootStage")
        self.setCentralWidget(root)
        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Body = Left Sidebar + Center Viewport Stack + Right Persistent Histogram & Color Panel
        body = QWidget()
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        body_layout.addWidget(self._build_sidebar())
        body_layout.addWidget(self._build_workspace(), 1)
        body_layout.addWidget(self._build_right_panel())
        main_layout.addWidget(body, 1)

        # Bottom Status Bar
        main_layout.addWidget(self._build_status_bar())

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(298)
        outer = QVBoxLayout(sidebar)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Device Card (pinned at top)
        dev_wrap = QWidget()
        dw = QVBoxLayout(dev_wrap)
        dw.setContentsMargins(16, 14, 16, 8)
        dw.setSpacing(0)

        dev_card = QFrame()
        dev_card.setObjectName("DeviceCard")
        dev_layout = QHBoxLayout(dev_card)
        dev_layout.setContentsMargins(12, 10, 10, 10)
        dev_layout.setSpacing(10)

        self._status_dot = QLabel()
        self._status_dot.setFixedSize(9, 9)
        self._set_dot_color("#6B7280")
        dev_layout.addWidget(self._status_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        dev_text = QVBoxLayout()
        dev_text.setSpacing(2)
        self._lbl_device = QLabel("检测扫描仪…")
        self._lbl_device.setObjectName("DeviceTitle")
        self._lbl_device_meta = QLabel("USBSCAN 原生直连")
        self._lbl_device_meta.setObjectName("DeviceMeta")
        dev_text.addWidget(self._lbl_device)
        dev_text.addWidget(self._lbl_device_meta)
        dev_layout.addLayout(dev_text, 1)

        self._btn_refresh = QToolButton()
        self._btn_refresh.setObjectName("IconBtn")
        self._btn_refresh.setText("↻")
        self._btn_refresh.setStyleSheet("font-size: 14px; padding: 0;")
        self._btn_refresh.setToolTip("刷新扫描仪连接")
        self._btn_refresh.setFixedSize(28, 28)
        self._btn_refresh.clicked.connect(self._sig_refresh_devices.emit)
        dev_layout.addWidget(self._btn_refresh)

        self._btn_park = QToolButton()
        self._btn_park.setObjectName("IconBtn")
        self._btn_park.setText("⌂")
        self._btn_park.setStyleSheet("font-size: 14px; padding: 0;")
        self._btn_park.setToolTip("扫描头回位并关闭光源")
        self._btn_park.setFixedSize(28, 28)
        self._btn_park.clicked.connect(self._on_park_clicked)
        dev_layout.addWidget(self._btn_park)

        dw.addWidget(dev_card)
        outer.addWidget(dev_wrap)

        # Scrollable middle controls (fits without scrolling on desktop; scrolls cleanly on 780p)
        scroll = QScrollArea()
        scroll.setObjectName("SideScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        side_content = QWidget()
        layout = QVBoxLayout(side_content)
        layout.setContentsMargins(16, 2, 16, 8)
        layout.setSpacing(9)

        # 2. Resolution (DPI)
        layout.addWidget(self._section_label("分辨率 (DPI)"))
        self._dpi_group = QButtonGroup(self)
        self._dpi_group.setExclusive(True)
        dpi_row = QHBoxLayout()
        dpi_row.setSpacing(6)
        self._dpi_buttons: dict[int, QPushButton] = {}
        for dpi in (900, 1800, 3600, 7200):
            btn = QPushButton(str(dpi))
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            if dpi == 1800:
                btn.setChecked(True)
            self._dpi_group.addButton(btn, dpi)
            self._dpi_buttons[dpi] = btn
            dpi_row.addWidget(btn, 1)
        layout.addLayout(dpi_row)

        # 3. Film Type & Half-Frame
        layout.addWidget(self._section_label("胶片类型"))
        self._film_group = QButtonGroup(self)
        self._film_group.setExclusive(True)
        film_row = QHBoxLayout()
        film_row.setSpacing(6)
        self._film_buttons: dict[FilmMode, QPushButton] = {}
        for idx, (mode, title) in enumerate((("positive", "正片"), ("color_neg", "彩负"), ("bw_neg", "黑白"))):
            btn = QPushButton(title)
            btn.setObjectName("SegBtn")
            btn.setCheckable(True)
            if mode == "positive":
                btn.setChecked(True)
            btn.clicked.connect(lambda _chk, m=mode: self._on_film_mode_changed(m))
            self._film_group.addButton(btn, idx)
            self._film_buttons[mode] = btn
            film_row.addWidget(btn, 1)
        layout.addLayout(film_row)

        hf_row = QHBoxLayout()
        hf_row.setSpacing(6)
        lbl_hf = QLabel("半格底片自动分两张")
        lbl_hf.setStyleSheet("color: #DCE2EC; font-size: 12px;")
        hf_row.addWidget(lbl_hf)
        hf_row.addWidget(
            _info_badge(
                "针对半格相机（一格 35mm 内含左右两幅竖画）：\n"
                "自动识别中间黑条或透明片缝并去除，导出时自动保存为 _1、_2 两张独立图片。\n"
                "开启后可在画布上直接拖拽蓝色虚线微调分割位置。"
            )
        )
        hf_row.addStretch(1)
        self._chk_half = ToggleSwitch(checked=False)
        self._chk_half.toggled.connect(self._on_half_frame_toggled)
        hf_row.addWidget(self._chk_half)
        layout.addLayout(hf_row)

        mirror_row = QHBoxLayout()
        mirror_row.setSpacing(6)
        lbl_mirror = QLabel("扫描默认镜像翻转")
        lbl_mirror.setStyleSheet("color: #DCE2EC; font-size: 12px;")
        mirror_row.addWidget(lbl_mirror)
        mirror_row.addWidget(
            _info_badge(
                "开启后，每次预扫与正式扫描（含导出的 DNG / TIFF / HDRi / PNG / JPG）均自动左右镜像翻转，用于药膜面反装校正。\n"
                "此设置会自动记忆；单张例外可在「裁切/变换」中单独切换。"
            )
        )
        mirror_row.addStretch(1)
        self._chk_auto_mirror = ToggleSwitch(checked=self._auto_mirror_h)
        self._chk_auto_mirror.setToolTip("开启/关闭扫描图像默认自动左右镜像翻转")
        self._chk_auto_mirror.toggled.connect(self._on_auto_mirror_toggled)
        mirror_row.addWidget(self._chk_auto_mirror)
        layout.addLayout(mirror_row)

        layout.addWidget(self._divider())

        # 4. Hardware ICE IR Dust Removal & ME
        layout.addWidget(self._section_label("光学增强"))

        ir_row = QHBoxLayout()
        ir_row.setSpacing(6)
        lbl_ir = QLabel("IR 红外自动除尘 (ICE)")
        lbl_ir.setStyleSheet("color: #E2E7F0; font-size: 13px;")
        ir_row.addWidget(lbl_ir)
        ir_row.addWidget(
            _info_badge(
                "通过独立红外通道定位灰尘与划痕，在 16-bit 线性空间中自动修复。\n"
                "传统银盐黑白胶片会阻挡红外光，系统会自动识别并保护画面。"
            )
        )
        ir_row.addStretch(1)
        self._chk_ir = ToggleSwitch(checked=True)
        self._chk_ir.toggled.connect(self._on_ir_toggled)
        ir_row.addWidget(self._chk_ir)
        layout.addLayout(ir_row)

        # Strength slider row
        strength_box = QWidget()
        s_layout = QVBoxLayout(strength_box)
        s_layout.setContentsMargins(0, 0, 0, 2)
        s_layout.setSpacing(4)
        s_top = QHBoxLayout()
        s_top.setContentsMargins(0, 0, 0, 0)
        lbl_s = QLabel("灵敏度")
        lbl_s.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_ir_val = QLabel("标准 (55%)")
        self._lbl_ir_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        s_top.addWidget(lbl_s)
        s_top.addStretch(1)
        s_top.addWidget(self._lbl_ir_val)
        s_layout.addLayout(s_top)

        self._slider_ir = QSlider(Qt.Orientation.Horizontal)
        self._slider_ir.setRange(0, 100)
        self._slider_ir.setValue(55)
        self._slider_ir.valueChanged.connect(self._on_ir_strength_changed)
        s_layout.addWidget(self._slider_ir)
        layout.addWidget(strength_box)

        me_row = QHBoxLayout()
        me_row.setSpacing(6)
        lbl_me = QLabel("多重曝光 (ME)")
        lbl_me.setStyleSheet("color: #E2E7F0; font-size: 13px;")
        me_row.addWidget(lbl_me)
        me_row.addWidget(
            _info_badge(
                "连续拍摄标准曝光与长曝光两遍并融合，显著降低暗部噪点、提升动态范围。\n"
                "开启后扫描耗时约翻倍。"
            )
        )
        me_row.addStretch(1)
        self._chk_me = ToggleSwitch(checked=False)
        self._chk_me.toggled.connect(lambda _on: self._update_controls_state())
        me_row.addWidget(self._chk_me)
        layout.addLayout(me_row)

        ae_row = QHBoxLayout()
        ae_row.setSpacing(6)
        lbl_ae = QLabel("暗部自动延长曝光")
        lbl_ae.setStyleSheet("color: #E2E7F0; font-size: 13px;")
        ae_row.addWidget(lbl_ae)
        ae_row.addWidget(
            _info_badge(
                "关闭（推荐）：直接采用标准曝光单次快速扫描（预扫约 24 秒、1800 dpi 约 30 秒）。\n"
                "开启：先测光再延长积分时间，适合极厚重暗部负片降噪，耗时会增加。"
            )
        )
        ae_row.addStretch(1)
        self._chk_ae = ToggleSwitch(checked=False)
        ae_row.addWidget(self._chk_ae)
        layout.addLayout(ae_row)

        layout.addWidget(self._divider())

        # 4b. IT8.7/1-1993 Color Calibration (ICC)
        it8_head = QHBoxLayout()
        it8_head.addWidget(self._section_label("色彩配置 (IT8.7/1 ICC)"))
        it8_head.addWidget(
            _info_badge(
                "使用 IT8.7/1-1993 标准色卡（如 LaserSoft E100404）通过 ArgyllCMS 生成专业 ICC 配置文件。\n"
                "启用后：实时应用 3D LUT 预览，48-bit TIFF 自动内嵌 ICC，DNG 自动写入校准矩阵。"
            )
        )
        it8_head.addStretch(1)
        layout.addLayout(it8_head)

        it8_row = QHBoxLayout()
        it8_row.setSpacing(6)
        self._cmb_icc = QComboBox()
        self._cmb_icc.currentIndexChanged.connect(self._on_profile_selected)
        it8_row.addWidget(self._cmb_icc, 1)

        self._btn_it8 = QPushButton("IT8 校准")
        self._btn_it8.setFixedHeight(28)
        self._btn_it8.setStyleSheet("padding: 2px 10px; font-size: 12px;")
        self._btn_it8.clicked.connect(self._on_open_it8_dialog)
        it8_row.addWidget(self._btn_it8)
        layout.addLayout(it8_row)

        layout.addWidget(self._divider())

        # 5. Output Formats & Folder
        out_head = QHBoxLayout()
        out_head.addWidget(self._section_label("输出格式"))
        out_head.addWidget(
            _info_badge(
                "DNG (RAW)：标准 16-bit LinearRaw DNG，兼容 Photoshop / Camera Raw / Lightroom。\n"
                "TIFF：48-bit 线性无损 RGB（开启 IT8 自动内嵌 ICC）。\n"
                "HDRi：64-bit 多页 RGB+IR 归档 TIFF，兼容 SilverFast HDR / NegPy。\n"
                "成品 PNG / JPG：按当前胶片类型与 IT8 色彩渲染的即用成片。"
            )
        )
        out_head.addStretch(1)
        layout.addLayout(out_head)

        fmt_grid_1 = QHBoxLayout()
        fmt_grid_1.setSpacing(6)
        self._btn_fmt_dng = self._format_chip("DNG (RAW)", True)
        self._btn_fmt_tiff = self._format_chip("TIFF 48-bit", True)
        self._btn_fmt_hdri = self._format_chip("HDRi", False)
        fmt_grid_1.addWidget(self._btn_fmt_dng, 4)
        fmt_grid_1.addWidget(self._btn_fmt_tiff, 4)
        fmt_grid_1.addWidget(self._btn_fmt_hdri, 3)
        layout.addLayout(fmt_grid_1)

        fmt_grid_2 = QHBoxLayout()
        fmt_grid_2.setSpacing(6)
        self._btn_fmt_png = self._format_chip("成品 PNG", False)
        self._btn_fmt_jpg = self._format_chip("成品 JPG", False)
        self._btn_fmt_jpg.toggled.connect(self._on_jpg_toggled)
        fmt_grid_2.addWidget(self._btn_fmt_png, 1)
        fmt_grid_2.addWidget(self._btn_fmt_jpg, 1)
        layout.addLayout(fmt_grid_2)

        # Collapsible JPG quality slider (shown cleanly only when JPG export is selected)
        self._jpg_q_box = QWidget()
        jq_layout = QHBoxLayout(self._jpg_q_box)
        jq_layout.setContentsMargins(0, 0, 0, 0)
        jq_layout.setSpacing(8)
        lbl_jq = QLabel("JPG 质量")
        lbl_jq.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._slider_jpg_q = QSlider(Qt.Orientation.Horizontal)
        self._slider_jpg_q.setRange(60, 100)
        self._slider_jpg_q.setValue(95)
        self._slider_jpg_q.valueChanged.connect(self._on_jpg_quality_changed)
        self._lbl_jpg_q = QLabel("95%")
        self._lbl_jpg_q.setFixedWidth(34)
        self._lbl_jpg_q.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._lbl_jpg_q.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        jq_layout.addWidget(lbl_jq)
        jq_layout.addWidget(self._slider_jpg_q, 1)
        jq_layout.addWidget(self._lbl_jpg_q)
        self._jpg_q_box.setVisible(False)
        layout.addWidget(self._jpg_q_box)

        # Output folder picker
        dir_row = QHBoxLayout()
        dir_row.setSpacing(6)
        self._lbl_dir = QLabel(str(self._export_dir))
        self._lbl_dir.setObjectName("PathLabel")
        self._lbl_dir.setToolTip(str(self._export_dir))
        dir_row.addWidget(self._lbl_dir, 1)

        btn_pick = QToolButton()
        btn_pick.setObjectName("IconBtn")
        btn_pick.setText("…")
        btn_pick.setToolTip("选择输出目录")
        btn_pick.setFixedSize(28, 28)
        btn_pick.clicked.connect(self._on_pick_dir)
        dir_row.addWidget(btn_pick)

        btn_open_dir = QToolButton()
        btn_open_dir.setObjectName("IconBtn")
        btn_open_dir.setText("↗")
        btn_open_dir.setToolTip("在资源管理器中打开目录")
        btn_open_dir.setFixedSize(28, 28)
        btn_open_dir.clicked.connect(self._on_open_dir)
        dir_row.addWidget(btn_open_dir)
        layout.addLayout(dir_row)

        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        self._chk_autosave = ToggleSwitch(checked=True)
        save_row.addWidget(self._chk_autosave)
        lbl_auto = QLabel("扫后自动保存")
        lbl_auto.setStyleSheet("color: #C9D1DF; font-size: 12px;")
        save_row.addWidget(lbl_auto)
        save_row.addStretch(1)
        self._btn_export_now = QPushButton("导出")
        self._btn_export_now.setFixedHeight(28)
        self._btn_export_now.setStyleSheet("padding: 2px 12px; font-size: 12px;")
        self._btn_export_now.clicked.connect(self._on_export_now)
        save_row.addWidget(self._btn_export_now)
        layout.addLayout(save_row)

        layout.addStretch(1)
        scroll.setWidget(side_content)
        outer.addWidget(scroll, 1)

        # 6. Progress & Primary CTA Footer (pinned at bottom)
        footer_wrap = QWidget()
        fw = QVBoxLayout(footer_wrap)
        fw.setContentsMargins(16, 6, 16, 14)
        fw.setSpacing(8)

        self._progress_box = QWidget()
        p_layout = QVBoxLayout(self._progress_box)
        p_layout.setContentsMargins(0, 0, 0, 2)
        p_layout.setSpacing(5)
        p_top = QHBoxLayout()
        self._lbl_stage = QLabel("就绪")
        self._lbl_stage.setStyleSheet("color: #A5B0C4; font-size: 11px;")
        self._lbl_pct = QLabel("")
        self._lbl_pct.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        p_top.addWidget(self._lbl_stage)
        p_top.addStretch(1)
        p_top.addWidget(self._lbl_pct)
        p_layout.addLayout(p_top)

        self._progress = QProgressBar()
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        p_layout.addWidget(self._progress)
        self._progress_box.setVisible(False)
        fw.addWidget(self._progress_box)

        cta_row = QHBoxLayout()
        cta_row.setSpacing(8)
        self._btn_prescan = QPushButton("预扫")
        self._btn_prescan.setObjectName("SecondaryBtn")
        self._btn_prescan.clicked.connect(self._on_prescan_clicked)
        cta_row.addWidget(self._btn_prescan, 2)

        self._btn_scan = QPushButton("开始扫描")
        self._btn_scan.setObjectName("PrimaryBtn")
        self._btn_scan.clicked.connect(self._on_scan_clicked)
        cta_row.addWidget(self._btn_scan, 3)

        self._btn_cancel = QPushButton("取消扫描")
        self._btn_cancel.setObjectName("CancelBtn")
        self._btn_cancel.setVisible(False)
        self._btn_cancel.clicked.connect(self._on_cancel_clicked)
        cta_row.addWidget(self._btn_cancel, 5)
        fw.addLayout(cta_row)
        outer.addWidget(footer_wrap)

        return sidebar

    def _build_workspace(self) -> QWidget:
        ws = QWidget()
        layout = QVBoxLayout(ws)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Top View Toolbar
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(46)
        tb = QHBoxLayout(topbar)
        tb.setContentsMargins(14, 0, 14, 0)
        tb.setSpacing(4)

        self._view_group = QButtonGroup(self)
        self._view_group.setExclusive(True)
        self._view_buttons: dict[ViewMode, QPushButton] = {}
        for idx, (mode, label) in enumerate(
            (
                ("original", "原图"),
                ("cleaned", "IR 除尘后"),
                ("split", "分屏对比"),
                ("mask", "尘埃掩膜"),
                ("ir", "红外通道"),
            )
        ):
            btn = QPushButton(label)
            btn.setObjectName("TopPill")
            btn.setCheckable(True)
            if mode == "cleaned":
                btn.setChecked(True)
            btn.clicked.connect(lambda _chk, m=mode: self._on_view_mode_changed(m))
            self._view_group.addButton(btn, idx)
            self._view_buttons[mode] = btn
            tb.addWidget(btn)

        tb.addStretch(1)

        self._btn_auto_crop = QToolButton()
        self._btn_auto_crop.setObjectName("IconBtn")
        self._btn_auto_crop.setText("自动裁切")
        self._btn_auto_crop.setToolTip("自动识别片框与胶片边缘，裁切框四角/四边可直接拖拽微调")
        self._btn_auto_crop.clicked.connect(self._on_auto_crop_clicked)
        tb.addWidget(self._btn_auto_crop)

        self._btn_crop = QToolButton()
        self._btn_crop.setObjectName("IconBtn")
        self._btn_crop.setText("裁切/变换")
        self._btn_crop.setCheckable(True)
        self._btn_crop.setToolTip("展开裁切、旋转、翻转、角度拉直与自由四角工具条")
        self._btn_crop.toggled.connect(self._on_crop_toggled)
        tb.addWidget(self._btn_crop)

        self._btn_clear_crop = QToolButton()
        self._btn_clear_crop.setObjectName("IconBtn")
        self._btn_clear_crop.setText("全幅")
        self._btn_clear_crop.setVisible(False)
        self._btn_clear_crop.clicked.connect(self._on_clear_crops_clicked)
        tb.addWidget(self._btn_clear_crop)

        self._btn_open_file = QToolButton()
        self._btn_open_file.setObjectName("IconBtn")
        self._btn_open_file.setText("打开…")
        self._btn_open_file.setToolTip("打开已有 16-bit TIFF / HDRi / DNG 离线调试除尘或导出")
        self._btn_open_file.clicked.connect(self._on_open_file)
        tb.addWidget(self._btn_open_file)

        # Zoom controls
        zoom_sep = QFrame()
        zoom_sep.setFixedSize(1, 18)
        zoom_sep.setStyleSheet("background-color: #262C3A; margin: 0 4px;")
        tb.addWidget(zoom_sep)

        self._btn_zoom_out = QToolButton()
        self._btn_zoom_out.setObjectName("IconBtn")
        self._btn_zoom_out.setText("−")
        self._btn_zoom_out.setFixedWidth(26)
        self._btn_zoom_out.clicked.connect(lambda: self._canvas.zoom_step(1.0 / 1.25))
        tb.addWidget(self._btn_zoom_out)

        self._btn_zoom_fit = QToolButton()
        self._btn_zoom_fit.setObjectName("IconBtn")
        self._btn_zoom_fit.setText("适配")
        self._btn_zoom_fit.setFixedWidth(54)
        self._btn_zoom_fit.setToolTip("点击适配窗口（双击画面在适配与 100% 间切换）")
        self._btn_zoom_fit.clicked.connect(lambda: self._canvas.fit_to_view())
        tb.addWidget(self._btn_zoom_fit)

        self._btn_zoom_in = QToolButton()
        self._btn_zoom_in.setObjectName("IconBtn")
        self._btn_zoom_in.setText("+")
        self._btn_zoom_in.setFixedWidth(26)
        self._btn_zoom_in.clicked.connect(lambda: self._canvas.zoom_step(1.25))
        tb.addWidget(self._btn_zoom_in)

        layout.addWidget(topbar)

        # Slim Context Crop & Geometry Bar (shown when 裁切/变换 is active or crop/half-frame enabled)
        self._crop_bar = QFrame()
        self._crop_bar.setObjectName("CropBar")
        self._crop_bar.setFixedHeight(38)
        cb = QHBoxLayout(self._crop_bar)
        cb.setContentsMargins(14, 0, 14, 0)
        cb.setSpacing(6)

        self._btn_rot_l = QToolButton()
        self._btn_rot_l.setObjectName("IconBtn")
        self._btn_rot_l.setText("↶ 90°")
        self._btn_rot_l.setToolTip("逆时针旋转 90°")
        self._btn_rot_l.clicked.connect(lambda: self._on_rotate_step(-1))
        cb.addWidget(self._btn_rot_l)

        self._btn_rot_r = QToolButton()
        self._btn_rot_r.setObjectName("IconBtn")
        self._btn_rot_r.setText("↷ 90°")
        self._btn_rot_r.setToolTip("顺时针旋转 90°")
        self._btn_rot_r.clicked.connect(lambda: self._on_rotate_step(1))
        cb.addWidget(self._btn_rot_r)

        self._btn_flip_h = QToolButton()
        self._btn_flip_h.setObjectName("IconBtn")
        self._btn_flip_h.setText("⇄ 镜像")
        self._btn_flip_h.setCheckable(True)
        self._btn_flip_h.setToolTip("水平翻转（药膜面反装校正）")
        self._btn_flip_h.toggled.connect(self._on_flip_h_toggled)
        cb.addWidget(self._btn_flip_h)

        self._btn_flip_v = QToolButton()
        self._btn_flip_v.setObjectName("IconBtn")
        self._btn_flip_v.setText("⇅ 翻转")
        self._btn_flip_v.setCheckable(True)
        self._btn_flip_v.setToolTip("垂直翻转")
        self._btn_flip_v.toggled.connect(self._on_flip_v_toggled)
        cb.addWidget(self._btn_flip_v)

        sep1 = QFrame()
        sep1.setFixedSize(1, 18)
        sep1.setStyleSheet("background-color: #262C3A; margin: 0 3px;")
        cb.addWidget(sep1)

        lbl_ang = QLabel("拉直")
        lbl_ang.setStyleSheet("color: #8892A6; font-size: 11px;")
        cb.addWidget(lbl_ang)

        self._slider_angle = QSlider(Qt.Orientation.Horizontal)
        self._slider_angle.setRange(-150, 150)  # -15.0° .. +15.0°
        self._slider_angle.setValue(0)
        self._slider_angle.setFixedWidth(116)
        self._slider_angle.valueChanged.connect(self._on_angle_changed)
        cb.addWidget(self._slider_angle)

        self._btn_angle_val = QToolButton()
        self._btn_angle_val.setObjectName("GhostBtn")
        self._btn_angle_val.setText("0.0°")
        self._btn_angle_val.setFixedWidth(40)
        self._btn_angle_val.setToolTip("点击归零拉直角度")
        self._btn_angle_val.clicked.connect(lambda: self._slider_angle.setValue(0))
        cb.addWidget(self._btn_angle_val)

        sep2 = QFrame()
        sep2.setFixedSize(1, 18)
        sep2.setStyleSheet("background-color: #262C3A; margin: 0 3px;")
        cb.addWidget(sep2)

        self._btn_free_quad = QToolButton()
        self._btn_free_quad.setObjectName("IconBtn")
        self._btn_free_quad.setText("自由四角")
        self._btn_free_quad.setCheckable(True)
        self._btn_free_quad.setToolTip("独立拖拽 4 个角点贴合倾斜底片，导出时自动 16-bit 透视拉平")
        self._btn_free_quad.toggled.connect(self._on_free_quad_toggled)
        cb.addWidget(self._btn_free_quad)

        # Dual half-frame manual box selector (shown when half-frame mode is ON)
        self._half_bar_group = QWidget()
        hbg = QHBoxLayout(self._half_bar_group)
        hbg.setContentsMargins(4, 0, 0, 0)
        hbg.setSpacing(4)
        self._btn_half_1 = QToolButton()
        self._btn_half_1.setObjectName("HalfBtn1")
        self._btn_half_1.setText("选图 1")
        self._btn_half_1.setCheckable(True)
        self._btn_half_1.setChecked(True)
        self._btn_half_1.setToolTip("激活图 1 区域：可在画面上拖拽移动、改边角或重新框选")
        self._btn_half_1.clicked.connect(lambda: self._on_pick_half_slot(0))
        hbg.addWidget(self._btn_half_1)

        self._btn_half_2 = QToolButton()
        self._btn_half_2.setObjectName("HalfBtn2")
        self._btn_half_2.setText("选图 2")
        self._btn_half_2.setCheckable(True)
        self._btn_half_2.setToolTip("激活图 2 区域：可在画面上拖拽移动、改边角或重新框选")
        self._btn_half_2.clicked.connect(lambda: self._on_pick_half_slot(1))
        hbg.addWidget(self._btn_half_2)
        self._half_bar_group.setVisible(False)
        cb.addWidget(self._half_bar_group)

        cb.addStretch(1)

        self._btn_reset_geom = QToolButton()
        self._btn_reset_geom.setObjectName("GhostBtn")
        self._btn_reset_geom.setText("重置变换")
        self._btn_reset_geom.clicked.connect(self._on_reset_geometry)
        cb.addWidget(self._btn_reset_geom)

        self._crop_bar.setVisible(False)
        layout.addWidget(self._crop_bar)

        # Stacked Empty State + FilmCanvas
        stage = QWidget()
        self._stage_stack = QStackedLayout(stage)
        self._stage_stack.setContentsMargins(0, 0, 0, 0)

        self._empty_page = self._build_empty_state()
        self._canvas = FilmCanvas()
        self._canvas.crop_changed.connect(self._on_crop_changed)
        self._canvas.zoom_changed.connect(self._on_zoom_changed)
        self._canvas.active_half_changed.connect(self._on_canvas_active_half_changed)
        self._canvas.point_picked.connect(self._on_canvas_point_picked)
        self._canvas.pick_mode_changed.connect(self._on_pick_mode_changed)

        self._stage_stack.addWidget(self._empty_page)
        self._stage_stack.addWidget(self._canvas)
        self._stage_stack.setCurrentWidget(self._empty_page)

        layout.addWidget(stage, 1)
        return ws

    def _build_right_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("RightPanel")
        panel.setFixedWidth(276)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. Persistent Live Histogram (pinned at top — never scrolls away)
        hist_wrap = QWidget()
        hw = QVBoxLayout(hist_wrap)
        hw.setContentsMargins(14, 12, 14, 10)
        hw.setSpacing(8)

        hist_head = QHBoxLayout()
        hist_head.addWidget(self._section_label("直方图"))
        hist_head.addWidget(
            _info_badge(
                "实时显示当前画面（或裁切区域）的 RGB 与亮度分布。\n"
                "左右顶角指示点亮起表示暗部/高光溢出，拖动底部黑白三角可直接设定黑点与白点。"
            )
        )
        hist_head.addStretch(1)
        self._lbl_hist_scope = QLabel("全幅")
        self._lbl_hist_scope.setStyleSheet("color: #6E788B; font-size: 10px;")
        hist_head.addWidget(self._lbl_hist_scope)
        hw.addLayout(hist_head)

        self._histogram = HistogramWidget()
        self._histogram.levels_changed.connect(self._on_histogram_levels_changed)
        self._histogram.drag_finished.connect(self._on_grade_drag_finished)
        hw.addWidget(self._histogram)
        outer.addWidget(hist_wrap)
        outer.addWidget(self._divider())

        # Scrollable darkroom controls below the pinned Histogram
        scroll = QScrollArea()
        scroll.setObjectName("RightScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 10, 14, 14)
        layout.setSpacing(8)

        # 2. Film Leader Auto-Detection & Film Base Sampling
        base_head = QHBoxLayout()
        base_head.addWidget(self._section_label("片基取样"))
        base_head.addWidget(
            _info_badge(
                "放入空白片头/卷尾预扫，系统会自动识别片头并取样锁定片基颜色，供整卷底片反色复用。\n"
                "也可点击「吸管」在底片边缘空白处手动取样片基。"
            )
        )
        base_head.addStretch(1)
        self._btn_clear_base = QToolButton()
        self._btn_clear_base.setObjectName("GhostBtn")
        self._btn_clear_base.setText("清除")
        self._btn_clear_base.clicked.connect(self._on_clear_film_base)
        base_head.addWidget(self._btn_clear_base)
        layout.addLayout(base_head)

        base_card = QFrame()
        base_card.setObjectName("BaseCard")
        bc = QHBoxLayout(base_card)
        bc.setContentsMargins(10, 7, 10, 7)
        bc.setSpacing(9)

        self._base_swatch = QLabel()
        self._base_swatch.setFixedSize(24, 24)
        bc.addWidget(self._base_swatch, 0, Qt.AlignmentFlag.AlignVCenter)

        base_txt = QVBoxLayout()
        base_txt.setSpacing(1)
        self._lbl_base_state = QLabel("自动片基")
        self._lbl_base_state.setStyleSheet("color: #DCE2EC; font-size: 12px; font-weight: 600;")
        self._lbl_base_rgb = QLabel("未锁定")
        self._lbl_base_rgb.setStyleSheet("color: #7D8799; font-size: 10px;")
        base_txt.addWidget(self._lbl_base_state)
        base_txt.addWidget(self._lbl_base_rgb)
        bc.addLayout(base_txt, 1)

        self._chk_lock_base = ToggleSwitch(checked=False)
        self._chk_lock_base.setToolTip("锁定当前取样的片基颜色，整卷底片复用")
        self._chk_lock_base.toggled.connect(self._on_lock_base_toggled)
        bc.addWidget(self._chk_lock_base)
        layout.addWidget(base_card)

        base_btns = QHBoxLayout()
        base_btns.setSpacing(6)
        self._btn_detect_leader = QToolButton()
        self._btn_detect_leader.setObjectName("IconBtn")
        self._btn_detect_leader.setText("识别片头取样")
        self._btn_detect_leader.setToolTip("识别当前画面是否为片头/空白片基并自动取样锁定")
        self._btn_detect_leader.clicked.connect(self._on_detect_leader_clicked)
        base_btns.addWidget(self._btn_detect_leader, 1)

        self._btn_pick_base = QToolButton()
        self._btn_pick_base.setObjectName("IconBtn")
        self._btn_pick_base.setText("吸管")
        self._btn_pick_base.setCheckable(True)
        self._btn_pick_base.setToolTip("在画布上点击空白片基/片边手动取样")
        self._btn_pick_base.toggled.connect(lambda on: self._toggle_pick_mode("base", on))
        base_btns.addWidget(self._btn_pick_base)
        layout.addLayout(base_btns)

        auto_leader_row = QHBoxLayout()
        auto_leader_row.setSpacing(6)
        lbl_al = QLabel("扫到片头自动取样")
        lbl_al.setStyleSheet("color: #C9D1DF; font-size: 12px;")
        auto_leader_row.addWidget(lbl_al)
        auto_leader_row.addStretch(1)
        self._chk_auto_leader = ToggleSwitch(checked=True)
        self._chk_auto_leader.setToolTip("负片模式下，预扫或扫描到空白片头时自动取样并锁定片基颜色")
        auto_leader_row.addWidget(self._chk_auto_leader)
        layout.addLayout(auto_leader_row)

        layout.addWidget(self._divider())

        # 3. Tone (Exposure / Highlights / Shadows — preview & JPG/PNG only, never alters RAW)
        tone_head = QHBoxLayout()
        tone_head.addWidget(self._section_label("光影"))
        tone_head.addWidget(
            _info_badge(
                "预扫或扫描后实时微调曝光、高光与阴影，并同步应用于成品 JPG / PNG 导出。\n"
                "对导出的 DNG (RAW)、48-bit TIFF 与 HDRi 原始文件不起效，保持传感器原始线性数据。"
            )
        )
        tone_head.addStretch(1)
        self._btn_reset_tone = QToolButton()
        self._btn_reset_tone.setObjectName("GhostBtn")
        self._btn_reset_tone.setText("重置")
        self._btn_reset_tone.clicked.connect(self._on_reset_tone)
        tone_head.addWidget(self._btn_reset_tone)
        layout.addLayout(tone_head)

        # Exposure slider (-3.00 .. +3.00 EV)
        ev_top = QHBoxLayout()
        lbl_ev = QLabel("曝光")
        lbl_ev.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_ev_val = QLabel("0.00 EV")
        self._lbl_ev_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        ev_top.addWidget(lbl_ev)
        ev_top.addStretch(1)
        ev_top.addWidget(self._lbl_ev_val)
        layout.addLayout(ev_top)

        self._slider_ev = QSlider(Qt.Orientation.Horizontal)
        self._slider_ev.setObjectName("BipolarSlider")
        self._slider_ev.setRange(-300, 300)
        self._slider_ev.setSingleStep(5)
        self._slider_ev.setValue(0)
        self._slider_ev.valueChanged.connect(self._on_tone_slider_changed)
        self._slider_ev.sliderReleased.connect(self._on_grade_drag_finished)
        layout.addWidget(self._slider_ev)

        # Highlights slider (-100 .. +100)
        hi_top = QHBoxLayout()
        lbl_hi = QLabel("高光")
        lbl_hi.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_hi_val = QLabel("0")
        self._lbl_hi_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        hi_top.addWidget(lbl_hi)
        hi_top.addStretch(1)
        hi_top.addWidget(self._lbl_hi_val)
        layout.addLayout(hi_top)

        self._slider_hi = QSlider(Qt.Orientation.Horizontal)
        self._slider_hi.setObjectName("BipolarSlider")
        self._slider_hi.setRange(-100, 100)
        self._slider_hi.setValue(0)
        self._slider_hi.valueChanged.connect(self._on_tone_slider_changed)
        self._slider_hi.sliderReleased.connect(self._on_grade_drag_finished)
        layout.addWidget(self._slider_hi)

        # Shadows slider (-100 .. +100)
        sh_top = QHBoxLayout()
        lbl_sh = QLabel("阴影")
        lbl_sh.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_sh_val = QLabel("0")
        self._lbl_sh_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        sh_top.addWidget(lbl_sh)
        sh_top.addStretch(1)
        sh_top.addWidget(self._lbl_sh_val)
        layout.addLayout(sh_top)

        self._slider_sh = QSlider(Qt.Orientation.Horizontal)
        self._slider_sh.setObjectName("BipolarSlider")
        self._slider_sh.setRange(-100, 100)
        self._slider_sh.setValue(0)
        self._slider_sh.valueChanged.connect(self._on_tone_slider_changed)
        self._slider_sh.sliderReleased.connect(self._on_grade_drag_finished)
        layout.addWidget(self._slider_sh)

        layout.addWidget(self._divider())

        # 4. Custom White Balance (Temp / Tint + Neutral Eyedropper)
        wb_head = QHBoxLayout()
        wb_head.addWidget(self._section_label("白平衡"))
        wb_head.addStretch(1)
        self._btn_pick_wb = QToolButton()
        self._btn_pick_wb.setObjectName("IconBtn")
        self._btn_pick_wb.setText("吸管")
        self._btn_pick_wb.setCheckable(True)
        self._btn_pick_wb.setToolTip("点击画面中的中性灰或白色区域自动校准白平衡")
        self._btn_pick_wb.toggled.connect(lambda on: self._toggle_pick_mode("wb", on))
        wb_head.addWidget(self._btn_pick_wb)

        self._btn_reset_wb = QToolButton()
        self._btn_reset_wb.setObjectName("GhostBtn")
        self._btn_reset_wb.setText("重置")
        self._btn_reset_wb.clicked.connect(self._on_reset_wb)
        wb_head.addWidget(self._btn_reset_wb)
        layout.addLayout(wb_head)

        # Temp slider
        t_top = QHBoxLayout()
        lbl_t = QLabel("色温")
        lbl_t.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_temp_val = QLabel("0")
        self._lbl_temp_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        t_top.addWidget(lbl_t)
        t_top.addStretch(1)
        t_top.addWidget(self._lbl_temp_val)
        layout.addLayout(t_top)

        self._slider_temp = QSlider(Qt.Orientation.Horizontal)
        self._slider_temp.setObjectName("TempSlider")
        self._slider_temp.setRange(-100, 100)
        self._slider_temp.setValue(0)
        self._slider_temp.valueChanged.connect(self._on_wb_slider_changed)
        self._slider_temp.sliderReleased.connect(self._on_grade_drag_finished)
        layout.addWidget(self._slider_temp)

        # Tint slider
        g_top = QHBoxLayout()
        lbl_g = QLabel("色调")
        lbl_g.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_tint_val = QLabel("0")
        self._lbl_tint_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        g_top.addWidget(lbl_g)
        g_top.addStretch(1)
        g_top.addWidget(self._lbl_tint_val)
        layout.addLayout(g_top)

        self._slider_tint = QSlider(Qt.Orientation.Horizontal)
        self._slider_tint.setObjectName("TintSlider")
        self._slider_tint.setRange(-100, 100)
        self._slider_tint.setValue(0)
        self._slider_tint.valueChanged.connect(self._on_wb_slider_changed)
        self._slider_tint.sliderReleased.connect(self._on_grade_drag_finished)
        layout.addWidget(self._slider_tint)

        layout.addWidget(self._divider())

        # 5. Black Point & White Point (Sliders + Eyedroppers + Auto)
        lvl_head = QHBoxLayout()
        lvl_head.addWidget(self._section_label("黑点 / 白点"))
        lvl_head.addStretch(1)
        self._btn_auto_levels = QToolButton()
        self._btn_auto_levels.setObjectName("IconBtn")
        self._btn_auto_levels.setText("自动")
        self._btn_auto_levels.setToolTip("根据当前画面/裁切区域自动设定黑点与白点")
        self._btn_auto_levels.clicked.connect(self._on_auto_levels_clicked)
        lvl_head.addWidget(self._btn_auto_levels)

        self._btn_reset_levels = QToolButton()
        self._btn_reset_levels.setObjectName("GhostBtn")
        self._btn_reset_levels.setText("重置")
        self._btn_reset_levels.clicked.connect(self._on_reset_levels)
        lvl_head.addWidget(self._btn_reset_levels)
        layout.addLayout(lvl_head)

        # Black Point row
        bp_top = QHBoxLayout()
        lbl_bp = QLabel("黑点")
        lbl_bp.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_bp_val = QLabel("0.0%")
        self._lbl_bp_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        bp_top.addWidget(lbl_bp)
        bp_top.addStretch(1)
        bp_top.addWidget(self._lbl_bp_val)
        layout.addLayout(bp_top)

        bp_row = QHBoxLayout()
        bp_row.setSpacing(6)
        self._slider_bp = QSlider(Qt.Orientation.Horizontal)
        self._slider_bp.setObjectName("BipolarSlider")
        self._slider_bp.setRange(-250, 450)  # -25.0% .. +45.0%
        self._slider_bp.setValue(0)
        self._slider_bp.setToolTip("负值抬升暗部黑位，正值压深阴影与去除灰雾")
        self._slider_bp.valueChanged.connect(self._on_levels_slider_changed)
        self._slider_bp.sliderReleased.connect(self._on_grade_drag_finished)
        bp_row.addWidget(self._slider_bp, 1)

        self._btn_pick_black = QToolButton()
        self._btn_pick_black.setObjectName("IconBtn")
        self._btn_pick_black.setText("吸管")
        self._btn_pick_black.setCheckable(True)
        self._btn_pick_black.setToolTip("点击画面最暗阴影处设为黑点")
        self._btn_pick_black.toggled.connect(lambda on: self._toggle_pick_mode("black", on))
        bp_row.addWidget(self._btn_pick_black)
        layout.addLayout(bp_row)

        # White Point row
        wp_top = QHBoxLayout()
        lbl_wp = QLabel("白点")
        lbl_wp.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_wp_val = QLabel("100.0%")
        self._lbl_wp_val.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 600;")
        wp_top.addWidget(lbl_wp)
        wp_top.addStretch(1)
        wp_top.addWidget(self._lbl_wp_val)
        layout.addLayout(wp_top)

        wp_row = QHBoxLayout()
        wp_row.setSpacing(6)
        self._slider_wp = QSlider(Qt.Orientation.Horizontal)
        self._slider_wp.setRange(550, 1000)  # 55.0% .. 100.0%
        self._slider_wp.setValue(1000)
        self._slider_wp.valueChanged.connect(self._on_levels_slider_changed)
        self._slider_wp.sliderReleased.connect(self._on_grade_drag_finished)
        wp_row.addWidget(self._slider_wp, 1)

        self._btn_pick_white = QToolButton()
        self._btn_pick_white.setObjectName("IconBtn")
        self._btn_pick_white.setText("吸管")
        self._btn_pick_white.setCheckable(True)
        self._btn_pick_white.setToolTip("点击画面最亮高光处设为白点")
        self._btn_pick_white.toggled.connect(lambda on: self._toggle_pick_mode("white", on))
        wp_row.addWidget(self._btn_pick_white)
        layout.addLayout(wp_row)

        layout.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self._update_film_base_card()
        return panel

    def _build_empty_state(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(14)

        badge = QLabel()
        badge.setPixmap(_make_app_icon().pixmap(QSize(56, 56)))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(badge)

        title = QLabel("FS7200 胶片扫描工作台")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 18px; font-weight: 600; color: #E8ECF2;")
        layout.addWidget(title)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        b_pre = QPushButton("预扫胶片")
        b_pre.setObjectName("PrimaryBtn")
        b_pre.setFixedWidth(128)
        b_pre.clicked.connect(self._on_prescan_clicked)
        self._btn_empty_prescan = b_pre
        btn_row.addWidget(b_pre)

        b_open = QPushButton("打开已有扫描")
        b_open.setObjectName("SecondaryBtn")
        b_open.setFixedWidth(128)
        b_open.clicked.connect(self._on_open_file)
        btn_row.addWidget(b_open)

        layout.addLayout(btn_row)
        return page

    def _build_status_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(30)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(16)

        self._lbl_img_info = QLabel("未加载图像")
        self._lbl_img_info.setStyleSheet("color: #8892A6; font-size: 11px;")
        layout.addWidget(self._lbl_img_info)

        self._lbl_dust_info = QLabel("")
        self._lbl_dust_info.setStyleSheet("color: #E59A3D; font-size: 11px; font-weight: 500;")
        layout.addWidget(self._lbl_dust_info)

        layout.addStretch(1)

        self._lbl_crop_info = QLabel("全幅")
        self._lbl_crop_info.setStyleSheet("color: #8892A6; font-size: 11px;")
        layout.addWidget(self._lbl_crop_info)

        self._btn_clear_calib = QToolButton()
        self._btn_clear_calib.setObjectName("GhostBtn")
        self._btn_clear_calib.setText("重置校准")
        self._btn_clear_calib.setToolTip("清除本地暗场/白场校准缓存，下次扫描时重新校准")
        self._btn_clear_calib.clicked.connect(self._on_clear_calib_clicked)
        layout.addWidget(self._btn_clear_calib)

        return bar

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._on_open_file)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._on_export_now)
        QShortcut(QKeySequence("0"), self, activated=lambda: self._canvas.fit_to_view())
        QShortcut(QKeySequence("1"), self, activated=lambda: self._canvas.set_zoom(1.0))
        QShortcut(QKeySequence("Space"), self, activated=self._toggle_before_after)
        QShortcut(QKeySequence("Escape"), self, activated=lambda: self._canvas.set_pick_mode(None))

    @staticmethod
    def _section_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("SectionTitle")
        return lbl

    @staticmethod
    def _divider() -> QFrame:
        line = QFrame()
        line.setObjectName("Divider")
        return line

    @staticmethod
    def _format_chip(text: str, checked: bool) -> QPushButton:
        btn = QPushButton(text)
        btn.setObjectName("ChipBtn")
        btn.setCheckable(True)
        btn.setChecked(checked)
        return btn

    def _set_dot_color(self, hex_color: str) -> None:
        self._status_dot.setStyleSheet(f"background-color: {hex_color}; border-radius: 4px;")

    def _selected_dpi(self) -> int:
        checked = self._dpi_group.checkedId()
        return checked if checked > 0 else 1800

    def _update_controls_state(self) -> None:
        has_hw = self._active_device is not None and self._active_device.scan_ready
        has_img = self._rgb16 is not None
        has_ir = self._ir16 is not None
        has_clean = self._cleaned_rgb16 is not None

        self._btn_prescan.setVisible(not self._busy)
        self._btn_scan.setVisible(not self._busy)
        self._btn_cancel.setVisible(self._busy)
        self._progress_box.setVisible(self._busy)

        self._btn_prescan.setEnabled(has_hw and not self._busy)
        self._btn_scan.setEnabled(has_hw and not self._busy)
        self._btn_empty_prescan.setEnabled(has_hw and not self._busy)
        self._btn_park.setEnabled(has_hw and not self._busy)
        self._btn_refresh.setEnabled(not self._busy)
        self._btn_clear_calib.setEnabled(not self._busy)
        self._btn_export_now.setEnabled(has_img and not self._busy)
        self._btn_it8.setEnabled(not self._busy)
        self._cmb_icc.setEnabled(self._film_mode == "positive" and not self._busy)
        self._chk_ae.setEnabled(not self._chk_me.isChecked() and not self._busy)
        self._chk_auto_mirror.setEnabled(not self._busy)
        self._btn_auto_crop.setEnabled(has_img and not self._busy)
        self._btn_crop.setEnabled(has_img)
        self._half_bar_group.setVisible(self._chk_half.isChecked())
        has_custom_transform = self._transform != self._default_transform()
        show_crop_bar = has_img and (
            self._btn_crop.isChecked()
            or self._canvas.has_any_crop()
            or self._chk_half.isChecked()
            or has_custom_transform
        )
        self._crop_bar.setVisible(show_crop_bar)
        self._btn_zoom_out.setEnabled(has_img)
        self._btn_zoom_fit.setEnabled(has_img)
        self._btn_zoom_in.setEnabled(has_img)
        if not has_img:
            self._btn_zoom_fit.setText("适配")

        self._slider_ir.setEnabled(self._chk_ir.isChecked() and not self._busy)

        # Right-panel grading & film-base controls
        is_neg = self._film_mode in ("color_neg", "bw_neg")
        self._btn_detect_leader.setEnabled(has_img and not self._busy)
        self._btn_pick_base.setEnabled(has_img and not self._busy)
        self._chk_lock_base.setEnabled(self._grade.film_base_rgb is not None and not self._busy)
        self._btn_clear_base.setEnabled(self._grade.film_base_rgb is not None and not self._busy)
        self._chk_auto_leader.setEnabled(is_neg and not self._busy)

        self._btn_reset_tone.setEnabled(
            (
                abs(self._grade.exposure_ev) > 1e-3
                or abs(self._grade.highlights) > 0.1
                or abs(self._grade.shadows) > 0.1
            )
            and not self._busy
        )
        self._slider_ev.setEnabled(has_img and not self._busy)
        self._slider_hi.setEnabled(has_img and not self._busy)
        self._slider_sh.setEnabled(has_img and not self._busy)

        self._btn_pick_wb.setEnabled(has_img and not self._busy)
        self._btn_reset_wb.setEnabled(
            (abs(self._grade.wb_temp) > 0.1 or abs(self._grade.wb_tint) > 0.1) and not self._busy
        )
        self._slider_temp.setEnabled(has_img and not self._busy)
        self._slider_tint.setEnabled(has_img and not self._busy)

        self._btn_auto_levels.setEnabled(has_img and not self._busy)
        self._btn_reset_levels.setEnabled(
            (abs(self._grade.black_point) > 1e-3 or self._grade.white_point < 0.999) and not self._busy
        )
        self._slider_bp.setEnabled(has_img and not self._busy)
        self._slider_wp.setEnabled(has_img and not self._busy)
        self._btn_pick_black.setEnabled(has_img and not self._busy)
        self._btn_pick_white.setEnabled(has_img and not self._busy)

        # View pills availability
        self._view_buttons["original"].setEnabled(has_img)
        self._view_buttons["cleaned"].setEnabled(has_clean)
        self._view_buttons["split"].setEnabled(has_img and has_clean)
        self._view_buttons["mask"].setEnabled(has_img and self._dust_result is not None)
        self._view_buttons["ir"].setEnabled(has_ir)

        # Fallback to valid view mode if current unavailable
        if has_img and not self._view_buttons[self._view_mode].isEnabled():
            self._view_mode = "original"
            self._view_buttons["original"].setChecked(True)

    # ---- Slots & Actions ----

    def _on_devices_ready(self, devices: list[DeviceSummary], diag: tuple[str, str] | None = None) -> None:
        self._devices = devices
        ready = [d for d in devices if d.scan_ready]
        self._active_device = ready[0] if ready else (devices[0] if devices else None)

        if self._active_device is not None:
            self._set_dot_color("#34C759" if self._active_device.scan_ready else "#F59E0B")
            self._lbl_device.setText(self._active_device.model_name)
            self._lbl_device_meta.setText(f"已连接 · {self._active_device.device_id.split(':')[-4]}:{self._active_device.device_id.split(':')[-3]}")
            self._lbl_device_meta.setToolTip("")
            for dpi, btn in self._dpi_buttons.items():
                btn.setEnabled(dpi in self._active_device.resolutions_dpi)
            self._chk_ir.setEnabled(self._active_device.supports_infrared)
            self._chk_me.setEnabled(self._active_device.supports_me)
        elif diag is not None:
            short_title, detail_hint = diag
            self._set_dot_color("#F59E0B")
            self._lbl_device.setText("扫描仪未就绪")
            self._lbl_device_meta.setText(short_title)
            self._lbl_device_meta.setToolTip(detail_hint)
            self._lbl_dust_info.setText(detail_hint)
        else:
            self._set_dot_color("#6B7280")
            self._lbl_device.setText("未检测到扫描仪")
            self._lbl_device_meta.setText("请检查电源与 USB 连接")
            self._lbl_device_meta.setToolTip("")
        self._update_controls_state()

    def _on_film_mode_changed(self, mode: FilmMode) -> None:
        self._film_mode = mode
        if mode == "bw_neg" and self._chk_ir.isChecked():
            self._chk_ir.setChecked(False)
        elif mode in ("positive", "color_neg") and self._active_device and self._active_device.supports_infrared:
            self._chk_ir.setChecked(True)
        self._update_controls_state()
        self._rebuild_previews(reset_view=False)

    def _reload_profiles(self, select_name: str | None = None) -> None:
        self._profiles = list_saved_profiles()
        prev_name = select_name or (self._active_profile.name if self._active_profile else None)
        self._cmb_icc.blockSignals(True)
        self._cmb_icc.clear()
        self._cmb_icc.addItem("原始线性 (无配置)", None)
        target_idx = 0
        for i, prof in enumerate(self._profiles, start=1):
            label = prof.name
            if prof.avg_de2000 is not None:
                label = f"{prof.name} (ΔE {prof.avg_de2000:.2f})"
            self._cmb_icc.addItem(label, prof)
            if prev_name and prof.name == prev_name:
                target_idx = i
        self._cmb_icc.setCurrentIndex(target_idx)
        self._active_profile = self._cmb_icc.currentData()
        self._cmb_icc.blockSignals(False)

    def _on_profile_selected(self, _index: int) -> None:
        self._active_profile = self._cmb_icc.currentData()
        self._rebuild_previews(reset_view=False)

    def _on_open_it8_dialog(self) -> None:
        dlg = It8CalibrationDialog(initial_rgb16=self._rgb16, parent=self)
        if dlg.exec() == It8CalibrationDialog.DialogCode.Accepted:
            res = dlg.created_result()
            if res is not None:
                self._reload_profiles(select_name=res.profile_name)
                self._lbl_dust_info.setText(f"已启用 IT8 配置：{res.profile_name}")
                self._rebuild_previews(reset_view=False)
        else:
            # Refresh in case a profile was created before closing
            res = dlg.created_result()
            if res is not None:
                self._reload_profiles(select_name=res.profile_name)
                self._rebuild_previews(reset_view=False)

    def _on_ir_toggled(self, checked: bool) -> None:
        self._slider_ir.setEnabled(checked and not self._busy)
        if checked and self._rgb16 is not None and self._ir16 is not None and self._cleaned_rgb16 is None:
            self._recompute_ir_dust()

    def _on_ir_strength_changed(self, val: int) -> None:
        tier = "轻" if val < 35 else ("标准" if val <= 70 else "强")
        self._lbl_ir_val.setText(f"{tier} ({val}%)")
        if self._rgb16 is not None and self._ir16 is not None and self._chk_ir.isChecked() and not self._busy:
            self._ir_debounce.start()

    def _on_view_mode_changed(self, mode: ViewMode) -> None:
        self._view_mode = mode
        if self._fullres_dirty and self._proxy_lin_orig is not None:
            self._render_interactive_grade()
            self._grade_commit_timer.start()
        else:
            self._apply_canvas_view(reset_view=False)

    def _toggle_before_after(self) -> None:
        if self._rgb16 is None or self._cleaned_rgb16 is None:
            return
        nxt: ViewMode = "original" if self._view_mode == "cleaned" else "cleaned"
        self._view_mode = nxt
        self._view_buttons[nxt].setChecked(True)
        if self._fullres_dirty and self._proxy_lin_orig is not None:
            self._render_interactive_grade()
            self._grade_commit_timer.start()
        else:
            self._apply_canvas_view(reset_view=False)

    def _on_crop_toggled(self, on: bool) -> None:
        self._canvas.set_crop_enabled(on)
        self._update_controls_state()

    def _on_clear_crops_clicked(self) -> None:
        self._canvas.clear_all_crops()
        self._update_controls_state()

    def _on_rotate_step(self, delta: int) -> None:
        if self._rgb16 is None:
            return
        self._transform = GeometryTransform(
            rot90_steps=(self._transform.rot90_steps + delta) % 4,
            flip_h=self._transform.flip_h,
            flip_v=self._transform.flip_v,
            angle_deg=self._transform.angle_deg,
        )
        self._canvas.clear_all_crops()
        self._apply_transform_to_previews(reset_view=True)
        self._update_controls_state()

    def _default_flip_h(self, *, for_offline: bool | None = None) -> bool:
        offline = self._is_offline_image if for_offline is None else for_offline
        return False if offline else self._auto_mirror_h

    def _default_transform(self, *, for_offline: bool | None = None) -> GeometryTransform:
        return GeometryTransform(flip_h=self._default_flip_h(for_offline=for_offline))

    def _sync_transform_widgets(self) -> None:
        self._btn_flip_h.blockSignals(True)
        self._btn_flip_v.blockSignals(True)
        self._slider_angle.blockSignals(True)
        self._btn_flip_h.setChecked(self._transform.flip_h)
        self._btn_flip_v.setChecked(self._transform.flip_v)
        self._slider_angle.setValue(int(round(self._transform.angle_deg * 10.0)))
        deg = self._transform.angle_deg
        self._btn_angle_val.setText(f"{deg:+.1f}°" if abs(deg) >= 0.05 else "0.0°")
        self._btn_flip_h.blockSignals(False)
        self._btn_flip_v.blockSignals(False)
        self._slider_angle.blockSignals(False)

    def _on_auto_mirror_toggled(self, checked: bool) -> None:
        self._auto_mirror_h = bool(checked)
        _save_prefs({"auto_mirror_h": self._auto_mirror_h})
        if self._transform.flip_h != self._auto_mirror_h:
            self._transform = replace(self._transform, flip_h=self._auto_mirror_h)
            if self._rgb16 is not None:
                self._canvas.mirror_crops_h()
        self._sync_transform_widgets()
        if self._rgb16 is not None:
            self._apply_transform_to_previews(reset_view=False)
        self._update_controls_state()
        self._lbl_dust_info.setText(
            "已开启扫描默认镜像翻转（预扫、正式扫描与导出均自动左右翻转）"
            if self._auto_mirror_h
            else "已关闭扫描默认镜像翻转"
        )

    def _on_flip_h_toggled(self, checked: bool) -> None:
        changed = self._transform.flip_h != bool(checked)
        self._transform = replace(self._transform, flip_h=bool(checked))
        if changed and self._rgb16 is not None:
            self._canvas.mirror_crops_h()
        self._apply_transform_to_previews(reset_view=False)
        self._update_controls_state()

    def _on_flip_v_toggled(self, checked: bool) -> None:
        self._transform = replace(self._transform, flip_v=bool(checked))
        self._apply_transform_to_previews(reset_view=False)
        self._update_controls_state()

    def _on_angle_changed(self, raw_tenth: int) -> None:
        deg = raw_tenth / 10.0
        self._btn_angle_val.setText(f"{deg:+.1f}°" if abs(deg) >= 0.05 else "0.0°")
        self._transform = replace(self._transform, angle_deg=deg)
        self._apply_transform_to_previews(reset_view=False)
        self._update_controls_state()

    def _on_free_quad_toggled(self, checked: bool) -> None:
        self._canvas.set_free_corners(checked)
        if checked and self._rgb16 is not None and not self._canvas.has_any_crop():
            # Seed a clean inset quad immediately so all 4 corners are ready to drag!
            if self._chk_half.isChecked():
                self._detect_and_apply_half_split()
            else:
                self._canvas.set_crop_norm((0.04, 0.04, 0.96, 0.96))

    def _on_reset_geometry(self) -> None:
        self._transform = self._default_transform()
        self._sync_transform_widgets()
        self._btn_free_quad.setChecked(False)
        self._canvas.clear_all_crops()
        self._apply_transform_to_previews(reset_view=True)
        self._update_controls_state()

    def _on_pick_half_slot(self, idx: int) -> None:
        self._canvas.set_active_half(idx)
        self._btn_half_1.setChecked(idx == 0)
        self._btn_half_2.setChecked(idx == 1)
        # Ensure drawing mode is active so dragging on empty space immediately draws that box
        if not self._btn_crop.isChecked():
            self._btn_crop.setChecked(True)
        self._lbl_dust_info.setText(f"已选定图 {idx + 1}：可拖拽边角/移动位置，或在空白处重画区域")

    def _on_canvas_active_half_changed(self, idx: int) -> None:
        self._btn_half_1.setChecked(idx == 0)
        self._btn_half_2.setChecked(idx == 1)

    def _on_auto_crop_clicked(self) -> None:
        if self._rgb16 is None:
            return
        src_rgb = apply_geometry_transform(
            self._cleaned_rgb16 if self._cleaned_rgb16 is not None else self._rgb16,
            self._transform,
        )
        src_ir = apply_geometry_transform(self._ir16, self._transform) if self._ir16 is not None else None
        disp = self._clean_u8 if self._clean_u8 is not None else self._orig_u8
        res = detect_auto_crop(src_rgb, ir16=src_ir, film_mode=self._film_mode, display_rgb8=disp)

        if self._chk_half.isChecked():
            outer = res.crop_norm if res.found_border else None
            split = detect_half_frame_split(src_rgb, crop_norm=outer)
            self._canvas.set_half_frame_mode(True, box1=split.box1, box2=split.box2)
            self._btn_crop.setChecked(True)
            pct = int(round(split.split_pos * 100))
            self._lbl_dust_info.setText(f"半格自动框选完成（分割位 {pct}%，图 1 / 图 2 均可独立拖拽或重画）")
        else:
            if not res.found_border:
                self._canvas.set_crop_norm(None)
                self._lbl_dust_info.setText("未检测到明显白边或黑边，已保持全幅")
            else:
                self._canvas.set_crop_norm(res.crop_norm)
                self._btn_crop.setChecked(True)
                parts = []
                if res.trimmed_white_or_black:
                    parts.append("白边/黑边")
                elif res.used_ir:
                    parts.append("红外片框")
                else:
                    parts.append("片框")
                if res.trimmed_rebate:
                    parts.append("片边")
                self._lbl_dust_info.setText(f"自动裁切完成（{'+'.join(parts)}，可拖拽移动或微调边角）")
        self._update_controls_state()

    def _on_half_frame_toggled(self, checked: bool) -> None:
        if checked:
            self._btn_crop.setChecked(True)
            if self._rgb16 is not None:
                self._detect_and_apply_half_split()
            else:
                self._canvas.set_half_frame_mode(True)
        else:
            self._canvas.set_half_frame_mode(False)
        self._update_controls_state()

    def _detect_and_apply_half_split(self) -> None:
        if self._rgb16 is None:
            self._canvas.set_half_frame_mode(self._chk_half.isChecked())
            return
        src_rgb = apply_geometry_transform(
            self._cleaned_rgb16 if self._cleaned_rgb16 is not None else self._rgb16,
            self._transform,
        )
        src_ir = apply_geometry_transform(self._ir16, self._transform) if self._ir16 is not None else None
        disp = self._clean_u8 if self._clean_u8 is not None else self._orig_u8
        ac = detect_auto_crop(src_rgb, ir16=src_ir, film_mode=self._film_mode, display_rgb8=disp)
        split = detect_half_frame_split(src_rgb, crop_norm=ac.crop_norm if ac.found_border else None)
        self._canvas.set_half_frame_mode(True, box1=split.box1, box2=split.box2)
        pct = int(round(split.split_pos * 100))
        note = (
            f"半格已自动框选图 1 / 图 2（片缝 {pct}%，可拖拽边角或点选重画）"
            if split.detected
            else "半格已按中线分为图 1 / 图 2（可自由拖拽边角或重画区域）"
        )
        self._lbl_dust_info.setText(note)

    def _on_jpg_toggled(self, checked: bool) -> None:
        self._jpg_q_box.setVisible(checked)

    def _on_jpg_quality_changed(self, val: int) -> None:
        self._lbl_jpg_q.setText(f"{val}%")

    def _on_crop_changed(self, crop: tuple[float, float, float, float] | None) -> None:
        self._btn_clear_crop.setVisible(crop is not None)
        if crop is None:
            self._lbl_crop_info.setText("全幅")
            self._lbl_hist_scope.setText("全幅")
        else:
            w_pct = int(round((crop[2] - crop[0]) * 100))
            h_pct = int(round((crop[3] - crop[1]) * 100))
            self._lbl_crop_info.setText(f"裁切 {w_pct}% × {h_pct}%")
            self._lbl_hist_scope.setText("裁切区")
        self._update_histogram()

    # ---- Right-panel Color Grading, Histogram & Film-Base Handlers ----

    def _update_film_base_card(self) -> None:
        rgb = self._grade.film_base_rgb
        locked = self._grade.film_base_locked and rgb is not None
        if rgb is None:
            self._base_swatch.setStyleSheet(
                "background-color: #14171D; border: 1px dashed #3A4256; border-radius: 6px;"
            )
            self._lbl_base_state.setText("自动片基")
            self._lbl_base_rgb.setText("未取样")
        else:
            # Render linear transmittance swatch cleanly in sRGB so orange mask looks realistic
            disp = np.clip(np.power(np.asarray(rgb, dtype=np.float32), 1.0 / 2.2) * 255.0, 0, 255).astype(int)
            border = "#E59A3D" if locked else "#475269"
            self._base_swatch.setStyleSheet(
                f"background-color: rgb({disp[0]}, {disp[1]}, {disp[2]}); "
                f"border: 1.5px solid {border}; border-radius: 6px;"
            )
            self._lbl_base_state.setText("已锁定片基" if locked else "已取样 (未锁定)")
            self._lbl_base_rgb.setText(
                f"R {rgb[0] * 100:.0f} · G {rgb[1] * 100:.0f} · B {rgb[2] * 100:.0f}"
            )
        self._chk_lock_base.blockSignals(True)
        self._chk_lock_base.setChecked(locked)
        self._chk_lock_base.blockSignals(False)

    def _sync_grade_widgets(self) -> None:
        self._slider_ev.blockSignals(True)
        self._slider_hi.blockSignals(True)
        self._slider_sh.blockSignals(True)
        self._slider_temp.blockSignals(True)
        self._slider_tint.blockSignals(True)
        self._slider_bp.blockSignals(True)
        self._slider_wp.blockSignals(True)

        ev_centi = int(round(self._grade.exposure_ev * 100.0))
        hi_int = int(round(self._grade.highlights))
        sh_int = int(round(self._grade.shadows))
        t_int = int(round(self._grade.wb_temp))
        g_int = int(round(self._grade.wb_tint))
        bp_mil = int(round(self._grade.black_point * 1000.0))
        wp_mil = int(round(self._grade.white_point * 1000.0))

        self._slider_ev.setValue(ev_centi)
        self._slider_hi.setValue(hi_int)
        self._slider_sh.setValue(sh_int)
        self._slider_temp.setValue(t_int)
        self._slider_tint.setValue(g_int)
        self._slider_bp.setValue(bp_mil)
        self._slider_wp.setValue(wp_mil)

        ev_val = ev_centi / 100.0
        self._lbl_ev_val.setText(f"{ev_val:+.2f} EV" if abs(ev_val) >= 0.005 else "0.00 EV")
        self._lbl_hi_val.setText(f"{hi_int:+d}" if hi_int != 0 else "0")
        self._lbl_sh_val.setText(f"{sh_int:+d}" if sh_int != 0 else "0")
        self._lbl_temp_val.setText(f"{t_int:+d}" if t_int != 0 else "0")
        self._lbl_tint_val.setText(f"{g_int:+d}" if g_int != 0 else "0")
        bp_pct = self._grade.black_point * 100.0
        self._lbl_bp_val.setText(f"{bp_pct:+.1f}%" if abs(bp_pct) >= 0.05 else "0.0%")
        self._lbl_wp_val.setText(f"{self._grade.white_point * 100.0:.1f}%")

        self._slider_ev.blockSignals(False)
        self._slider_hi.blockSignals(False)
        self._slider_sh.blockSignals(False)
        self._slider_temp.blockSignals(False)
        self._slider_tint.blockSignals(False)
        self._slider_bp.blockSignals(False)
        self._slider_wp.blockSignals(False)
        self._histogram.set_levels(self._grade.black_point, self._grade.white_point)
        self._update_film_base_card()

    def _toggle_pick_mode(self, kind: str, checked: bool) -> None:
        if checked:
            self._canvas.set_pick_mode(kind)
        elif self._canvas.pick_mode() == kind:
            self._canvas.set_pick_mode(None)

    def _on_pick_mode_changed(self, mode: str | None) -> None:
        mapping = {
            "wb": self._btn_pick_wb,
            "black": self._btn_pick_black,
            "white": self._btn_pick_white,
            "base": self._btn_pick_base,
        }
        for key, btn in mapping.items():
            btn.blockSignals(True)
            btn.setChecked(mode == key)
            btn.blockSignals(False)

    def _on_tone_slider_changed(self) -> None:
        ev = self._slider_ev.value() / 100.0
        hi = float(self._slider_hi.value())
        sh = float(self._slider_sh.value())
        self._lbl_ev_val.setText(f"{ev:+.2f} EV" if abs(ev) >= 0.005 else "0.00 EV")
        self._lbl_hi_val.setText(f"{int(hi):+d}" if hi != 0 else "0")
        self._lbl_sh_val.setText(f"{int(sh):+d}" if sh != 0 else "0")
        self._grade = replace(self._grade, exposure_ev=ev, highlights=hi, shadows=sh)
        self._schedule_interactive_grade()
        self._update_controls_state()

    def _on_reset_tone(self) -> None:
        self._grade = replace(self._grade, exposure_ev=0.0, highlights=0.0, shadows=0.0)
        self._sync_grade_widgets()
        self._schedule_interactive_grade(immediate=True)
        self._update_controls_state()

    def _on_wb_slider_changed(self) -> None:
        t = float(self._slider_temp.value())
        g = float(self._slider_tint.value())
        self._lbl_temp_val.setText(f"{int(t):+d}" if t != 0 else "0")
        self._lbl_tint_val.setText(f"{int(g):+d}" if g != 0 else "0")
        self._grade = replace(self._grade, wb_temp=t, wb_tint=g)
        self._schedule_interactive_grade()
        self._update_controls_state()

    def _on_levels_slider_changed(self) -> None:
        bp = self._slider_bp.value() / 1000.0
        wp = self._slider_wp.value() / 1000.0
        if wp < bp + 0.10:
            wp = min(1.0, bp + 0.10)
            self._slider_wp.blockSignals(True)
            self._slider_wp.setValue(int(round(wp * 1000.0)))
            self._slider_wp.blockSignals(False)
        bp_pct = bp * 100.0
        self._lbl_bp_val.setText(f"{bp_pct:+.1f}%" if abs(bp_pct) >= 0.05 else "0.0%")
        self._lbl_wp_val.setText(f"{wp * 100.0:.1f}%")
        self._grade = replace(self._grade, black_point=bp, white_point=wp)
        self._histogram.set_levels(bp, wp)
        self._schedule_interactive_grade()
        self._update_controls_state()

    def _on_histogram_levels_changed(self, bp: float, wp: float) -> None:
        self._grade = replace(self._grade, black_point=bp, white_point=wp)
        self._slider_bp.blockSignals(True)
        self._slider_wp.blockSignals(True)
        self._slider_bp.setValue(int(round(bp * 1000.0)))
        self._slider_wp.setValue(int(round(wp * 1000.0)))
        self._slider_bp.blockSignals(False)
        self._slider_wp.blockSignals(False)
        bp_pct = bp * 100.0
        self._lbl_bp_val.setText(f"{bp_pct:+.1f}%" if abs(bp_pct) >= 0.05 else "0.0%")
        self._lbl_wp_val.setText(f"{wp * 100.0:.1f}%")
        self._schedule_interactive_grade()
        self._update_controls_state()

    def _on_grade_drag_finished(self) -> None:
        if self._grade_drag_timer.isActive():
            self._grade_drag_timer.stop()
            self._render_interactive_grade()
        self._grade_commit_timer.start(120)

    def _on_reset_wb(self) -> None:
        self._grade = replace(self._grade, wb_temp=0.0, wb_tint=0.0)
        self._sync_grade_widgets()
        self._schedule_interactive_grade(immediate=True)
        self._update_controls_state()

    def _on_reset_levels(self) -> None:
        self._grade = replace(self._grade, black_point=0.0, white_point=1.0)
        self._sync_grade_widgets()
        self._schedule_interactive_grade(immediate=True)
        self._update_controls_state()

    def _active_roi_rects(self) -> list[tuple[float, float, float, float]] | None:
        if self._chk_half.isChecked():
            q1, q2 = self._canvas.half_quads()
            rects = [quad_bounding_rect(q) for q in (q1, q2) if q is not None]
            if rects:
                return rects
        c = self._canvas.crop_norm()
        return [c] if c is not None else None

    def _on_auto_levels_clicked(self) -> None:
        base_lin = self._active_base_linear()
        if base_lin is None:
            return
        lin_t = apply_geometry_transform(base_lin, self._transform)
        bp, wp = suggest_auto_levels(lin_t, self._grade, crop_rects=self._active_roi_rects())
        self._grade = replace(self._grade, black_point=bp, white_point=wp)
        self._sync_grade_widgets()
        self._reapply_grade(reset_view=False)
        self._update_controls_state()
        self._lbl_dust_info.setText(f"自动黑白场：黑点 {bp * 100:.1f}% · 白点 {wp * 100:.1f}%")

    def _on_lock_base_toggled(self, checked: bool) -> None:
        if self._grade.film_base_rgb is None:
            self._chk_lock_base.blockSignals(True)
            self._chk_lock_base.setChecked(False)
            self._chk_lock_base.blockSignals(False)
            return
        self._grade = replace(self._grade, film_base_locked=checked)
        self._update_film_base_card()
        self._rebuild_previews(reset_view=False)
        self._update_controls_state()

    def _on_clear_film_base(self) -> None:
        self._grade = replace(self._grade, film_base_rgb=None, film_base_locked=False)
        self._update_film_base_card()
        self._rebuild_previews(reset_view=False)
        self._update_controls_state()
        self._lbl_dust_info.setText("已清除锁定片基，恢复自动估计")

    def _on_detect_leader_clicked(self) -> None:
        if self._rgb16 is None:
            return
        mode = self._film_mode if self._film_mode in ("color_neg", "bw_neg") else "color_neg"
        res = detect_film_leader_base(self._rgb16, ir16=self._ir16, film_mode=mode)
        if res.base_rgb is None:
            self._lbl_dust_info.setText(f"片基取样失败：{res.reason}")
            return
        self._grade = replace(self._grade, film_base_rgb=res.base_rgb, film_base_locked=True)
        self._update_film_base_card()
        self._rebuild_previews(reset_view=False)
        self._update_controls_state()
        r, g, b = res.base_rgb
        if res.is_leader:
            self._lbl_dust_info.setText(
                f"{res.reason} · 已锁定片基 R{r * 100:.0f} G{g * 100:.0f} B{b * 100:.0f}"
            )
        else:
            self._lbl_dust_info.setText(
                f"非整幅片头，已取样最亮片基 R{r * 100:.0f} G{g * 100:.0f} B{b * 100:.0f}（也可点「吸管」手动点选片边）"
            )

    def _try_auto_sample_film_leader(self) -> None:
        if (
            self._rgb16 is None
            or not self._chk_auto_leader.isChecked()
            or self._film_mode not in ("color_neg", "bw_neg")
        ):
            return
        res = detect_film_leader_base(self._rgb16, ir16=self._ir16, film_mode=self._film_mode)
        if res.is_leader and res.base_rgb is not None:
            self._grade = replace(self._grade, film_base_rgb=res.base_rgb, film_base_locked=True)
            self._update_film_base_card()
            self._rebuild_previews(reset_view=False)
            self._update_controls_state()
            r, g, b = res.base_rgb
            self._lbl_dust_info.setText(
                f"检测到片头：{res.reason}，已自动锁定片基色 (R{r * 100:.0f} G{g * 100:.0f} B{b * 100:.0f})"
            )

    def _active_base_linear(self) -> np.ndarray | None:
        if self._view_mode in ("cleaned", "split") and self._base_lin_clean is not None:
            return self._base_lin_clean
        return self._base_lin_orig

    def _on_canvas_point_picked(self, kind: str, nx: float, ny: float) -> None:
        if self._rgb16 is None:
            return
        if kind == "base":
            src16 = apply_geometry_transform(self._rgb16, self._transform)
            rgb = sample_film_base_at_point(src16, nx, ny, radius_px=6)
            self._grade = replace(self._grade, film_base_rgb=rgb, film_base_locked=True)
            self._update_film_base_card()
            self._rebuild_previews(reset_view=False)
            self._update_controls_state()
            self._lbl_dust_info.setText(
                f"已取样并锁定片基色：R{rgb[0] * 100:.0f} G{rgb[1] * 100:.0f} B{rgb[2] * 100:.0f}"
            )
            return

        base_lin = self._active_base_linear()
        if base_lin is None:
            return
        lin_t = apply_geometry_transform(base_lin, self._transform)
        h, w = lin_t.shape[:2]
        cx = max(0, min(w - 1, int(round(nx * (w - 1)))))
        cy = max(0, min(h - 1, int(round(ny * (h - 1)))))
        rad = 4
        patch = lin_t[max(0, cy - rad) : min(h, cy + rad + 1), max(0, cx - rad) : min(w, cx + rad + 1)]
        med_lin = np.median(patch.reshape(-1, 3), axis=0)

        if kind == "wb":
            t, g = wb_from_neutral_rgb(float(med_lin[0]), float(med_lin[1]), float(med_lin[2]))
            self._grade = replace(self._grade, wb_temp=round(t), wb_tint=round(g))
            self._sync_grade_widgets()
            self._reapply_grade(reset_view=False)
            self._update_controls_state()
            self._lbl_dust_info.setText(f"吸管白平衡：色温 {int(round(t)):+d} · 色调 {int(round(g)):+d}")
            return

        # Black / White point sampling in pre-levels sRGB space (with current WB & Tone applied)
        adj = np.clip(
            apply_linear_tone(med_lin.astype(np.float32)[None, None, :], self._grade)[0, 0],
            0.0,
            1.0,
        )
        srgb = np.where(adj <= 0.0031308, adj * 12.92, 1.055 * np.power(adj, 1.0 / 2.4) - 0.055)
        luma = float(0.2126 * srgb[0] + 0.7152 * srgb[1] + 0.0722 * srgb[2])

        if kind == "black":
            bp = max(0.0, min(0.45, min(self._grade.white_point - 0.10, round(luma, 3))))
            self._grade = replace(self._grade, black_point=bp)
            self._sync_grade_widgets()
            self._reapply_grade(reset_view=False)
            self._update_controls_state()
            self._lbl_dust_info.setText(f"吸管设黑点：{bp * 100:.1f}%")
        elif kind == "white":
            wp = max(0.55, max(self._grade.black_point + 0.10, min(1.0, round(luma, 3))))
            self._grade = replace(self._grade, white_point=wp)
            self._sync_grade_widgets()
            self._reapply_grade(reset_view=False)
            self._update_controls_state()
            self._lbl_dust_info.setText(f"吸管设白点：{wp * 100:.1f}%")

    def _on_zoom_changed(self, scale: float) -> None:
        self._btn_zoom_fit.setText(f"{int(round(scale * 100))}%")
        if self._fullres_dirty and self._proxy_lin_orig is not None:
            pw = self._proxy_transformed_width()
            if self._canvas.displayed_width() > pw * 0.85:
                self._grade_commit_timer.start(80)

    def _on_pick_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择输出目录", str(self._export_dir))
        if chosen:
            self._export_dir = Path(chosen)
            self._lbl_dir.setText(str(self._export_dir))
            self._lbl_dir.setToolTip(str(self._export_dir))

    def _on_open_dir(self) -> None:
        self._export_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(self._export_dir))

    def _on_open_file(self) -> None:
        start_dir = str(self._export_dir if self._export_dir.exists() else DEFAULT_BROWSE_DIR)
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "打开扫描图像",
            start_dir,
            "扫描图像 (*.tif *.tiff *.dng);;所有文件 (*.*)",
        )
        if path_str:
            self.load_file(Path(path_str))

    def load_file(self, path: Path) -> None:
        try:
            rgb, ir, dpi = load_offline_scan(path)
        except Exception as exc:  # noqa: BLE001
            self._on_error(f"打开文件失败：{exc}")
            return

        self._rgb16 = rgb
        self._ir16 = ir
        self._cleaned_rgb16 = None
        self._dust_result = None
        self._image_dpi = dpi
        self._is_prescan_image = False
        self._is_offline_image = True
        self._canvas_is_full_ta = False
        self._on_reset_geometry()
        self._stage_stack.setCurrentWidget(self._canvas)

        if ir is not None and self._chk_ir.isChecked():
            self._prefer_cleaned_on_next_dust = True
            self._view_mode = "original"
            self._view_buttons["original"].setChecked(True)
            self._rebuild_previews(reset_view=True)
            self._recompute_ir_dust()
        else:
            self._prefer_cleaned_on_next_dust = False
            self._view_mode = "original"
            self._view_buttons["original"].setChecked(True)
            self._rebuild_previews(reset_view=True)
        self._update_status_labels()
        self._update_controls_state()
        self._try_auto_sample_film_leader()
        if self._chk_half.isChecked():
            self._detect_and_apply_half_split()

    def _start_scan(self, *, is_prescan: bool) -> None:
        if self._busy or self._active_device is None:
            return
        self._busy = True
        self._btn_cancel.setEnabled(True)
        self._btn_cancel.setText("取消扫描")
        self._progress.setValue(0)
        self._lbl_pct.setText("0%")
        self._update_controls_state()

        dpi = min(self._active_device.resolutions_dpi) if is_prescan else self._selected_dpi()
        scan_area = None
        scan_single_quad: Quad | None = None
        scan_half_quads: tuple[Quad | None, Quad | None] = (None, None)
        if is_prescan:
            scan_transform = GeometryTransform()
        elif self._rgb16 is None or self._is_offline_image or not self._canvas_is_full_ta:
            scan_transform = GeometryTransform(flip_h=self._auto_mirror_h)
        else:
            scan_transform = self._transform
            c_rect = self._canvas.crop_norm()
            q_single = self._canvas.single_quad()
            q_half = self._canvas.half_quads()
            if abs(scan_transform.angle_deg) >= 0.01:
                # Keep full TA window when fine straighten angle is active so rotation pivot stays exact
                scan_area = None
                if self._chk_half.isChecked():
                    scan_half_quads = q_half
                else:
                    scan_single_quad = q_single
            elif c_rect is not None:
                scan_area = untransform_norm_rect(c_rect, self._transform)
                if self._chk_half.isChecked():
                    scan_half_quads = (
                        remap_quad_to_rect(q_half[0], c_rect),
                        remap_quad_to_rect(q_half[1], c_rect),
                    )
                elif q_single is not None:
                    rel_sq = remap_quad_to_rect(q_single, c_rect)
                    scan_single_quad = None if is_full_frame_quad(rel_sq) else rel_sq
        job = ScanJob(
            device_id=self._active_device.device_id,
            dpi=dpi,
            is_prescan=is_prescan,
            area=scan_area,
            infrared=False if is_prescan else self._chk_ir.isChecked(),
            multi_exposure=False if is_prescan else self._chk_me.isChecked(),
            auto_exposure=False if is_prescan else self._chk_ae.isChecked(),
            ir_strength=self._slider_ir.value() / 100.0,
            ir_force=False,
            film_mode=self._film_mode,
            icc_profile=self._active_profile if self._film_mode == "positive" else None,
            transform=scan_transform,
            half_frame=False if is_prescan else self._chk_half.isChecked(),
            auto_export=self._chk_autosave.isChecked(),
            export_dir=self._export_dir,
            save_dng=self._btn_fmt_dng.isChecked(),
            save_tiff=self._btn_fmt_tiff.isChecked(),
            save_hdri=self._btn_fmt_hdri.isChecked(),
            save_png=self._btn_fmt_png.isChecked(),
            save_jpg=self._btn_fmt_jpg.isChecked(),
            jpg_quality=self._slider_jpg_q.value(),
            grade=self._grade,
            single_quad=scan_single_quad,
            half_quads=scan_half_quads,
        )
        self._sig_run_scan.emit(job)

    def _on_prescan_clicked(self) -> None:
        self._start_scan(is_prescan=True)

    def _on_scan_clicked(self) -> None:
        self._start_scan(is_prescan=False)

    def _on_cancel_clicked(self) -> None:
        self._worker.request_cancel()
        self._btn_cancel.setEnabled(False)
        self._btn_cancel.setText("正在安全停止并回位…")
        self._lbl_stage.setText("正在安全停止并回位…")

    def _on_park_clicked(self) -> None:
        if self._busy or self._active_device is None:
            return
        self._sig_park.emit(self._active_device.device_id)

    def _on_clear_calib_clicked(self) -> None:
        reply = QMessageBox.question(
            self,
            "重置校准缓存",
            "清除缓存后，下次扫描该分辨率将重新执行暗场与白场校准（约耗时 1–2 分钟）。确定清除吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._sig_clear_calib.emit()

    def _recompute_ir_dust(self) -> None:
        if self._rgb16 is None or self._ir16 is None or self._busy:
            return
        strength = self._slider_ir.value() / 100.0
        self._sig_run_ir_dust.emit(self._rgb16, self._ir16, strength, self._image_dpi, False)

    def _on_export_now(self) -> None:
        if self._rgb16 is None or self._busy:
            return
        if not (
            self._btn_fmt_dng.isChecked()
            or self._btn_fmt_tiff.isChecked()
            or self._btn_fmt_hdri.isChecked()
            or self._btn_fmt_png.isChecked()
            or self._btn_fmt_jpg.isChecked()
        ):
            self._on_error("请至少选择一种输出格式")
            return
        job = ExportJob(
            rgb16=self._rgb16,
            ir16=self._ir16,
            cleaned_rgb16=self._cleaned_rgb16,
            dpi=self._image_dpi,
            model_name=self._image_model,
            film_mode=self._film_mode,
            icc_profile=self._active_profile if self._film_mode == "positive" else None,
            export_dir=self._export_dir,
            save_dng=self._btn_fmt_dng.isChecked(),
            save_tiff=self._btn_fmt_tiff.isChecked(),
            save_hdri=self._btn_fmt_hdri.isChecked(),
            save_png=self._btn_fmt_png.isChecked(),
            save_jpg=self._btn_fmt_jpg.isChecked(),
            jpg_quality=self._slider_jpg_q.value(),
            use_cleaned=self._chk_ir.isChecked() and self._cleaned_rgb16 is not None,
            transform=self._transform,
            single_quad=self._canvas.single_quad(),
            half_frame=self._chk_half.isChecked(),
            half_quads=self._canvas.half_quads(),
            grade=self._grade,
        )
        self._sig_run_export.emit(job)

    def _on_stage_changed(self, text: str) -> None:
        self._lbl_stage.setText(text)

    def _on_progress_changed(self, pct: int) -> None:
        self._progress.setValue(pct)
        self._lbl_pct.setText(f"{pct}%")

    def _on_scan_finished(self, payload: ScanPayload) -> None:
        self._busy = False
        self._rgb16 = payload.rgb16
        self._ir16 = payload.ir16
        self._cleaned_rgb16 = payload.cleaned_rgb16
        self._dust_result = payload.dust_result
        self._image_dpi = payload.dpi
        self._image_model = payload.model_name
        self._is_prescan_image = payload.is_prescan
        self._is_offline_image = False
        self._canvas_is_full_ta = payload.is_prescan or not payload.was_cropped_area
        self._stage_stack.setCurrentWidget(self._canvas)

        if payload.is_prescan:
            self._on_reset_geometry()
            self._btn_crop.setChecked(True)
            self._view_mode = "original"
            self._view_buttons["original"].setChecked(True)
        else:
            if payload.applied_transform is not None:
                self._transform = payload.applied_transform
                self._sync_transform_widgets()
            self._canvas.clear_all_crops()
            self._btn_crop.setChecked(False)
            has_applied_half = (
                payload.applied_half_quads[0] is not None or payload.applied_half_quads[1] is not None
            )
            if has_applied_half:
                self._canvas.set_half_frame_mode(
                    True,
                    box1=payload.applied_half_quads[0],
                    box2=payload.applied_half_quads[1],
                )
            elif payload.half_split is not None:
                self._canvas.set_half_frame_mode(
                    True,
                    box1=payload.half_split.box1,
                    box2=payload.half_split.box2,
                )
            else:
                self._canvas.set_half_frame_mode(self._chk_half.isChecked())
                if not self._chk_half.isChecked() and payload.applied_single_quad is not None:
                    self._canvas.set_single_quad(payload.applied_single_quad)
            if payload.cleaned_rgb16 is not None:
                self._view_mode = "cleaned"
                self._view_buttons["cleaned"].setChecked(True)
            else:
                self._view_mode = "original"
                self._view_buttons["original"].setChecked(True)

        self._rebuild_previews(reset_view=True)
        self._update_status_labels()
        self._update_controls_state()
        self._try_auto_sample_film_leader()
        has_half_boxes = (
            payload.half_split is not None
            or payload.applied_half_quads[0] is not None
            or payload.applied_half_quads[1] is not None
        )
        if self._chk_half.isChecked() and not has_half_boxes:
            self._detect_and_apply_half_split()

        if payload.exported_paths:
            names = "、".join(p.name for p in payload.exported_paths)
            self._lbl_img_info.setText(f"{self._lbl_img_info.text()}  ·  已保存 {names}")

    def _on_dust_finished(self, res: IrDustResult) -> None:
        self._dust_result = res
        self._cleaned_rgb16 = res.cleaned_rgb
        if self._prefer_cleaned_on_next_dust:
            self._prefer_cleaned_on_next_dust = False
            self._view_mode = "cleaned"
            self._view_buttons["cleaned"].setChecked(True)
        self._rebuild_previews(reset_view=False)
        self._update_status_labels()
        self._update_controls_state()

    def _on_export_finished(self, paths: tuple[Path, ...]) -> None:
        if paths:
            names = "、".join(p.name for p in paths)
            self._lbl_dust_info.setText(f"已导出：{names}")

    def _on_notice(self, msg: str) -> None:
        self._lbl_dust_info.setText(msg)

    def _on_cancelled(self) -> None:
        self._busy = False
        self._btn_cancel.setEnabled(True)
        self._btn_cancel.setText("取消扫描")
        self._update_controls_state()
        self._lbl_dust_info.setText("扫描已安全停止并回位")

    def _on_error(self, msg: str) -> None:
        self._busy = False
        self._btn_cancel.setEnabled(True)
        self._btn_cancel.setText("取消扫描")
        self._update_controls_state()
        QMessageBox.warning(self, "提示", msg)

    def _rebuild_previews(self, *, reset_view: bool) -> None:
        self._grade_drag_timer.stop()
        self._grade_commit_timer.stop()
        self._fullres_dirty = False
        self._proxy_toned_key = None
        self._proxy_toned_orig_u16 = None
        self._proxy_toned_clean_u16 = None
        self._proxy_hist_u8 = None
        if self._rgb16 is None:
            self._base_lin_orig = None
            self._base_lin_clean = None
            self._proxy_lin_orig = None
            self._proxy_lin_clean = None
            self._proxy_mask_raw = None
            self._histogram.set_image(None)
            return
        active_icc = self._active_profile if self._film_mode == "positive" else None
        fb_rgb = self._grade.film_base_rgb
        fb_locked = self._grade.film_base_locked
        self._base_lin_orig = compute_base_linear_positive(
            self._rgb16,
            self._film_mode,
            auto_levels=True,
            icc_profile=active_icc,
            film_base_rgb=fb_rgb,
            film_base_locked=fb_locked,
        )
        if self._cleaned_rgb16 is not None:
            self._base_lin_clean = compute_base_linear_positive(
                self._cleaned_rgb16,
                self._film_mode,
                auto_levels=True,
                icc_profile=active_icc,
                film_base_rgb=fb_rgb,
                film_base_locked=fb_locked,
            )
        else:
            self._base_lin_clean = None
        if self._ir16 is not None:
            self._base_ir_u8 = render_ir_preview(self._ir16)
        else:
            self._base_ir_u8 = None
        self._build_proxy_buffers()
        self._reapply_grade(reset_view=reset_view)

    def _build_proxy_buffers(self) -> None:
        """Precompute <= 1280px float32 proxies for 60fps interactive grading."""
        if self._base_lin_orig is None:
            self._proxy_lin_orig = None
            self._proxy_lin_clean = None
            self._proxy_mask_raw = None
            return
        h, w = self._base_lin_orig.shape[:2]
        max_side = 1024
        if max(h, w) > max_side:
            scale = max_side / float(max(h, w))
            pw = max(32, int(round(w * scale)))
            ph = max(32, int(round(h * scale)))
            self._proxy_lin_orig = cv2.resize(self._base_lin_orig, (pw, ph), interpolation=cv2.INTER_AREA)
            self._proxy_lin_clean = (
                cv2.resize(self._base_lin_clean, (pw, ph), interpolation=cv2.INTER_AREA)
                if self._base_lin_clean is not None
                else None
            )
            self._proxy_mask_raw = (
                cv2.resize(self._dust_result.mask, (pw, ph), interpolation=cv2.INTER_NEAREST)
                if self._dust_result is not None
                else None
            )
        else:
            self._proxy_lin_orig = self._base_lin_orig
            self._proxy_lin_clean = self._base_lin_clean
            self._proxy_mask_raw = self._dust_result.mask if self._dust_result is not None else None
        self._proxy_toned_key = None
        self._proxy_toned_orig_u16 = None
        self._proxy_toned_clean_u16 = None
        self._proxy_hist_u8 = None

    def _full_transformed_size(self) -> tuple[int, int] | None:
        if self._base_lin_orig is None:
            return None
        h, w = self._base_lin_orig.shape[:2]
        if (self._transform.rot90_steps % 2) != 0:
            return (h, w)
        return (w, h)

    def _proxy_transformed_width(self) -> int:
        if self._proxy_lin_orig is None:
            return 0
        h, w = self._proxy_lin_orig.shape[:2]
        return h if (self._transform.rot90_steps % 2) != 0 else w

    def _schedule_interactive_grade(self, *, immediate: bool = False) -> None:
        if self._base_lin_orig is None:
            return
        self._fullres_dirty = True
        if immediate:
            self._grade_drag_timer.stop()
            self._render_interactive_grade()
        elif not self._grade_drag_timer.isActive():
            self._grade_drag_timer.start()
        self._grade_commit_timer.start(220)

    def _proxy_grade_u8(self, which: Literal["orig", "clean"]) -> np.ndarray | None:
        src = self._proxy_lin_clean if which == "clean" else self._proxy_lin_orig
        if src is None:
            return None
        tone_key = (
            round(self._grade.wb_temp, 3),
            round(self._grade.wb_tint, 3),
            round(self._grade.exposure_ev, 4),
            round(self._grade.highlights, 3),
            round(self._grade.shadows, 3),
        )
        if tone_key != self._proxy_toned_key:
            self._proxy_toned_key = tone_key
            self._proxy_toned_orig_u16 = None
            self._proxy_toned_clean_u16 = None

        if which == "clean":
            if self._proxy_toned_clean_u16 is None:
                self._proxy_toned_clean_u16 = linear_to_u16_index(apply_linear_tone(src, self._grade))
            toned_u16 = self._proxy_toned_clean_u16
        else:
            if self._proxy_toned_orig_u16 is None:
                self._proxy_toned_orig_u16 = linear_to_u16_index(apply_linear_tone(src, self._grade))
            toned_u16 = self._proxy_toned_orig_u16

        u8 = apply_levels_to_linear_u16(toned_u16, self._grade.black_point, self._grade.white_point)
        return apply_geometry_transform(u8, self._transform)

    def _render_interactive_grade(self, *, reset_view: bool = False) -> None:
        """Render active view(s) from the <= 1280px proxy for silky 60fps dragging."""
        if self._proxy_lin_orig is None:
            return
        logical = self._full_transformed_size()
        hist_target: np.ndarray | None = None

        if self._view_mode == "cleaned" and self._proxy_lin_clean is not None:
            clean_p = self._proxy_grade_u8("clean")
            self._canvas.set_images(clean_p, reset_view=reset_view, logical_size=logical)
            hist_target = clean_p
        elif self._view_mode == "split" and self._proxy_lin_clean is not None:
            orig_p = self._proxy_grade_u8("orig")
            clean_p = self._proxy_grade_u8("clean")
            self._canvas.set_images(orig_p, compare_rgb8=clean_p, split_mode=True, reset_view=reset_view, logical_size=logical)
            hist_target = clean_p
        elif self._view_mode == "mask" and self._proxy_mask_raw is not None:
            orig_raw = self._proxy_grade_u8("orig")
            if orig_raw is not None:
                # Apply mask in untransformed coords then transform to match full-res mask view
                tone_u16 = self._proxy_toned_orig_u16
                assert tone_u16 is not None
                base_u8 = apply_levels_to_linear_u16(tone_u16, self._grade.black_point, self._grade.white_point)
                mask_p = apply_geometry_transform(render_mask_overlay(base_u8, self._proxy_mask_raw), self._transform)
                self._canvas.set_images(mask_p, reset_view=reset_view, logical_size=logical)
                hist_target = orig_raw
        elif self._view_mode == "ir" and self._ir_u8 is not None:
            self._canvas.set_images(self._ir_u8, reset_view=reset_view, logical_size=logical)
            hist_target = self._ir_u8
        else:
            orig_p = self._proxy_grade_u8("orig")
            self._canvas.set_images(orig_p, reset_view=reset_view, logical_size=logical)
            hist_target = orig_p

        self._proxy_hist_u8 = hist_target
        if hist_target is not None:
            self._histogram.set_image(hist_target, crop_rects=self._active_roi_rects())

    def _commit_fullres_if_needed(self) -> None:
        """Upgrade canvas to full-res after drag idle only when zoomed past proxy resolution."""
        if not self._fullres_dirty or self._base_lin_orig is None:
            return
        if self._proxy_lin_orig is self._base_lin_orig:
            # Image is already <= 1280px (e.g. prescan): keep full-res buffers synced cheaply
            self._reapply_grade(reset_view=False)
            return
        pw = self._proxy_transformed_width()
        if self._canvas.displayed_width() <= pw * 0.85:
            # Fitted / zoomed-out view already has >1x proxy oversampling; skip full-res stall
            return
        self._reapply_grade(reset_view=False)

    def _reapply_grade(self, *, reset_view: bool) -> None:
        self._grade_drag_timer.stop()
        self._grade_commit_timer.stop()
        self._fullres_dirty = False
        self._proxy_hist_u8 = None
        if self._base_lin_orig is None:
            return
        self._base_orig_u8 = apply_color_grade_to_linear(self._base_lin_orig, self._grade)
        if self._base_lin_clean is not None:
            self._base_clean_u8 = apply_color_grade_to_linear(self._base_lin_clean, self._grade)
        else:
            self._base_clean_u8 = None
        if self._dust_result is not None and self._base_orig_u8 is not None:
            self._base_mask_u8 = render_mask_overlay(self._base_orig_u8, self._dust_result.mask)
        else:
            self._base_mask_u8 = None
        self._apply_transform_to_previews(reset_view=reset_view)

    def _apply_transform_to_previews(self, *, reset_view: bool) -> None:
        if self._base_orig_u8 is None:
            return
        if self._fullres_dirty and self._proxy_lin_orig is not None:
            # Keep transforms silky even if user rotates/flips while proxy-graded
            self._ir_u8 = apply_geometry_transform(self._base_ir_u8, self._transform) if self._base_ir_u8 is not None else None
            self._render_interactive_grade(reset_view=reset_view)
            self._grade_commit_timer.start(220)
            return
        xf = self._transform
        self._orig_u8 = apply_geometry_transform(self._base_orig_u8, xf)
        self._clean_u8 = apply_geometry_transform(self._base_clean_u8, xf) if self._base_clean_u8 is not None else None
        self._mask_u8 = apply_geometry_transform(self._base_mask_u8, xf) if self._base_mask_u8 is not None else None
        self._ir_u8 = apply_geometry_transform(self._base_ir_u8, xf) if self._base_ir_u8 is not None else None
        self._apply_canvas_view(reset_view=reset_view)

    def _apply_canvas_view(self, *, reset_view: bool) -> None:
        if self._orig_u8 is None:
            self._histogram.set_image(None)
            return
        if self._view_mode == "cleaned" and self._clean_u8 is not None:
            self._canvas.set_images(self._clean_u8, reset_view=reset_view)
        elif self._view_mode == "split" and self._clean_u8 is not None:
            self._canvas.set_images(self._orig_u8, compare_rgb8=self._clean_u8, split_mode=True, reset_view=reset_view)
        elif self._view_mode == "mask" and self._mask_u8 is not None:
            self._canvas.set_images(self._mask_u8, reset_view=reset_view)
        elif self._view_mode == "ir" and self._ir_u8 is not None:
            self._canvas.set_images(self._ir_u8, reset_view=reset_view)
        else:
            self._canvas.set_images(self._orig_u8, reset_view=reset_view)
        self._update_histogram()

    def _update_histogram(self) -> None:
        if self._orig_u8 is None:
            self._histogram.set_image(None)
            return
        if self._fullres_dirty and self._proxy_hist_u8 is not None:
            self._histogram.set_image(self._proxy_hist_u8, crop_rects=self._active_roi_rects())
            return
        if self._view_mode in ("cleaned", "split") and self._clean_u8 is not None:
            target = self._clean_u8
        elif self._view_mode == "ir" and self._ir_u8 is not None:
            target = self._ir_u8
        else:
            target = self._orig_u8
        self._histogram.set_image(target, crop_rects=self._active_roi_rects())

    def _update_status_labels(self) -> None:
        if self._rgb16 is None:
            self._lbl_img_info.setText("未加载图像")
            self._lbl_dust_info.setText("")
            return
        h, w = self._rgb16.shape[:2]
        tag = "预扫" if self._is_prescan_image else "16-bit 线性"
        self._lbl_img_info.setText(f"{w} × {h} px · {self._image_dpi} dpi · {tag}")

        res = self._dust_result
        if res is None:
            self._lbl_dust_info.setText("含红外通道" if self._ir16 is not None else "")
        elif res.skipped_silver_film:
            self._lbl_dust_info.setText("检测到银盐黑白片，已自动跳过 IR 除尘以保护画面")
        elif res.excessive_coverage:
            self._lbl_dust_info.setText(f"IR 异常面积 ({res.coverage * 100:.1f}%)，已跳过修复")
        else:
            self._lbl_dust_info.setText(
                f"IR 除尘：修复 {res.component_count} 处 · {res.coverage * 100:.2f}% · {res.elapsed_s:.2f}s"
            )

    def closeEvent(self, event) -> None:  # noqa: N802
        self._worker.request_cancel()
        self._thread.quit()
        self._thread.wait(5000)
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    app = QApplication(argv if argv is not None else [])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    font = QFont("Microsoft YaHei UI", 10)
    app.setFont(font)

    initial = None
    if argv and len(argv) > 1:
        cand = Path(argv[1])
        if cand.exists():
            initial = cand

    win = FS7200StudioWindow(initial_file=initial)
    win.show()
    return app.exec()
