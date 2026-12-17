# SPDX-License-Identifier: GPL-3.0-or-later
"""High-craft darkroom canvas with zoom, pan, free-move/free-corner crop quads, split compare, and dual half-frame boxes."""

from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PyQt6.QtWidgets import QWidget

from studio.auto_crop import Quad, clamp_quad, quad_bounding_rect, quad_from_rect

_COLOR_SINGLE = QColor("#E59A3D")
_COLOR_HALF_1 = QColor("#E59A3D")
_COLOR_HALF_2 = QColor("#38BDF8")


def rgb8_to_qpixmap(rgb8: np.ndarray) -> QPixmap:
    arr = np.ascontiguousarray(rgb8, dtype=np.uint8)
    h, w, _ = arr.shape
    qimg = QImage(arr.data, w, h, w * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg)


def _dist_point_to_segment(p: QPointF, a: QPointF, b: QPointF) -> float:
    dx, dy = b.x() - a.x(), b.y() - a.y()
    l2 = dx * dx + dy * dy
    if l2 <= 1e-6:
        return math.hypot(p.x() - a.x(), p.y() - a.y())
    t = max(0.0, min(1.0, ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / l2))
    proj_x = a.x() + t * dx
    proj_y = a.y() + t * dy
    return math.hypot(p.x() - proj_x, p.y() - proj_y)


