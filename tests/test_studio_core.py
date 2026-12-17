# SPDX-License-Identifier: GPL-3.0-or-later
"""Core unit tests for FS7200 Studio and patched pyopticfilm driver logic."""

from __future__ import annotations

import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from pyopticfilm.device.model_8200i import MODEL_8200I
from pyopticfilm.device.select import (
    MODEL_7600I_V2,
    MODEL_UNISCAN_FS7200_ICE,
    PID_UNISCAN_FS7200_ICE,
    model_for_device,
    model_is_scan_ready,
)
from pyopticfilm.scan.calibrate import _slice_host_dark
from pyopticfilm.scan.geometry import compute_geometry
from pyopticfilm.scan.pipeline import ImagePipeline
from pyopticfilm.usb import win_usbscan
from studio import __version__ as STUDIO_VERSION
from studio.auto_crop import quad_bounding_rect, quad_from_rect, remap_quad_to_rect
from studio.film_preview import (
    BLACK_POINT_MIN,
    ColorGrade,
    apply_color_grade_to_linear,
    apply_levels_to_linear_u16,
    linear_to_u16_index,
    wb_from_neutral_rgb,
)
from studio.paths import APP_DIR
from studio.raw_export import save_linear_dng, save_linear_tiff16


class TestUniscanDriverCore(unittest.TestCase):
    def test_uniscan_model_selection_and_scan_ready(self) -> None:
        model = model_for_device(PID_UNISCAN_FS7200_ICE, 0x0605)
        self.assertEqual(model.name, MODEL_UNISCAN_FS7200_ICE.name)
        self.assertTrue(model_is_scan_ready(model))

    def test_7200dpi_stagger_follows_sensor_column(self) -> None:
        for model in (MODEL_UNISCAN_FS7200_ICE, MODEL_7600I_V2, MODEL_8200I):
            self.assertTrue(model.stagger_follows_sensor_column)
            full_geo = compute_geometry(7200, model=model, area=None)
            self.assertEqual(full_geo.stagger_y, (4, 0))
            self.assertEqual(full_geo.stagger_phase % 2, full_geo.pixel_startx % 2)

            # Verify synthetic staggered image recovers a razor-sharp horizontal step
            w = 32
            h = 40
            small_geo = replace(full_geo, pixels=w, lines=h)
            raw = np.zeros((h + small_geo.num_staggered_lines, w, 3), dtype=np.uint16)
            step_row = 20
            # Hardware stagger: sensor-even columns lag by +4 rows relative to odd columns
            for col in range(w):
                sensor_col = small_geo.pixel_startx + col
                shift = 4 if (sensor_col % 2 == 0) else 0
                raw[step_row + shift :, col, :] = 50000
            out = ImagePipeline(model).apply_y_stagger(raw, small_geo)
            transitions = [int(np.argmax(out[:, c, 0] > 25000)) for c in range(w)]
            self.assertEqual(len(set(transitions)), 1)

    def test_phase_locked_host_dark_slicing(self) -> None:
        # 24-px col-0 readout burst must remain phase-locked to output col 0 on cropped scans
        full_len = 240
        burst = np.zeros(24, dtype=np.float32)
        burst[:4] = 80.0
        base_dc = 1200.0
        col_1d = base_dc + np.tile(burst, full_len // 24)
        full_dark = np.stack([col_1d, col_1d + 10.0, col_1d + 20.0], axis=1)
        idx = np.arange(11, 11 + 96, dtype=np.int64)  # off % 24 == 11 != 0
        sliced = _slice_host_dark(full_dark, idx, source_pixels=full_len)
        self.assertEqual(sliced.shape, (96, 3))
        # Output column 0..3 should keep the col-0 burst peak (~1280), not shifted by 11 px
        self.assertGreater(float(np.mean(sliced[:4, 0])), 1250.0)
        self.assertLess(float(np.mean(sliced[4:24, 0])), 1215.0)

    def test_windows_code_28_diagnostic_message(self) -> None:
        if os.name != "nt":
            self.assertIsNone(win_usbscan.diagnose_usbscan_problem())
            return

        import ctypes

        dev_str = "USB\\VID_07B3&PID_0C3F\\00000001\x00\x00"
        real_windll = ctypes.WinDLL

        class _FakeCfg:
            class _Fn:
                def __init__(self, impl):
                    self._impl = impl
                    self.argtypes = None
                    self.restype = None

                def __call__(self, *args):
                    return self._impl(*args)

            def __init__(self) -> None:
                self.CM_Get_Device_ID_List_SizeW = self._Fn(self._size)
                self.CM_Get_Device_ID_ListW = self._Fn(self._list)
                self.CM_Locate_DevNodeW = self._Fn(self._locate)
                self.CM_Get_DevNode_Status = self._Fn(self._status)

            @staticmethod
            def _size(buf_len_ptr, _filt, _flags):
                buf_len_ptr._obj.value = len(dev_str)
                return win_usbscan.CR_SUCCESS

            @staticmethod
            def _list(_filt, buf, _buf_len, _flags):
                buf.value = dev_str
                return win_usbscan.CR_SUCCESS

            @staticmethod
            def _locate(devinst_ptr, _dev_id, _flags):
                devinst_ptr._obj.value = 1
                return win_usbscan.CR_SUCCESS

            @staticmethod
            def _status(status_ptr, problem_ptr, _devinst, _flags):
                status_ptr._obj.value = win_usbscan.DN_HAS_PROBLEM
                problem_ptr._obj.value = win_usbscan.CM_PROB_FAILED_INSTALL
                return win_usbscan.CR_SUCCESS

        def _fake_windll(name: str, *args, **kwargs):
            if str(name).lower() == "cfgmgr32":
                return _FakeCfg()
            return real_windll(name, *args, **kwargs)

        with mock.patch.object(ctypes, "WinDLL", side_effect=_fake_windll):
            result = win_usbscan.diagnose_usbscan_problem()
        self.assertIsNotNone(result)
        title, detail = result  # type: ignore[misc]
        self.assertIn("28", title)
        self.assertIn("安装扫描仪驱动.bat", detail)


class TestStudioGradingAndExports(unittest.TestCase):
    def test_version_and_no_machine_specific_paths(self) -> None:
        self.assertEqual(STUDIO_VERSION, "0.1.0")
        self.assertTrue((APP_DIR / "studio" / "__init__.py").is_file())

    def test_negative_black_point_lifts_shadows_and_preserves_white(self) -> None:
        grad = np.linspace(0.0, 1.0, 64, dtype=np.float32).reshape(8, 8, 1)
        lin = np.repeat(grad, 3, axis=2)

        grade_neg = ColorGrade(black_point=-0.20, white_point=1.0)
        out_neg = apply_color_grade_to_linear(lin, grade_neg)
        self.assertGreater(int(out_neg[0, 0, 0]), 30)
        self.assertEqual(int(out_neg[-1, -1, 0]), 255)

        u16_idx = linear_to_u16_index(lin)
        out_fast = apply_levels_to_linear_u16(u16_idx, black_point=-0.20, white_point=1.0)
        np.testing.assert_array_equal(out_neg, out_fast)
        self.assertLessEqual(BLACK_POINT_MIN, -0.25)

    def test_wb_eyedropper_roundtrip(self) -> None:
        r, g, b = 0.45, 0.50, 0.62
        temp, tint = wb_from_neutral_rgb(r, g, b)
        grade = ColorGrade(wb_temp=temp, wb_tint=tint)
        patch = np.array([[[r, g, b]]], dtype=np.float32)
        out = apply_color_grade_to_linear(patch, grade).astype(np.float32)[0, 0]
        self.assertLess(float(np.max(out) - np.min(out)), 3.0)

    def test_half_frame_quad_remap(self) -> None:
        right_half = quad_from_rect((0.52, 0.05, 0.98, 0.95))
        rect = quad_bounding_rect(right_half)
        remapped = remap_quad_to_rect(right_half, rect)
        self.assertIsNotNone(remapped)
        assert remapped is not None
        self.assertAlmostEqual(remapped[0][0], 0.0, places=5)
        self.assertAlmostEqual(remapped[2][0], 1.0, places=5)

    def test_raw_exports_valid_files(self) -> None:
        rng = np.random.default_rng(42)
        rgb16 = rng.integers(0, 65535, size=(64, 96, 3), dtype=np.uint16)
        with tempfile.TemporaryDirectory() as td:
            dng_path = Path(td) / "test.dng"
            tif_path = Path(td) / "test.tif"
            save_linear_dng(rgb16, dng_path, dpi=900)
            save_linear_tiff16(rgb16, tif_path, dpi=900)
            self.assertTrue(dng_path.is_file() and dng_path.stat().st_size > 1000)
            self.assertTrue(tif_path.is_file() and tif_path.stat().st_size > 1000)


if __name__ == "__main__":
    unittest.main()
