# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent real-time darkroom RGB + Luma histogram widget with interactive Black/White point handles."""

from __future__ import annotations

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import QWidget

_BP_MIN = -0.25
_BP_MAX = 0.45
_WP_MIN = 0.55
_WP_MAX = 1.00


class HistogramWidget(QWidget):
    """Darkroom live RGB + Luma histogram with draggable Black/White point triangles."""

    levels_changed = pyqtSignal(float, float)  # (black_point -0.25..0.45, white_point 0.55..1.0)
    drag_finished = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(156)
        self.setMaximumHeight(168)
        self.setMouseTracking(True)

        self._hist_r: np.ndarray | None = None
        self._hist_g: np.ndarray | None = None
        self._hist_b: np.ndarray | None = None
        self._hist_l: np.ndarray | None = None
        self._clip_lo_pct: float = 0.0
        self._clip_hi_pct: float = 0.0

        self._bp: float = 0.0
        self._wp: float = 1.0
        self._dragging: str | None = None  # 'bp' | 'wp'
        self._hover: str | None = None

    def set_levels(self, black_point: float, white_point: float) -> None:
        bp = max(_BP_MIN, min(_BP_MAX, float(black_point)))
        wp = max(max(_WP_MIN, bp + 0.08), min(_WP_MAX, float(white_point)))
        if abs(bp - self._bp) > 1e-4 or abs(wp - self._wp) > 1e-4:
            self._bp = bp
            self._wp = wp
            self.update()

    def set_image(
        self,
        rgb8: np.ndarray | None,
        *,
        crop_norm: tuple[float, float, float, float] | None = None,
        crop_rects: list[tuple[float, float, float, float]] | None = None,
    ) -> None:
        if rgb8 is None or rgb8.size == 0:
            self._hist_r = self._hist_g = self._hist_b = self._hist_l = None
            self._clip_lo_pct = self._clip_hi_pct = 0.0
            self.setToolTip("")
            self.update()
            return

        arr = np.asarray(rgb8, dtype=np.uint8)
        h, w = arr.shape[:2]
        rects = crop_rects if crop_rects else ([crop_norm] if crop_norm is not None else None)
        if rects:
            rs, gs, bs = [], [], []
            for rect in rects:
                x0 = max(0, min(w - 2, int(round(rect[0] * w))))
                y0 = max(0, min(h - 2, int(round(rect[1] * h))))
                x1 = max(x0 + 2, min(w, int(round(rect[2] * w))))
                y1 = max(y0 + 2, min(h, int(round(rect[3] * h))))
                roi = arr[y0:y1, x0:x1]
                step = max(1, int(max(roi.shape[0], roi.shape[1]) // 240))
                sub = roi[::step, ::step]
                rs.append(sub[:, :, 0].ravel())
                gs.append(sub[:, :, 1].ravel())
                bs.append(sub[:, :, 2].ravel())
            r = np.concatenate(rs) if rs else arr[:, :, 0].ravel()
            g = np.concatenate(gs) if gs else arr[:, :, 1].ravel()
            b = np.concatenate(bs) if bs else arr[:, :, 2].ravel()
        else:
            # Fast stride subsampling keeps updates < 2 ms even on 3600 dpi full frames
            step = max(1, int(max(h, w) // 240))
            sub = arr[::step, ::step]
            r = sub[:, :, 0].ravel()
            g = sub[:, :, 1].ravel()
            b = sub[:, :, 2].ravel()
        luma = (
            (54 * r.astype(np.uint32) + 183 * g.astype(np.uint32) + 19 * b.astype(np.uint32)) >> 8
        ).astype(np.uint8)

        hr = np.bincount(r, minlength=256).astype(np.float32)
        hg = np.bincount(g, minlength=256).astype(np.float32)
        hb = np.bincount(b, minlength=256).astype(np.float32)
        hl = np.bincount(luma, minlength=256).astype(np.float32)

        total = float(max(1, r.size))
        self._clip_lo_pct = float((hl[0] + hl[1]) / total * 100.0)
        self._clip_hi_pct = float((hl[254] + hl[255]) / total * 100.0)

        # Normalize using 98.5th percentile of interior bins so pure border spikes don't crush curves
        stacked = np.concatenate([hr[2:254], hg[2:254], hb[2:254], hl[2:254]])
        ref = float(np.percentile(stacked, 98.5)) if stacked.size else 1.0
        ref = max(ref, float(stacked.max()) * 0.35, 1.0)

        def _norm(v: np.ndarray) -> np.ndarray:
            # Gentle 3-tap smoothing + power-0.70 compression for readable darkroom tails
            sm = np.convolve(v, np.array([0.2, 0.6, 0.2], dtype=np.float32), mode="same")
            return np.power(np.clip(sm / ref, 0.0, 1.25) / 1.25, 0.72)

        self._hist_r = _norm(hr)
        self._hist_g = _norm(hg)
        self._hist_b = _norm(hb)
        self._hist_l = _norm(hl)

        self.setToolTip(
            f"暗部溢出 (0-1): {self._clip_lo_pct:.1f}%  ·  高光溢出 (254-255): {self._clip_hi_pct:.1f}%\n"
            "拖动下方黑/白三角可直接设定黑点与白点（黑三角向左拖出左缘可设负值抬升暗部，双击复位）"
        )
        self.update()

    # ---- Layout geometry ----

    def _plot_rect(self) -> QRectF:
        return QRectF(6.0, 6.0, max(20.0, self.width() - 12.0), max(40.0, self.height() - 34.0))

    def _bar_rect(self) -> QRectF:
        pr = self._plot_rect()
        return QRectF(pr.left(), pr.bottom() + 7.0, pr.width(), 6.0)

    def _x_for_val(self, v: float) -> float:
        pr = self._plot_rect()
        return pr.left() + max(0.0, min(1.0, v)) * pr.width()

    def _val_for_x(self, x: float) -> float:
        pr = self._plot_rect()
        if pr.width() <= 1.0:
            return 0.0
        return max(0.0, min(1.0, (x - pr.left()) / pr.width()))

    def _hit_handle(self, pos: QPointF) -> str | None:
        br = self._bar_rect()
        if pos.y() < br.top() - 6.0 or pos.y() > self.height():
            return None
        bx = self._x_for_val(max(0.0, self._bp))
        wx = self._x_for_val(self._wp)
        db = abs(pos.x() - bx)
        dw = abs(pos.x() - wx)
        if db <= 12.0 and db <= dw:
            return "bp"
        if dw <= 12.0:
            return "wp"
        return None

    # ---- Mouse interaction on Black/White handles ----

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_handle(event.position())
            if hit is not None:
                self._dragging = hit
                self._update_drag(event.position())
                return
            # Clicking directly on the gradient bar snaps nearest handle
            br = self._bar_rect()
            if br.top() - 4.0 <= event.position().y() <= self.height():
                v = self._val_for_x(event.position().x())
                self._dragging = "bp" if abs(v - self._bp) <= abs(v - self._wp) else "wp"
                self._update_drag(event.position())
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging is not None:
            self._update_drag(event.position())
            return
        hit = self._hit_handle(event.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(QCursor(Qt.CursorShape.SizeHorCursor if hit else Qt.CursorShape.ArrowCursor))
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging is not None:
            self._dragging = None
            self.update()
            self.drag_finished.emit()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_handle(event.position())
            if hit == "bp" and abs(self._bp) > 1e-4:
                self._bp = 0.0
                self.levels_changed.emit(self._bp, self._wp)
                self.drag_finished.emit()
                self.update()
                return
            if hit == "wp" and abs(self._wp - 1.0) > 1e-4:
                self._wp = 1.0
                self.levels_changed.emit(self._bp, self._wp)
                self.drag_finished.emit()
                self.update()
                return
        super().mouseDoubleClickEvent(event)

    def _update_drag(self, pos: QPointF) -> None:
        pr = self._plot_rect()
        if self._dragging == "bp":
            if pos.x() < pr.left():
                # Dragging past the left edge smoothly enters negative Black Point (-25%..0%)
                neg = -min(abs(_BP_MIN), (pr.left() - pos.x()) / 64.0 * abs(_BP_MIN))
                new_bp = round(neg, 3)
            else:
                v = self._val_for_x(pos.x())
                new_bp = max(0.0, min(_BP_MAX, min(self._wp - 0.10, round(v, 3))))
            if abs(new_bp - self._bp) > 1e-4:
                self._bp = new_bp
                self.levels_changed.emit(self._bp, self._wp)
                self.update()
        elif self._dragging == "wp":
            v = self._val_for_x(pos.x())
            new_wp = max(_WP_MIN, max(self._bp + 0.10, min(_WP_MAX, round(v, 3))))
            if abs(new_wp - self._wp) > 1e-4:
                self._wp = new_wp
                self.levels_changed.emit(self._bp, self._wp)
                self.update()

    # ---- Painting ----

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        pr = self._plot_rect()
        # Recessed darkroom frame
        painter.setPen(QPen(QColor("#232936"), 1.0))
        painter.setBrush(QColor("#0C0E12"))
        painter.drawRoundedRect(pr, 7, 7)

        # Hairline quarter gridlines (25% / 50% / 75%)
        painter.setPen(QPen(QColor("#1A1F2B"), 1.0))
        for q in (0.25, 0.5, 0.75):
            gx = pr.left() + pr.width() * q
            painter.drawLine(QPointF(gx, pr.top() + 2), QPointF(gx, pr.bottom() - 2))

        inner = pr.adjusted(2.0, 6.0, -2.0, -2.0)

        if self._hist_l is not None:
            assert self._hist_r is not None and self._hist_g is not None and self._hist_b is not None
            # RGB filled channels + crisp strokes
            channels = (
                (self._hist_r, QColor(239, 68, 68, 66), QColor(248, 113, 113, 175)),
                (self._hist_g, QColor(34, 197, 94, 60), QColor(74, 222, 128, 170)),
                (self._hist_b, QColor(59, 130, 246, 68), QColor(96, 165, 250, 185)),
            )
            for arr, fill_col, stroke_col in channels:
                self._draw_curve(painter, inner, arr, fill_col, stroke_col, stroke_w=1.05)

            # Luma silhouette contour on top
            self._draw_curve(
                painter,
                inner,
                self._hist_l,
                QColor(226, 232, 240, 26),
                QColor(226, 232, 240, 150),
                stroke_w=1.1,
            )

            # Subtle clipping indicator LEDs in upper corners
            lo_col = QColor("#38BDF8") if self._clip_lo_pct >= 0.6 else QColor("#252B38")
            hi_col = QColor("#F87171") if self._clip_hi_pct >= 0.6 else QColor("#252B38")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(lo_col)
            painter.drawEllipse(QPointF(pr.left() + 9, pr.top() + 9), 3.0, 3.0)
            painter.setBrush(hi_col)
            painter.drawEllipse(QPointF(pr.right() - 9, pr.top() + 9), 3.0, 3.0)
        else:
            painter.setPen(QColor("#4B5568"))
            painter.drawText(pr, Qt.AlignmentFlag.AlignCenter, "无图像数据")

        # Vertical guide markers for active Black / White point when moved from extremes
        if self._bp > 0.002:
            bx = self._x_for_val(self._bp)
            painter.setPen(QPen(QColor(229, 154, 61, 130), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(bx, pr.top() + 2), QPointF(bx, pr.bottom() - 2))
        elif self._bp < -0.0005:
            # Visual indicator for lifted (negative) black point
            painter.setPen(QPen(QColor(56, 189, 248, 170), 1.4))
            painter.drawLine(QPointF(pr.left() + 1.5, pr.top() + 5), QPointF(pr.left() + 1.5, pr.bottom() - 5))
            font = QFont("Microsoft YaHei UI", 8)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            badge_rect = QRectF(pr.left() + 16.0, pr.top() + 3.0, 46.0, 14.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 28, 42, 200))
            painter.drawRoundedRect(badge_rect, 4.0, 4.0)
            painter.setPen(QColor("#38BDF8"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, f"{self._bp * 100.0:.1f}%")
        if self._wp < 0.998:
            wx = self._x_for_val(self._wp)
            painter.setPen(QPen(QColor(229, 154, 61, 130), 1.0, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(wx, pr.top() + 2), QPointF(wx, pr.bottom() - 2))

        # Grayscale gradient bar underneath
        br = self._bar_rect()
        grad = QLinearGradient(br.left(), 0.0, br.right(), 0.0)
        grad.setColorAt(0.0, QColor("#0A0C10"))
        grad.setColorAt(0.5, QColor("#7A8291"))
        grad.setColorAt(1.0, QColor("#F3F6FA"))
        painter.setPen(QPen(QColor("#2A3140"), 1.0))
        painter.setBrush(grad)
        painter.drawRoundedRect(br, 3, 3)

        # Interactive Black & White triangle handles
        is_neg_bp = self._bp < -0.0005
        bp_cx = pr.left() if is_neg_bp else self._x_for_val(self._bp)
        bp_fill = QColor("#162B3D") if is_neg_bp else QColor("#14171D")
        if self._dragging == "bp" or self._hover == "bp":
            bp_border = QColor("#38BDF8") if is_neg_bp else QColor("#E59A3D")
        else:
            bp_border = QColor("#38BDF8") if is_neg_bp else QColor("#CBD5E1")
        self._draw_triangle(
            painter,
            bp_cx,
            br.bottom() + 2.0,
            fill=bp_fill,
            border=bp_border,
        )
        self._draw_triangle(
            painter,
            self._x_for_val(self._wp),
            br.bottom() + 2.0,
            fill=QColor("#F1F5F9"),
            border=QColor("#E59A3D") if (self._dragging == "wp" or self._hover == "wp") else QColor("#94A3B8"),
        )

    @staticmethod
    def _draw_curve(
        painter: QPainter,
        rect: QRectF,
        bins: np.ndarray,
        fill_col: QColor,
        stroke_col: QColor,
        *,
        stroke_w: float = 1.0,
    ) -> None:
        n = len(bins)
        w = rect.width()
        h = rect.height()
        x0 = rect.left()
        y_bot = rect.bottom()

        line_path = QPainterPath()
        fill_path = QPainterPath()
        fill_path.moveTo(x0, y_bot)
        for i in range(n):
            px = x0 + (i / (n - 1)) * w
            py = y_bot - float(bins[i]) * h
            if i == 0:
                line_path.moveTo(px, py)
            else:
                line_path.lineTo(px, py)
            fill_path.lineTo(px, py)
        fill_path.lineTo(x0 + w, y_bot)
        fill_path.closeSubpath()

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill_col)
        painter.drawPath(fill_path)

        painter.setPen(QPen(stroke_col, stroke_w))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(line_path)

    @staticmethod
    def _draw_triangle(painter: QPainter, cx: float, top_y: float, *, fill: QColor, border: QColor) -> None:
        poly = QPolygonF(
            [
                QPointF(cx, top_y),
                QPointF(cx - 5.5, top_y + 9.0),
                QPointF(cx + 5.5, top_y + 9.0),
            ]
        )
        painter.setPen(QPen(border, 1.4))
        painter.setBrush(fill)
        painter.drawPolygon(poly)