class FilmCanvas(QWidget):
    """Interactive darkroom film viewport.

    Supports:
    - Fit-to-view & smooth cursor-centered zoom (wheel or buttons)
    - Pan via drag (when no region is hit, or middle / Ctrl+left drag)
    - Single-frame OR dual independent half-frame (图 1 / 图 2) crop regions
    - Drag any corner, any edge, or interior to freely move & resize each region
    - Free 4-corner perspective quad mode (move each vertex independently)
    - Real-time draggable Before / After split curtain for IR dust comparison
    """

    crop_changed = pyqtSignal(object)  # tuple[float, float, float, float] | None (overall bounding or active)
    regions_changed = pyqtSignal()
    active_half_changed = pyqtSignal(int)  # 0 or 1
    zoom_changed = pyqtSignal(float)
    point_picked = pyqtSignal(str, float, float)  # (kind: 'wb'|'black'|'white'|'base', nx, ny)
    pick_mode_changed = pyqtSignal(object)  # str | None

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setMinimumSize(480, 360)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._primary_pm: QPixmap | None = None
        self._compare_pm: QPixmap | None = None
        self._logical_w: int = 0
        self._logical_h: int = 0
        self._split_mode: bool = False
        self._split_ratio: float = 0.5
        self._dragging_split: bool = False

        # Crop & Half-Frame state
        self._crop_draw_enabled: bool = False
        self._free_corners: bool = False
        self._single_quad: Quad | None = None

        self._half_enabled: bool = False
        self._half_quads: list[Quad | None] = [None, None]
        self._active_half_idx: int = 0  # 0 = 图 1, 1 = 图 2

        # Active drag gesture
        self._drag_kind: str | None = None  # 'draw' | 'corner' | 'edge' | 'move'
        self._drag_target_slot: int = -1  # -1 = single, 0 = half1, 1 = half2
        self._drag_sub_idx: int = 0  # corner index 0..3 or edge index 0..3
        self._drag_start_pt = QPointF(0.0, 0.0)
        self._drag_curr_pt = QPointF(0.0, 0.0)
        self._drag_orig_quad: Quad | None = None

        # Eyedropper pick mode ('wb' | 'black' | 'white' | 'base' | None)
        self._pick_mode: str | None = None

        # Viewport zoom & pan
        self._fit_mode: bool = True
        self._zoom: float = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._panning: bool = False
        self._pan_start = QPointF(0.0, 0.0)
        self._pan_origin = QPointF(0.0, 0.0)

    def has_image(self) -> bool:
        return self._primary_pm is not None

    def set_images(
        self,
        primary_rgb8: np.ndarray | None,
        *,
        compare_rgb8: np.ndarray | None = None,
        split_mode: bool = False,
        reset_view: bool = False,
        logical_size: tuple[int, int] | None = None,
    ) -> None:
        prev_logical = (self._logical_w, self._logical_h) if self._primary_pm is not None else None
        self._primary_pm = rgb8_to_qpixmap(primary_rgb8) if primary_rgb8 is not None else None
        self._compare_pm = rgb8_to_qpixmap(compare_rgb8) if compare_rgb8 is not None else None
        self._split_mode = bool(split_mode and self._primary_pm is not None and self._compare_pm is not None)
        if self._primary_pm is not None and not self._primary_pm.isNull():
            if logical_size is not None and logical_size[0] > 0 and logical_size[1] > 0:
                self._logical_w, self._logical_h = int(logical_size[0]), int(logical_size[1])
            else:
                self._logical_w = self._primary_pm.width()
                self._logical_h = self._primary_pm.height()
            new_logical: tuple[int, int] | None = (self._logical_w, self._logical_h)
        else:
            self._logical_w = self._logical_h = 0
            new_logical = None
        if reset_view or prev_logical != new_logical:
            self.fit_to_view()
        else:
            self.update()

    def displayed_width(self) -> float:
        return self._image_rect().width() if self._primary_pm is not None else 0.0

    # ---- Crop / Free-corner / Half-frame public API ----

    def set_crop_enabled(self, enabled: bool) -> None:
        self._crop_draw_enabled = bool(enabled)
        self._update_cursor()
        self.update()

    def set_pick_mode(self, mode: str | None) -> None:
        val = mode if mode in ("wb", "black", "white", "base") else None
        if self._pick_mode != val:
            self._pick_mode = val
            self.pick_mode_changed.emit(val)
            self._update_cursor()
            self.update()

    def pick_mode(self) -> str | None:
        return self._pick_mode

    def set_free_corners(self, enabled: bool) -> None:
        self._free_corners = bool(enabled)
        if not self._free_corners:
            # Snap any skewed quads back to clean axis-aligned rectangles when turning off free corners
            if self._single_quad is not None:
                self._single_quad = quad_from_rect(quad_bounding_rect(self._single_quad))
            for i in (0, 1):
                if self._half_quads[i] is not None:
                    self._half_quads[i] = quad_from_rect(quad_bounding_rect(self._half_quads[i]))  # type: ignore[arg-type]
            self._emit_region_signals()
        self.update()

    def set_crop_norm(self, crop: tuple[float, float, float, float] | None) -> None:
        self._single_quad = quad_from_rect(crop) if crop is not None else None
        self._emit_region_signals()
        self.update()

    def set_single_quad(self, quad: Quad | None) -> None:
        self._single_quad = clamp_quad(quad) if quad is not None else None
        self._emit_region_signals()
        self.update()

    def single_quad(self) -> Quad | None:
        return self._single_quad

    def set_half_frame_mode(self, enabled: bool, *, box1: Quad | None = None, box2: Quad | None = None) -> None:
        self._half_enabled = bool(enabled)
        if box1 is not None:
            self._half_quads[0] = clamp_quad(box1)
        if box2 is not None:
            self._half_quads[1] = clamp_quad(box2)
        self._emit_region_signals()
        self.update()

    def set_half_quads(self, box1: Quad | None, box2: Quad | None) -> None:
        self._half_quads[0] = clamp_quad(box1) if box1 is not None else None
        self._half_quads[1] = clamp_quad(box2) if box2 is not None else None
        self._emit_region_signals()
        self.update()

    def half_quads(self) -> tuple[Quad | None, Quad | None]:
        return (self._half_quads[0], self._half_quads[1])

    def set_active_half(self, idx: int) -> None:
        idx = 1 if idx == 1 else 0
        if self._active_half_idx != idx:
            self._active_half_idx = idx
            self.active_half_changed.emit(idx)
            self.update()

    def active_half(self) -> int:
        return self._active_half_idx

    def clear_all_crops(self) -> None:
        self._single_quad = None
        self._half_quads = [None, None]
        self._emit_region_signals()
        self.update()

    def mirror_crops_h(self) -> None:
        """Mirror active crop quads horizontally so overlays stay aligned after flip_h."""
        def _flip_q(q: Quad) -> Quad:
            p0, p1, p2, p3 = q
            return (
                (1.0 - p1[0], p1[1]),
                (1.0 - p0[0], p0[1]),
                (1.0 - p3[0], p3[1]),
                (1.0 - p2[0], p2[1]),
            )

        changed = False
        if self._single_quad is not None:
            self._single_quad = clamp_quad(_flip_q(self._single_quad))
            changed = True
        for i in (0, 1):
            if self._half_quads[i] is not None:
                self._half_quads[i] = clamp_quad(_flip_q(self._half_quads[i]))  # type: ignore[arg-type]
                changed = True
        if changed:
            self._emit_region_signals()
            self.update()

    def has_any_crop(self) -> bool:
        if self._half_enabled:
            return self._half_quads[0] is not None or self._half_quads[1] is not None
        return self._single_quad is not None

    def crop_norm(self) -> tuple[float, float, float, float] | None:
        """Overall normalized bounding rect (used for hardware scan area)."""
        if self._half_enabled:
            boxes = [quad_bounding_rect(q) for q in self._half_quads if q is not None]
            if not boxes:
                return None
            return (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
        if self._single_quad is None:
            return None
        return quad_bounding_rect(self._single_quad)

    def _emit_region_signals(self) -> None:
        self.crop_changed.emit(self.crop_norm())
        self.regions_changed.emit()

    # ---- Zoom & coordinate helpers ----

    def fit_to_view(self) -> None:
        self._fit_mode = True
        self._pan = QPointF(0.0, 0.0)
        self._zoom = self._compute_fit_zoom()
        if self._primary_pm is not None:
            self.zoom_changed.emit(self._zoom)
        self.update()

    def set_zoom(self, scale: float) -> None:
        if self._primary_pm is None:
            return
        self._fit_mode = False
        self._zoom = max(0.05, min(12.0, float(scale)))
        self.zoom_changed.emit(self._zoom)
        self.update()

    def zoom_step(self, factor: float) -> None:
        if self._primary_pm is None:
            return
        self.set_zoom(self._effective_zoom() * factor)

    def _compute_fit_zoom(self) -> float:
        if self._primary_pm is None or self._primary_pm.isNull():
            return 1.0
        lw = max(1, self._logical_w or self._primary_pm.width())
        lh = max(1, self._logical_h or self._primary_pm.height())
        pad = 30.0
        avail_w = max(60.0, self.width() - pad * 2)
        avail_h = max(60.0, self.height() - pad * 2)
        return min(avail_w / lw, avail_h / lh)

    def _effective_zoom(self) -> float:
        return self._compute_fit_zoom() if self._fit_mode else self._zoom

    def _image_rect(self) -> QRectF:
        if self._primary_pm is None or self._primary_pm.isNull():
            return QRectF()
        lw = max(1, self._logical_w or self._primary_pm.width())
        lh = max(1, self._logical_h or self._primary_pm.height())
        z = self._effective_zoom()
        dw = lw * z
        dh = lh * z
        cx = self.width() * 0.5 + self._pan.x()
        cy = self.height() * 0.5 + self._pan.y()
        return QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)

    def _norm_to_screen(self, pt: tuple[float, float], rect: QRectF) -> QPointF:
        return QPointF(rect.left() + pt[0] * rect.width(), rect.top() + pt[1] * rect.height())

    def _screen_to_norm(self, pt: QPointF) -> tuple[float, float]:
        r = self._image_rect()
        if r.width() <= 0 or r.height() <= 0:
            return (0.0, 0.0)
        return (
            max(0.0, min(1.0, (pt.x() - r.left()) / r.width())),
            max(0.0, min(1.0, (pt.y() - r.top()) / r.height())),
        )

    def _quad_to_screen_pts(self, quad: Quad, rect: QRectF) -> list[QPointF]:
        return [self._norm_to_screen(p, rect) for p in quad]

    def _active_slots_in_hit_order(self) -> list[tuple[int, Quad]]:
        if self._split_mode:
            return []
        if self._half_enabled:
            order = [self._active_half_idx, 1 - self._active_half_idx]
            return [(idx, self._half_quads[idx]) for idx in order if self._half_quads[idx] is not None]  # type: ignore[misc]
        if self._single_quad is not None:
            return [(-1, self._single_quad)]
        return []

    def _get_slot_quad(self, slot: int) -> Quad | None:
        return self._single_quad if slot == -1 else self._half_quads[slot]

    def _set_slot_quad(self, slot: int, quad: Quad | None) -> None:
        val = clamp_quad(quad) if quad is not None else None
        if slot == -1:
            self._single_quad = val
        else:
            self._half_quads[slot] = val
        self._emit_region_signals()

    def _split_x_screen(self, rect: QRectF) -> float:
        return rect.left() + rect.width() * self._split_ratio

    def _near_split_handle(self, pos: QPointF) -> bool:
        if not self._split_mode or self._primary_pm is None:
            return False
        rect = self._image_rect()
        sx = self._split_x_screen(rect)
        return abs(pos.x() - sx) <= 14.0 and rect.top() - 10 <= pos.y() <= rect.bottom() + 10

    def _hit_test_regions(self, pos: QPointF) -> tuple[str, int, int] | None:
        """Return ``(kind, slot, sub_idx)`` where kind is 'corner' | 'edge' | 'move'."""
        if self._primary_pm is None:
            return None
        rect = self._image_rect()
        slots = self._active_slots_in_hit_order()
        if not slots:
            return None

        # 1. Corner handles (highest priority)
        corner_tol = 12.0
        for slot, quad in slots:
            pts = self._quad_to_screen_pts(quad, rect)
            for ci, sp in enumerate(pts):
                if math.hypot(pos.x() - sp.x(), pos.y() - sp.y()) <= corner_tol:
                    return ("corner", slot, ci)

        # 2. Edge handles (0=top, 1=right, 2=bottom, 3=left)
        edge_tol = 9.0
        for slot, quad in slots:
            pts = self._quad_to_screen_pts(quad, rect)
            for ei in range(4):
                if _dist_point_to_segment(pos, pts[ei], pts[(ei + 1) % 4]) <= edge_tol:
                    return ("edge", slot, ei)

        # 3. Interior drag-to-move
        for slot, quad in slots:
            poly = QPolygonF(self._quad_to_screen_pts(quad, rect))
            if poly.containsPoint(pos, Qt.FillRule.OddEvenFill):
                return ("move", slot, 0)

        return None

    def _update_cursor(self, pos: QPointF | None = None) -> None:
        if self._pick_mode is not None and self._primary_pm is not None:
            self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
            return
        if pos is not None and self._near_split_handle(pos):
            self.setCursor(QCursor(Qt.CursorShape.SplitHCursor))
            return
        if pos is not None:
            hit = self._hit_test_regions(pos)
            if hit is not None:
                kind, _slot, sub = hit
                if kind == "move":
                    self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
                    return
                if self._free_corners:
                    self.setCursor(QCursor(Qt.CursorShape.CrossCursor if kind == "corner" else Qt.CursorShape.SizeAllCursor))
                    return
                if kind == "corner":
                    cur = Qt.CursorShape.SizeFDiagCursor if sub in (0, 2) else Qt.CursorShape.SizeBDiagCursor
                    self.setCursor(QCursor(cur))
                    return
                if kind == "edge":
                    cur = Qt.CursorShape.SizeVerCursor if sub in (0, 2) else Qt.CursorShape.SizeHorCursor
                    self.setCursor(QCursor(cur))
                    return
        if self._panning:
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        elif self._crop_draw_enabled and self._primary_pm is not None:
            self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        elif self._primary_pm is not None and not self._fit_mode:
            self.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
        else:
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))

    # ---- Qt Events ----

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._fit_mode and self._primary_pm is not None:
            self._zoom = self._compute_fit_zoom()
            self.zoom_changed.emit(self._zoom)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        if self._primary_pm is None:
            return
        delta = event.angleDelta().y()
        if delta == 0:
            return
        old_z = self._effective_zoom()
        factor = 1.18 if delta > 0 else (1.0 / 1.18)
        new_z = max(0.05, min(12.0, old_z * factor))
        if abs(new_z - old_z) < 1e-6:
            return
        pos = event.position()
        center = QPointF(self.width() * 0.5, self.height() * 0.5)
        offset_from_img_center = pos - (center + self._pan)
        self._pan = self._pan - offset_from_img_center * (new_z / old_z - 1.0)
        self._fit_mode = False
        self._zoom = new_z
        self.zoom_changed.emit(self._zoom)
        self._update_cursor(pos)
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._primary_pm is None:
            return
        pos = event.position()

        if event.button() == Qt.MouseButton.RightButton:
            if self._pick_mode is not None:
                self.set_pick_mode(None)
                return
            hit = self._hit_test_regions(pos)
            if hit is not None:
                self._set_slot_quad(hit[1], None)
            elif self.has_any_crop():
                self.clear_all_crops()
            self.update()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._pick_mode is not None:
            rect = self._image_rect()
            if rect.contains(pos):
                nx, ny = self._screen_to_norm(pos)
                kind = self._pick_mode
                self.set_pick_mode(None)
                self.point_picked.emit(kind, nx, ny)
                return

        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton
            and (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            self._panning = True
            self._pan_start = pos
            self._pan_origin = QPointF(self._pan)
            self._update_cursor(pos)
            return

        if event.button() == Qt.MouseButton.LeftButton:
            if self._near_split_handle(pos):
                self._dragging_split = True
                return

            hit = self._hit_test_regions(pos)
            if hit is not None:
                kind, slot, sub = hit
                if slot in (0, 1):
                    self.set_active_half(slot)
                self._drag_kind = kind
                self._drag_target_slot = slot
                self._drag_sub_idx = sub
                self._drag_start_pt = pos
                self._drag_curr_pt = pos
                self._drag_orig_quad = self._get_slot_quad(slot)
                return

            if self._crop_draw_enabled and not self._split_mode:
                self._drag_kind = "draw"
                self._drag_target_slot = self._active_half_idx if self._half_enabled else -1
                self._drag_start_pt = pos
                self._drag_curr_pt = pos
                self._drag_orig_quad = None
                self.update()
                return

            self._panning = True
            self._pan_start = pos
            self._pan_origin = QPointF(self._pan)
            self._update_cursor(pos)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        if self._dragging_split and self._primary_pm is not None:
            rect = self._image_rect()
            if rect.width() > 1:
                self._split_ratio = max(0.02, min(0.98, (pos.x() - rect.left()) / rect.width()))
                self.update()
            return

        if self._drag_kind is not None:
            self._drag_curr_pt = pos
            if self._drag_kind == "draw":
                self.update()
                return
            if self._drag_orig_quad is not None:
                self._apply_quad_drag(pos)
                self.update()
            return

        if self._panning:
            self._pan = self._pan_origin + (pos - self._pan_start)
            self.update()
            return

        self._update_cursor(pos)

    def _apply_quad_drag(self, pos: QPointF) -> None:
        orig = self._drag_orig_quad
        if orig is None:
            return
        nx0, ny0 = self._screen_to_norm(self._drag_start_pt)
        nx1, ny1 = self._screen_to_norm(pos)
        dx, dy = nx1 - nx0, ny1 - ny0
        pts = [list(p) for p in orig]
        min_span = 0.04

        if self._drag_kind == "move":
            xs = [p[0] for p in orig]
            ys = [p[1] for p in orig]
            dx = max(-min(xs), min(1.0 - max(xs), dx))
            dy = max(-min(ys), min(1.0 - max(ys), dy))
            moved = tuple((p[0] + dx, p[1] + dy) for p in orig)
            self._set_slot_quad(self._drag_target_slot, moved)  # type: ignore[arg-type]
            return

        if self._free_corners:
            if self._drag_kind == "corner":
                ci = self._drag_sub_idx
                pts[ci][0] = max(0.0, min(1.0, nx1))
                pts[ci][1] = max(0.0, min(1.0, ny1))
            elif self._drag_kind == "edge":
                i0, i1 = self._drag_sub_idx, (self._drag_sub_idx + 1) % 4
                for idx in (i0, i1):
                    pts[idx][0] = max(0.0, min(1.0, orig[idx][0] + dx))
                    pts[idx][1] = max(0.0, min(1.0, orig[idx][1] + dy))
            self._set_slot_quad(self._drag_target_slot, tuple((p[0], p[1]) for p in pts))  # type: ignore[arg-type]
            return

        # Rectangular resize
        rx0, ry0, rx1, ry1 = quad_bounding_rect(orig)
        if self._drag_kind == "corner":
            ci = self._drag_sub_idx
            if ci in (0, 3):
                rx0 = min(rx1 - min_span, max(0.0, nx1))
            if ci in (1, 2):
                rx1 = max(rx0 + min_span, min(1.0, nx1))
            if ci in (0, 1):
                ry0 = min(ry1 - min_span, max(0.0, ny1))
            if ci in (2, 3):
                ry1 = max(ry0 + min_span, min(1.0, ny1))
        elif self._drag_kind == "edge":
            ei = self._drag_sub_idx
            if ei == 0:
                ry0 = min(ry1 - min_span, max(0.0, ny1))
            elif ei == 1:
                rx1 = max(rx0 + min_span, min(1.0, nx1))
            elif ei == 2:
                ry1 = max(ry0 + min_span, min(1.0, ny1))
            elif ei == 3:
                rx0 = min(rx1 - min_span, max(0.0, nx1))
        self._set_slot_quad(self._drag_target_slot, quad_from_rect((rx0, ry0, rx1, ry1)))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging_split:
            self._dragging_split = False
            self._update_cursor(event.position())
            return

        if self._drag_kind == "draw":
            p0 = self._screen_to_norm(self._drag_start_pt)
            p1 = self._screen_to_norm(self._drag_curr_pt)
            slot = self._drag_target_slot
            self._drag_kind = None
            x0, x1 = sorted((p0[0], p1[0]))
            y0, y1 = sorted((p0[1], p1[1]))
            if (x1 - x0) >= 0.04 and (y1 - y0) >= 0.04:
                self._set_slot_quad(slot, quad_from_rect((x0, y0, x1, y1)))
                # Smooth half-frame workflow: after drawing 图 1, auto-ready 图 2 if empty!
                if self._half_enabled and slot == 0 and self._half_quads[1] is None:
                    self.set_active_half(1)
            self.update()
            return

        if self._drag_kind is not None:
            self._drag_kind = None
            self._drag_orig_quad = None
            self._update_cursor(event.position())
            return

        if self._panning:
            self._panning = False
            self._update_cursor(event.position())

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._primary_pm is None:
            return
        if self._fit_mode:
            self.set_zoom(1.0)
        else:
            self.fit_to_view()

    # ---- Painting ----

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        painter.fillRect(self.rect(), QColor("#0E1014"))
        if self._primary_pm is None or self._primary_pm.isNull():
            return

        rect = self._image_rect()
        painter.setPen(QPen(QColor("#232834"), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect.adjusted(-1, -1, 1, 1))

        if self._split_mode and self._compare_pm is not None:
            self._paint_compare_split(painter, rect)
            return

        painter.drawPixmap(rect, self._primary_pm, QRectF(self._primary_pm.rect()))
        self._paint_crop_regions(painter, rect)
        if self._pick_mode is not None:
            prompts = {
                "wb": "点击画面中性灰采样白平衡 · 右键取消",
                "black": "点击暗部采样黑点 · 右键取消",
                "white": "点击亮部采样白点 · 右键取消",
                "base": "点击空白片基/片头采样片基色 · 右键取消",
            }
            text = prompts.get(self._pick_mode, "点击画面取样 · 右键取消")
            font = QFont("Microsoft YaHei UI", 9)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            bw = 264.0
            self._draw_badge(
                painter,
                (self.width() - bw) * 0.5,
                14.0,
                text,
                accent="#E59A3D",
                w=bw,
                border_alpha=180,
            )

    def _paint_compare_split(self, painter: QPainter, rect: QRectF) -> None:
        assert self._primary_pm is not None and self._compare_pm is not None
        sx = self._split_x_screen(rect)
        painter.save()
        painter.setClipRect(QRectF(rect.left(), rect.top(), max(0.0, sx - rect.left()), rect.height()))
        painter.drawPixmap(rect, self._primary_pm, QRectF(self._primary_pm.rect()))
        painter.restore()

        painter.save()
        painter.setClipRect(QRectF(sx, rect.top(), max(0.0, rect.right() - sx), rect.height()))
        painter.drawPixmap(rect, self._compare_pm, QRectF(self._compare_pm.rect()))
        painter.restore()

        painter.setPen(QPen(QColor(0, 0, 0, 140), 3.0))
        painter.drawLine(QPointF(sx, rect.top()), QPointF(sx, rect.bottom()))
        painter.setPen(QPen(QColor("#E59A3D"), 1.5))
        painter.drawLine(QPointF(sx, rect.top()), QPointF(sx, rect.bottom()))

        cy = rect.center().y()
        painter.setPen(QPen(QColor("#E59A3D"), 1.5))
        painter.setBrush(QColor(18, 21, 28, 225))
        painter.drawEllipse(QRectF(sx - 12, cy - 12, 24, 24))
        painter.setPen(QPen(QColor("#F3F5F8"), 1.4))
        painter.drawLine(QPointF(sx - 5, cy), QPointF(sx - 2, cy - 3))
        painter.drawLine(QPointF(sx - 5, cy), QPointF(sx - 2, cy + 3))
        painter.drawLine(QPointF(sx + 5, cy), QPointF(sx + 2, cy - 3))
        painter.drawLine(QPointF(sx + 5, cy), QPointF(sx + 2, cy + 3))

        font = QFont("Microsoft YaHei UI", 8)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        self._draw_badge(painter, rect.left() + 10, rect.top() + 10, "原图")
        self._draw_badge(painter, rect.right() - 68, rect.top() + 10, "IR 除尘")

    def _paint_crop_regions(self, painter: QPainter, rect: QRectF) -> None:
        # Collect regions to display (including live draw preview)
        items: list[tuple[int, Quad, QColor, str | None, bool]] = []
        if self._half_enabled:
            for idx, (col, label) in enumerate(((_COLOR_HALF_1, "图 1"), (_COLOR_HALF_2, "图 2"))):
                q = self._half_quads[idx]
                if self._drag_kind == "draw" and self._drag_target_slot == idx:
                    p0 = self._screen_to_norm(self._drag_start_pt)
                    p1 = self._screen_to_norm(self._drag_curr_pt)
                    q = quad_from_rect((min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])))
                if q is not None:
                    items.append((idx, q, col, label, idx == self._active_half_idx))
        else:
            q = self._single_quad
            if self._drag_kind == "draw" and self._drag_target_slot == -1:
                p0 = self._screen_to_norm(self._drag_start_pt)
                p1 = self._screen_to_norm(self._drag_curr_pt)
                q = quad_from_rect((min(p0[0], p1[0]), min(p0[1], p1[1]), max(p0[0], p1[0]), max(p0[1], p1[1])))
            if q is not None:
                items.append((-1, q, _COLOR_SINGLE, None, True))

        if not items:
            return

        # Dim background outside union of all region polygons
        dim_path = QPainterPath()
        dim_path.addRect(rect)
        for _slot, quad, _col, _lbl, _act in items:
            poly_path = QPainterPath()
            poly_path.addPolygon(QPolygonF(self._quad_to_screen_pts(quad, rect)))
            poly_path.closeSubpath()
            dim_path = dim_path.subtracted(poly_path)
        painter.fillPath(dim_path, QColor(8, 10, 14, 150))

        font = QFont("Microsoft YaHei UI", 8)
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)

        # Draw inactive box first, active box on top
        for _slot, quad, col, label, is_active in sorted(items, key=lambda it: it[4]):
            pts = self._quad_to_screen_pts(quad, rect)
            poly = QPolygonF(pts)

            # Subtle internal guide grid (thirds in rect mode, halves in quad mode)
            guide_col = QColor(col.red(), col.green(), col.blue(), 68 if is_active else 38)
            painter.setPen(QPen(guide_col, 0.75, Qt.PenStyle.DashLine))
            divs = (0.5,) if self._free_corners else (1.0 / 3.0, 2.0 / 3.0)
            for t in divs:
                p_top = pts[0] * (1.0 - t) + pts[1] * t
                p_bot = pts[3] * (1.0 - t) + pts[2] * t
                p_lft = pts[0] * (1.0 - t) + pts[3] * t
                p_rgt = pts[1] * (1.0 - t) + pts[2] * t
                painter.drawLine(p_top, p_bot)
                painter.drawLine(p_lft, p_rgt)

            # Crisp border outline
            painter.setPen(QPen(col, 2.0 if is_active else 1.4))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolygon(poly)

            # Handles: circular knobs for free corners, L-brackets + edge grips for rects
            if self._free_corners:
                for sp in pts:
                    painter.setPen(QPen(col, 2.0))
                    painter.setBrush(QColor("#11141B"))
                    painter.drawEllipse(sp, 5.5, 5.5)
            else:
                # Corner L-brackets
                b_w = abs(pts[1].x() - pts[0].x())
                b_h = abs(pts[3].y() - pts[0].y())
                arm = min(13.0, b_w * 0.22, b_h * 0.22)
                bright = col.lighter(118) if is_active else col
                painter.setPen(QPen(bright, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
                for i in range(4):
                    p_cur = pts[i]
                    p_prev = pts[(i - 1) % 4]
                    p_next = pts[(i + 1) % 4]
                    for nb in (p_prev, p_next):
                        vx, vy = nb.x() - p_cur.x(), nb.y() - p_cur.y()
                        dist = math.hypot(vx, vy)
                        if dist > 1.0:
                            painter.drawLine(p_cur, QPointF(p_cur.x() + vx / dist * arm, p_cur.y() + vy / dist * arm))

                # Subtle mid-edge grab bars (afford edge-resizing visually)
                bar_half = min(8.0, b_w * 0.12, b_h * 0.12)
                if bar_half >= 3.0:
                    painter.setPen(QPen(bright, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                    for ei in range(4):
                        a, b = pts[ei], pts[(ei + 1) % 4]
                        mid = QPointF(0.5 * (a.x() + b.x()), 0.5 * (a.y() + b.y()))
                        vx, vy = b.x() - a.x(), b.y() - a.y()
                        dist = math.hypot(vx, vy)
                        if dist > 1.0:
                            ux, uy = vx / dist * bar_half, vy / dist * bar_half
                            painter.drawLine(QPointF(mid.x() - ux, mid.y() - uy), QPointF(mid.x() + ux, mid.y() + uy))

            if label:
                self._draw_badge(
                    painter,
                    pts[0].x() + 8,
                    pts[0].y() + 8,
                    label,
                    accent=col.name(),
                    w=42,
                    border_alpha=150 if is_active else 50,
                )

    @staticmethod
    def _draw_badge(
        painter: QPainter,
        x: float,
        y: float,
        text: str,
        *,
        accent: str = "#E8ECF2",
        w: float = 58.0,
        border_alpha: int = 38,
    ) -> None:
        r = QRectF(x, y, w, 22)
        c = QColor(accent)
        c.setAlpha(border_alpha)
        painter.setPen(QPen(c, 1.0))
        painter.setBrush(QColor(15, 18, 24, 210))
        painter.drawRoundedRect(r, 5, 5)
        painter.setPen(QColor(accent))
        painter.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
