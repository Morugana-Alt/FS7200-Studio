# SPDX-License-Identifier: GPL-3.0-or-later
"""Darkroom IT8.7/1-1993 (ISO 12641-1) calibration wizard dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, QThread, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from studio.canvas import rgb8_to_qpixmap
from studio.film_preview import render_film_preview
from studio.it8_calib import (
    It8CalibrationResult,
    argyll_available,
    calibrate_it8_target,
    parse_it8_reference,
)
from studio.paths import DEFAULT_BROWSE_DIR
from studio.worker import load_offline_scan

_CORNER_LABELS = ("1 左上", "2 右上", "3 右下", "4 左下")


class _It8CalibThread(QThread):
    finished_ok = pyqtSignal(object)  # It8CalibrationResult
    failed = pyqtSignal(str)

    def __init__(
        self,
        rgb16: np.ndarray,
        ref_path: Path,
        profile_name: str,
        profile_type: Literal["clut", "shaper_matrix"],
        fiducials: tuple[tuple[float, float], ...] | None,
    ) -> None:
        super().__init__()
        self._rgb16 = rgb16
        self._ref_path = ref_path
        self._profile_name = profile_name
        self._profile_type = profile_type
        self._fiducials = fiducials

    def run(self) -> None:
        try:
            res = calibrate_it8_target(
                self._rgb16,
                self._ref_path,
                profile_name=self._profile_name,
                quality="high",
                profile_type=self._profile_type,
                fiducials=self._fiducials,
            )
            self.finished_ok.emit(res)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


class _It8Canvas(QWidget):
    """Interactive preview canvas supporting 4-corner manual fiducial placement."""

    points_changed = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(540, 400)
        self._pm: QPixmap | None = None
        self._img_w: int = 0
        self._img_h: int = 0
        self._manual_mode: bool = False
        self._points: list[tuple[float, float]] = []

    def set_image(self, rgb8: np.ndarray | None, *, clear_points: bool = False) -> None:
        if rgb8 is None:
            self._pm = None
            self._img_w = self._img_h = 0
        else:
            self._pm = rgb8_to_qpixmap(rgb8)
            self._img_h, self._img_w = rgb8.shape[:2]
        if clear_points:
            self._points.clear()
            self.points_changed.emit(0)
        self.update()

    def set_pixmap_file(self, path: Path) -> None:
        pm = QPixmap(str(path))
        if not pm.isNull():
            self._pm = pm
            self._img_w, self._img_h = pm.width(), pm.height()
            self.update()

    def set_manual_mode(self, enabled: bool) -> None:
        self._manual_mode = bool(enabled)
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.update()

    def clear_points(self) -> None:
        self._points.clear()
        self.points_changed.emit(0)
        self.update()

    def points(self) -> tuple[tuple[float, float], ...]:
        return tuple(self._points)

    def _draw_rect(self) -> QRectF:
        if self._pm is None or self._pm.isNull():
            return QRectF()
        pad = 16.0
        aw = max(40.0, self.width() - pad * 2)
        ah = max(40.0, self.height() - pad * 2)
        s = min(aw / self._pm.width(), ah / self._pm.height())
        dw, dh = self._pm.width() * s, self._pm.height() * s
        return QRectF((self.width() - dw) * 0.5, (self.height() - dh) * 0.5, dw, dh)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._manual_mode or self._pm is None:
            return
        if event.button() == Qt.MouseButton.RightButton:
            if self._points:
                self._points.pop()
                self.points_changed.emit(len(self._points))
                self.update()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            r = self._draw_rect()
            pos = event.position()
            if not r.contains(pos):
                return
            ix = (pos.x() - r.left()) / r.width() * self._img_w
            iy = (pos.y() - r.top()) / r.height() * self._img_h
            if len(self._points) >= 4:
                self._points.clear()
            self._points.append((ix, iy))
            self.points_changed.emit(len(self._points))
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor("#0B0D11"))

        if self._pm is None or self._pm.isNull():
            p.setPen(QColor("#5C6578"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "请先载入或扫描 IT8.7/1-1993 色卡图像")
            return

        r = self._draw_rect()
        p.drawPixmap(r, self._pm, QRectF(self._pm.rect()))

        if self._manual_mode and self._points:
            screen_pts = [
                QPointF(r.left() + (x / self._img_w) * r.width(), r.top() + (y / self._img_h) * r.height())
                for x, y in self._points
            ]
            # Connect polygon
            p.setPen(QPen(QColor("#E59A3D"), 1.6))
            for i in range(len(screen_pts) - 1):
                p.drawLine(screen_pts[i], screen_pts[i + 1])
            if len(screen_pts) == 4:
                p.drawLine(screen_pts[3], screen_pts[0])

            font = QFont("Microsoft YaHei UI", 8)
            font.setWeight(QFont.Weight.DemiBold)
            p.setFont(font)
            for idx, sp in enumerate(screen_pts):
                p.setPen(QPen(QColor("#0E1014"), 2.0))
                p.setBrush(QColor("#E59A3D"))
                p.drawEllipse(sp, 5.5, 5.5)
                lbl = _CORNER_LABELS[idx]
                box = QRectF(sp.x() + 8, sp.y() - 10, 48, 20)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(15, 18, 24, 210))
                p.drawRoundedRect(box, 4, 4)
                p.setPen(QColor("#F5B056"))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, lbl)


class It8CalibrationDialog(QDialog):
    """Modal darkroom dialog for IT8.7/1-1993 target ICC profiling."""

    profile_created = pyqtSignal(object)  # It8CalibrationResult

    def __init__(
        self,
        initial_rgb16: np.ndarray | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("IT8.7/1-1993 色卡色彩校准")
        self.resize(1040, 660)
        self.setMinimumSize(860, 560)

        self._rgb16: np.ndarray | None = initial_rgb16.copy() if initial_rgb16 is not None else None
        self._ref_path: Path | None = None
        self._result: It8CalibrationResult | None = None
        self._thread: _It8CalibThread | None = None
        self._showing_diag: bool = False

        self._build_ui()
        if self._rgb16 is not None:
            self._refresh_preview(clear_points=True)
        self._update_state()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left Preview Stage
        left = QWidget()
        left.setStyleSheet("background-color: #0B0D11;")
        ll = QVBoxLayout(left)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        btn_open_img = QToolButton()
        btn_open_img.setObjectName("IconBtn")
        btn_open_img.setText("打开色卡图…")
        btn_open_img.clicked.connect(self._on_open_image)
        bar.addWidget(btn_open_img)

        btn_rot = QToolButton()
        btn_rot.setObjectName("IconBtn")
        btn_rot.setText("↻ 旋转 90°")
        btn_rot.setToolTip("调整方向使色卡 22 列横向排布、灰阶条在底部")
        btn_rot.clicked.connect(self._on_rotate_90)
        bar.addWidget(btn_rot)

        self._btn_clear_pts = QToolButton()
        self._btn_clear_pts.setObjectName("IconBtn")
        self._btn_clear_pts.setText("清除定位点")
        self._btn_clear_pts.setVisible(False)
        self._btn_clear_pts.clicked.connect(lambda: self._canvas.clear_points())
        bar.addWidget(self._btn_clear_pts)

        bar.addStretch(1)

        self._btn_toggle_diag = QToolButton()
        self._btn_toggle_diag.setObjectName("IconBtn")
        self._btn_toggle_diag.setText("查看对齐诊断图")
        self._btn_toggle_diag.setCheckable(True)
        self._btn_toggle_diag.setVisible(False)
        self._btn_toggle_diag.toggled.connect(self._on_toggle_diag)
        bar.addWidget(self._btn_toggle_diag)

        ll.addLayout(bar)

        self._canvas = _It8Canvas()
        self._canvas.points_changed.connect(self._on_points_changed)
        ll.addWidget(self._canvas, 1)

        self._lbl_hint = QLabel("")
        self._lbl_hint.setStyleSheet("color: #8892A6; font-size: 11px;")
        ll.addWidget(self._lbl_hint)

        root.addWidget(left, 1)

        # Right Controls Dock
        right = QFrame()
        right.setObjectName("Sidebar")
        right.setFixedWidth(320)
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 16, 16, 16)
        rl.setSpacing(12)

        # 1. Reference Data (.txt / .it8)
        rl.addWidget(self._sec("IT8.7/1 参考文件 (.txt / .it8)"))
        ref_row = QHBoxLayout()
        ref_row.setSpacing(6)
        self._lbl_ref = QLabel("未选择参考文件")
        self._lbl_ref.setObjectName("PathLabel")
        ref_row.addWidget(self._lbl_ref, 1)
        btn_ref = QToolButton()
        btn_ref.setObjectName("IconBtn")
        btn_ref.setText("选择…")
        btn_ref.clicked.connect(self._on_pick_ref)
        ref_row.addWidget(btn_ref)
        rl.addLayout(ref_row)

        self._lbl_ref_meta = QLabel("")
        self._lbl_ref_meta.setStyleSheet("color: #8892A6; font-size: 11px;")
        self._lbl_ref_meta.setVisible(False)
        rl.addWidget(self._lbl_ref_meta)

        # 2. Profile Name
        rl.addWidget(self._sec("配置文件名称"))
        self._edit_name = QLineEdit("FS7200_IT8")
        self._edit_name.setStyleSheet(
            "background-color: #1B1F29; border: 1px solid #2A3040; border-radius: 6px; padding: 6px 8px; color: #E8ECF2;"
        )
        rl.addWidget(self._edit_name)

        # 3. Profile Model Type
        rl.addWidget(self._sec("色彩模型"))
        self._type_group = QButtonGroup(self)
        type_row = QHBoxLayout()
        type_row.setSpacing(6)
        self._btn_clut = QPushButton("3D LUT (高精度)")
        self._btn_clut.setObjectName("SegBtn")
        self._btn_clut.setCheckable(True)
        self._btn_clut.setChecked(True)
        self._btn_mat = QPushButton("矩阵曲线 (平滑)")
        self._btn_mat.setObjectName("SegBtn")
        self._btn_mat.setCheckable(True)
        self._type_group.addButton(self._btn_clut, 0)
        self._type_group.addButton(self._btn_mat, 1)
        type_row.addWidget(self._btn_clut, 1)
        type_row.addWidget(self._btn_mat, 1)
        rl.addLayout(type_row)

        # 4. Target Alignment Mode
        rl.addWidget(self._sec("定位方式"))
        self._align_group = QButtonGroup(self)
        align_row = QHBoxLayout()
        align_row.setSpacing(6)
        self._btn_auto = QPushButton("自动识别")
        self._btn_auto.setObjectName("SegBtn")
        self._btn_auto.setCheckable(True)
        self._btn_auto.setChecked(True)
        self._btn_manual = QPushButton("手动 4 角")
        self._btn_manual.setObjectName("SegBtn")
        self._btn_manual.setCheckable(True)
        self._btn_auto.clicked.connect(lambda: self._on_align_mode(False))
        self._btn_manual.clicked.connect(lambda: self._on_align_mode(True))
        self._align_group.addButton(self._btn_auto, 0)
        self._align_group.addButton(self._btn_manual, 1)
        align_row.addWidget(self._btn_auto, 1)
        align_row.addWidget(self._btn_manual, 1)
        rl.addLayout(align_row)

        # 5. Result Summary Card (shown after calibration)
        self._res_card = QFrame()
        self._res_card.setObjectName("DeviceCard")
        rc = QVBoxLayout(self._res_card)
        rc.setContentsMargins(12, 10, 12, 10)
        rc.setSpacing(4)
        self._lbl_res_title = QLabel("校准完成")
        self._lbl_res_title.setStyleSheet("color: #34C759; font-weight: 600; font-size: 13px;")
        self._lbl_res_stats = QLabel("")
        self._lbl_res_stats.setStyleSheet("color: #C7D0E0; font-size: 12px;")
        self._lbl_res_path = QLabel("")
        self._lbl_res_path.setStyleSheet("color: #7D8799; font-size: 11px;")
        self._lbl_res_path.setWordWrap(True)
        rc.addWidget(self._lbl_res_title)
        rc.addWidget(self._lbl_res_stats)
        rc.addWidget(self._lbl_res_path)
        self._res_card.setVisible(False)
        rl.addWidget(self._res_card)

        rl.addStretch(1)

        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setVisible(False)
        rl.addWidget(self._progress)

        self._btn_run = QPushButton("生成 IT8 ICC 配置文件")
        self._btn_run.setObjectName("PrimaryBtn")
        self._btn_run.clicked.connect(self._on_run_clicked)
        rl.addWidget(self._btn_run)

        self._btn_apply_close = QPushButton("应用并关闭")
        self._btn_apply_close.setObjectName("SecondaryBtn")
        self._btn_apply_close.setVisible(False)
        self._btn_apply_close.clicked.connect(self.accept)
        rl.addWidget(self._btn_apply_close)

        root.addWidget(right)

    @staticmethod
    def _sec(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("SectionTitle")
        return lbl

    def _refresh_preview(self, *, clear_points: bool = False) -> None:
        if self._rgb16 is None:
            self._canvas.set_image(None, clear_points=True)
            return
        u8 = render_film_preview(self._rgb16, "positive", auto_levels=True)
        self._showing_diag = False
        self._btn_toggle_diag.setChecked(False)
        self._canvas.set_image(u8, clear_points=clear_points)

    def _update_state(self) -> None:
        running = self._thread is not None and self._thread.isRunning()
        manual = self._btn_manual.isChecked()
        pts_ok = (not manual) or (len(self._canvas.points()) == 4)
        can_run = (
            not running
            and argyll_available()
            and self._rgb16 is not None
            and self._ref_path is not None
            and pts_ok
        )
        self._btn_run.setEnabled(can_run)
        self._progress.setVisible(running)
        self._btn_clear_pts.setVisible(manual and len(self._canvas.points()) > 0)

        if manual:
            n = len(self._canvas.points())
            if n < 4:
                self._lbl_hint.setText(f"请依次点击色卡四个角落标记：下一角 → {_CORNER_LABELS[n]}（右键撤销）")
            else:
                self._lbl_hint.setText("已定位 4 个角点，可点击右侧生成 ICC")
        else:
            self._lbl_hint.setText("建议横放 35mm 色卡使 22 列色块与底部灰阶完整入画")

    def _on_align_mode(self, manual: bool) -> None:
        self._canvas.set_manual_mode(manual)
        self._update_state()

    def _on_points_changed(self, _count: int) -> None:
        self._update_state()

    def _on_open_image(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "打开 IT8.7/1 色卡扫描图",
            str(DEFAULT_BROWSE_DIR),
            "16-bit 扫描图 (*.tif *.tiff *.dng);;所有文件 (*.*)",
        )
        if not path_str:
            return
        try:
            rgb, _ir, _dpi = load_offline_scan(Path(path_str))
            self._rgb16 = rgb
            self._refresh_preview(clear_points=True)
            self._update_state()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "打开失败", str(exc))

    def _on_rotate_90(self) -> None:
        if self._rgb16 is None:
            return
        self._rgb16 = np.ascontiguousarray(np.rot90(self._rgb16, k=-1))
        self._refresh_preview(clear_points=True)
        self._update_state()

    def _on_pick_ref(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "选择 IT8.7/1-1993 参考数据文件",
            str(DEFAULT_BROWSE_DIR),
            "IT8 参考数据 (*.txt *.it8 *.cie *.q60);;所有文件 (*.*)",
        )
        if not path_str:
            return
        try:
            info = parse_it8_reference(path_str)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "参考文件无效", str(exc))
            return

        self._ref_path = info.path
        self._lbl_ref.setText(info.path.name)
        self._lbl_ref.setToolTip(str(info.path))
        fmt = "XYZ" if info.has_xyz else "Lab"
        self._lbl_ref_meta.setText(f"{info.batch_id} · {info.num_sets} 色块 · {fmt} · {info.suggested_chart}")
        self._lbl_ref_meta.setVisible(True)
        self._edit_name.setText(f"FS7200_{info.batch_id}")
        self._update_state()

    def _on_run_clicked(self) -> None:
        if self._rgb16 is None or self._ref_path is None:
            return
        ptype: Literal["clut", "shaper_matrix"] = "clut" if self._btn_clut.isChecked() else "shaper_matrix"
        fids = self._canvas.points() if self._btn_manual.isChecked() else None
        name = self._edit_name.text().strip() or "FS7200_IT8"

        self._res_card.setVisible(False)
        self._btn_apply_close.setVisible(False)
        self._thread = _It8CalibThread(self._rgb16, self._ref_path, name, ptype, fids)
        self._thread.finished_ok.connect(self._on_calib_ok)
        self._thread.failed.connect(self._on_calib_fail)
        self._thread.start()
        self._update_state()

    @pyqtSlot(object)
    def _on_calib_ok(self, res: It8CalibrationResult) -> None:
        self._result = res
        de_avg = f"{res.avg_de2000:.2f}" if res.avg_de2000 is not None else "—"
        de_peak = f"{res.peak_de2000:.2f}" if res.peak_de2000 is not None else "—"
        self._lbl_res_stats.setText(f"平均 ΔE2000：{de_avg}  ·  峰值：{de_peak}  ·  {res.patch_count} 块")
        self._lbl_res_path.setText(str(res.icc_path))
        self._res_card.setVisible(True)
        self._btn_apply_close.setVisible(True)
        if res.diag_png_path is not None and res.diag_png_path.exists():
            self._btn_toggle_diag.setVisible(True)
            self._btn_toggle_diag.setChecked(True)
        self.profile_created.emit(res)
        self._update_state()

    @pyqtSlot(str)
    def _on_calib_fail(self, msg: str) -> None:
        self._update_state()
        QMessageBox.warning(self, "IT8 校准失败", msg)

    def _on_toggle_diag(self, show: bool) -> None:
        if show and self._result and self._result.diag_png_path and self._result.diag_png_path.exists():
            self._showing_diag = True
            self._canvas.set_pixmap_file(self._result.diag_png_path)
        else:
            self._showing_diag = False
            self._refresh_preview(clear_points=False)

    def created_result(self) -> It8CalibrationResult | None:
        return self._result
