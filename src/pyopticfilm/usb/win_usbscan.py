# SPDX-License-Identifier: GPL-3.0-or-later
"""Native Windows ``usbscan.sys`` transport (no Zadig / WinUSB replacement needed).

Uses Windows built-in ``\\\\.\\UsbscanN`` IOCTLs for Genesys vendor control
transfers (``IOCTL_READ_REGISTERS`` / ``IOCTL_WRITE_REGISTERS``) and overlapped
``ReadFile`` / ``WriteFile`` for bulk image/AHB transfers.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import TYPE_CHECKING, Self

from pyopticfilm.exceptions import (
    DeviceNotFoundError,
    DriverBindingError,
    UnsupportedDeviceError,
    UsbError,
)
from pyopticfilm.logging import get_logger

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pyopticfilm.usb.device import UsbDeviceInfo

logger = get_logger(__name__)

# Windows usbscan.h IOCTLs (FILE_DEVICE_USB_SCAN=0x8000, METHOD_BUFFERED=0, FILE_ANY_ACCESS=0)
IOCTL_GET_VERSION = 0x80002000
IOCTL_CANCEL_IO = 0x80002004
IOCTL_WAIT_ON_DEVICE_EVENT = 0x80002008
IOCTL_READ_REGISTERS = 0x8000200C
IOCTL_WRITE_REGISTERS = 0x80002010
IOCTL_GET_DEVICE_DESCRIPTOR = 0x80002018
IOCTL_RESET_PIPE = 0x8000201C
IOCTL_GET_PIPE_CONFIGURATION = 0x80002028

PIPE_EVENT = 0
PIPE_READ_DATA = 1
PIPE_WRITE_DATA = 2
PIPE_ALL = 3

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000

ERROR_ACCESS_DENIED = 5
ERROR_SHARING_VIOLATION = 32
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

MAX_USBSCAN_PORTS = 16

# Windows cfgmgr32 constants for read-only PnP diagnostics
CR_SUCCESS = 0
CM_GETIDLIST_FILTER_PRESENT = 0x00000100
CM_LOCATE_DEVNODE_NORMAL = 0x00000000
DN_HAS_PROBLEM = 0x00000400
CM_PROB_DISABLED = 22
CM_PROB_FAILED_INSTALL = 28


class _IO_BLOCK(ctypes.Structure):
    _fields_ = [
        ("uOffset", ctypes.c_uint32),
        ("uLength", ctypes.c_uint32),
        ("pbyData", ctypes.c_void_p),
        ("uIndex", ctypes.c_uint32),
    ]


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", wintypes.HANDLE),
    ]


def _kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateEventW.restype = wintypes.HANDLE
    k32.ResetEvent.argtypes = [wintypes.HANDLE]
    k32.ResetEvent.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
    ]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
    ]
    k32.ReadFile.restype = wintypes.BOOL
    k32.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(_OVERLAPPED),
    ]
    k32.WriteFile.restype = wintypes.BOOL
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    k32.GetOverlappedResult.restype = wintypes.BOOL
    k32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(_OVERLAPPED)]
    k32.CancelIoEx.restype = wintypes.BOOL
    return k32


def list_usbscan_devices() -> list[tuple[UsbDeviceInfo, str]]:
    """Enumerate Plustek ``0x07B3`` scanners bound to Windows ``usbscan.sys``."""
    if sys.platform != "win32":
        return []

    from pyopticfilm.usb.device import VID_PLUSTEK, UsbDeviceInfo

    k32 = _kernel32()
    found: list[tuple[UsbDeviceInfo, str]] = []
    for idx in range(MAX_USBSCAN_PORTS):
        port = rf"\\.\Usbscan{idx}"
        h = k32.CreateFileW(
            port,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h == INVALID_HANDLE_VALUE:
            continue
        try:
            dd = (ctypes.c_uint16 * 4)()
            ret = wintypes.DWORD(0)
            ok = k32.DeviceIoControl(
                h,
                IOCTL_GET_DEVICE_DESCRIPTOR,
                None,
                0,
                dd,
                ctypes.sizeof(dd),
                ctypes.byref(ret),
                None,
            )
            if ok and ret.value >= 6:
                vid, pid, bcd = int(dd[0]), int(dd[1]), int(dd[2])
                if vid == VID_PLUSTEK:
                    info = UsbDeviceInfo(
                        vendor_id=vid,
                        product_id=pid,
                        bus=0,
                        address=idx,
                        bcd_device=bcd,
                    )
                    found.append((info, port))
        finally:
            k32.CloseHandle(h)
    return found


def diagnose_usbscan_problem() -> tuple[str, str] | None:
    """Read-only Windows PnP / usbscan diagnostic when no scanner is enumerated.

    Returns ``(short_title, detail_hint)`` if a Plustek/Uniscan ``07B3`` USB
    device is physically present but unavailable to ``usbscan.sys``, else ``None``.
    """
    if sys.platform != "win32":
        return None

    # 1. Check whether any \\.\UsbscanN port exists but is busy/locked by another app
    k32 = _kernel32()
    for idx in range(MAX_USBSCAN_PORTS):
        port = rf"\\.\Usbscan{idx}"
        h = k32.CreateFileW(
            port,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h != INVALID_HANDLE_VALUE:
            k32.CloseHandle(h)
        else:
            err = ctypes.get_last_error()
            if err in (ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION):
                return (
                    "扫描仪被其他程序占用",
                    "扫描仪端口正被其他程序占用（如 QuickScan / SilverFast / VueScan），请关闭它们后点击右上角 ↻ 刷新。",
                )

    # 2. Query Windows Configuration Manager (cfgmgr32.dll) for present VID_07B3 devnodes
    try:
        cfg = ctypes.WinDLL("cfgmgr32")
        cfg.CM_Get_Device_ID_List_SizeW.argtypes = [
            ctypes.POINTER(wintypes.ULONG),
            wintypes.LPCWSTR,
            wintypes.ULONG,
        ]
        cfg.CM_Get_Device_ID_List_SizeW.restype = wintypes.DWORD
        cfg.CM_Get_Device_ID_ListW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            wintypes.ULONG,
            wintypes.ULONG,
        ]
        cfg.CM_Get_Device_ID_ListW.restype = wintypes.DWORD
        cfg.CM_Locate_DevNodeW.argtypes = [
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPCWSTR,
            wintypes.ULONG,
        ]
        cfg.CM_Locate_DevNodeW.restype = wintypes.DWORD
        cfg.CM_Get_DevNode_Status.argtypes = [
            ctypes.POINTER(wintypes.ULONG),
            ctypes.POINTER(wintypes.ULONG),
            wintypes.DWORD,
            wintypes.ULONG,
        ]
        cfg.CM_Get_DevNode_Status.restype = wintypes.DWORD

        buf_len = wintypes.ULONG(0)
        if cfg.CM_Get_Device_ID_List_SizeW(ctypes.byref(buf_len), None, CM_GETIDLIST_FILTER_PRESENT) != CR_SUCCESS:
            return None
        if buf_len.value <= 1:
            return None
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if cfg.CM_Get_Device_ID_ListW(None, buf, buf_len.value, CM_GETIDLIST_FILTER_PRESENT) != CR_SUCCESS:
            return None

        raw_ids = ctypes.wstring_at(ctypes.addressof(buf), buf_len.value)
        for dev_id in raw_ids.split("\x00"):
            if not dev_id:
                break
            upper = dev_id.upper()
            if "VID_07B3" not in upper:
                continue
            devinst = wintypes.DWORD(0)
            if cfg.CM_Locate_DevNodeW(ctypes.byref(devinst), dev_id, CM_LOCATE_DEVNODE_NORMAL) != CR_SUCCESS:
                continue
            status = wintypes.ULONG(0)
            problem = wintypes.ULONG(0)
            if cfg.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), devinst, 0) != CR_SUCCESS:
                continue
            if (status.value & DN_HAS_PROBLEM) and problem.value == CM_PROB_DISABLED:
                return (
                    "设备管理器已禁用 (代码 22)",
                    "扫描仪在 Windows 设备管理器中被禁用（代码 22）：请右键设备 →「启用设备」，再点 ↻ 刷新。",
                )
            if (status.value & DN_HAS_PROBLEM) and problem.value == CM_PROB_FAILED_INSTALL:
                return (
                    "驱动未安装 (代码 28)",
                    "扫描仪尚未安装 Windows 驱动（代码 28）：请运行程序目录下 driver\\安装扫描仪驱动.bat 安装微软 WinUSB 驱动，完成后点 ↻ 刷新。",
                )
            if status.value & DN_HAS_PROBLEM:
                return (
                    f"设备状态异常 (代码 {problem.value})",
                    f"Windows 报告扫描仪异常（代码 {problem.value}）：请关闭扫描仪电源 5 秒后重启，再点 ↻ 刷新。",
                )
            return (
                "驱动未就绪 (WinUSB / usbscan)",
                "检测到扫描仪但未绑定可用驱动：请运行程序目录下 driver\\安装扫描仪驱动.bat 安装微软 WinUSB 驱动，或重启扫描仪后点 ↻ 刷新。",
            )
    except Exception as exc:  # noqa: BLE001
        logger.debug("cfgmgr32 diagnostic skipped: %s", exc)
    return None


class WinUsbScanHandle:
    """Opened ``\\\\.\\UsbscanN`` handle implementing ``UsbTransport``."""

    def __init__(self, info: UsbDeviceInfo, port: str) -> None:
        if not info.is_supported:
            raise UnsupportedDeviceError(f"Device {info.device_id} is not supported.")
        self.info = info
        self.port = port
        self._k32 = _kernel32()
        self._handle: int | None = None
        self._event: int | None = None
        self._orphaned_io: list[tuple[object, object, int]] = []
        self.timeout_ms = 5000

    @classmethod
    def open(cls, device_id: str | None = None) -> WinUsbScanHandle:
        entries = list_usbscan_devices()
        supported = [(info, port) for info, port in entries if info.is_supported]
        if device_id is not None:
            match = next(((i, p) for i, p in supported if i.device_id == device_id), None)
            if match is None:
                bad = next((i for i, _ in entries if i.device_id == device_id), None)
                if bad is not None:
                    return cls(bad, "")
                raise DeviceNotFoundError(f"No usbscan device with id {device_id!r}")
            info, port = match
        else:
            if not supported:
                raise DeviceNotFoundError("No supported Plustek usbscan.sys device found.")
            from pyopticfilm.usb.device import _pick_preferred_device

            chosen = _pick_preferred_device([i for i, _ in supported])
            port = next(p for i, p in supported if i.device_id == chosen.device_id)
            info = chosen

        handle = cls(info, port)
        handle._open()
        return handle

    def _open(self) -> None:
        h = self._k32.CreateFileW(
            self.port,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            None,
        )
        if h == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise DriverBindingError(
                f"CreateFileW({self.port}) failed (WinError {err}). Close QuickScan/other scanner apps."
            )
        ev = self._k32.CreateEventW(None, True, False, None)
        if not ev:
            err = ctypes.get_last_error()
            self._k32.CloseHandle(h)
            raise UsbError(f"CreateEventW failed (WinError {err})")
        self._handle = h
        self._event = ev
        logger.info("Opened Windows usbscan %s on %s", self.info.device_id, self.port)

    @property
    def is_open(self) -> bool:
        return self._handle is not None

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._k32.CancelIoEx(self._handle, None)
            except Exception:  # noqa: BLE001
                pass
            self._k32.CloseHandle(self._handle)
            self._handle = None
            logger.debug("Closed %s (%s)", self.info.device_id, self.port)
        if self._event is not None:
            self._k32.CloseHandle(self._event)
            self._event = None
        for _ovl, _buf, ev in self._orphaned_io:
            if ev:
                self._k32.CloseHandle(ev)
        self._orphaned_io.clear()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _ensure_open(self) -> tuple[int, int]:
        if self._handle is None or self._event is None:
            raise UsbError("Windows usbscan device is not open.")
        return self._handle, self._event

    def _wait_overlapped(
        self,
        h: int,
        ovl: _OVERLAPPED,
        timeout_ms: int,
        keepalive: object = None,
    ) -> int:
        wait_res = self._k32.WaitForSingleObject(ovl.hEvent, int(timeout_ms))
        if wait_res == WAIT_TIMEOUT:
            self._k32.CancelIoEx(h, ctypes.byref(ovl))
            # Bounded wait for cancelled IRP completion — never deadlock forever
            # in GetOverlappedResult(..., bWait=True) if the USB device wedged.
            cancel_wait = self._k32.WaitForSingleObject(ovl.hEvent, 2000)
            if cancel_wait == WAIT_OBJECT_0:
                transferred = wintypes.DWORD(0)
                self._k32.GetOverlappedResult(h, ctypes.byref(ovl), ctypes.byref(transferred), False)
            else:
                # Pin the OVERLAPPED, I/O buffer, and event until handle close,
                # and replace self._event so subsequent I/O cannot race with it.
                old_ev = ovl.hEvent
                self._orphaned_io.append((ovl, keepalive, int(old_ev)))
                if self._event == old_ev:
                    self._event = self._k32.CreateEventW(None, True, False, None)
            raise TimeoutError(f"usbscan I/O timed out after {timeout_ms} ms")
        if wait_res != WAIT_OBJECT_0:
            err = ctypes.get_last_error()
            raise UsbError(f"WaitForSingleObject failed (res={wait_res}, WinError {err})")
        transferred = wintypes.DWORD(0)
        if not self._k32.GetOverlappedResult(h, ctypes.byref(ovl), ctypes.byref(transferred), False):
            err = ctypes.get_last_error()
            raise UsbError(f"GetOverlappedResult failed (WinError {err})")
        return int(transferred.value)

    def _ioctl(
        self,
        code: int,
        in_buf: ctypes.Array | ctypes.Structure | None,
        out_buf: ctypes.Array | ctypes.Structure | None,
        timeout_ms: int,
    ) -> int:
        h, ev = self._ensure_open()
        self._k32.ResetEvent(ev)
        ovl = _OVERLAPPED(hEvent=ev)
        returned = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(
            h,
            code,
            ctypes.byref(in_buf) if in_buf is not None else None,
            ctypes.sizeof(in_buf) if in_buf is not None else 0,
            ctypes.byref(out_buf) if out_buf is not None else None,
            ctypes.sizeof(out_buf) if out_buf is not None else 0,
            ctypes.byref(returned),
            ctypes.byref(ovl),
        )
        if ok:
            return int(returned.value)
        err = ctypes.get_last_error()
        if err == ERROR_IO_PENDING:
            return self._wait_overlapped(h, ovl, timeout_ms, keepalive=(in_buf, out_buf))
        raise UsbError(f"DeviceIoControl(0x{code:08x}) failed (WinError {err})")

    def control_msg(
        self,
        request_type: int,
        request: int,
        value: int,
        index: int,
        data_or_length: int | Sequence[int] | bytes | bytearray,
        *,
        timeout_ms: int | None = None,
    ) -> bytes:
        timeout = self.timeout_ms if timeout_ms is None else int(timeout_ms)
        is_in = bool(request_type & 0x80)
        if is_in:
            if not isinstance(data_or_length, int):
                raise ValueError("IN control_msg expects integer length")
            length = int(data_or_length)
            out_buf = (ctypes.c_ubyte * length)()
            iob = _IO_BLOCK(
                uOffset=int(value) & 0xFFFF,
                uLength=length,
                pbyData=ctypes.addressof(out_buf),
                uIndex=int(index) & 0xFFFF,
            )
            try:
                got = self._ioctl(IOCTL_READ_REGISTERS, iob, out_buf, timeout)
            except TimeoutError as exc:
                raise UsbError(str(exc)) from exc
            return bytes(out_buf[:got])

        payload = bytes(data_or_length) if not isinstance(data_or_length, int) else b""
        in_buf = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        iob = _IO_BLOCK(
            uOffset=int(value) & 0xFFFF,
            uLength=len(payload),
            pbyData=ctypes.addressof(in_buf) if len(payload) else 0,
            uIndex=int(index) & 0xFFFF,
        )
        try:
            self._ioctl(IOCTL_WRITE_REGISTERS, iob, None, timeout)
        except TimeoutError as exc:
            raise UsbError(str(exc)) from exc
        return b""

    def bulk_read(self, size: int, *, timeout_ms: int | None = None) -> bytes:
        h, ev = self._ensure_open()
        timeout = self.timeout_ms if timeout_ms is None else int(timeout_ms)
        buf = (ctypes.c_ubyte * int(size))()
        self._k32.ResetEvent(ev)
        ovl = _OVERLAPPED(hEvent=ev)
        read_n = wintypes.DWORD(0)
        ok = self._k32.ReadFile(h, buf, int(size), ctypes.byref(read_n), ctypes.byref(ovl))
        if ok:
            return bytes(buf[: read_n.value])
        err = ctypes.get_last_error()
        if err == ERROR_IO_PENDING:
            try:
                got = self._wait_overlapped(h, ovl, timeout, keepalive=buf)
            except TimeoutError as exc:
                raise UsbError(str(exc)) from exc
            return bytes(buf[:got])
        raise UsbError(f"usbscan ReadFile({size}) failed (WinError {err})")

    def bulk_write(self, data: bytes | bytearray, *, timeout_ms: int | None = None) -> int:
        h, ev = self._ensure_open()
        timeout = self.timeout_ms if timeout_ms is None else int(timeout_ms)
        payload = bytes(data)
        buf = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        self._k32.ResetEvent(ev)
        ovl = _OVERLAPPED(hEvent=ev)
        written = wintypes.DWORD(0)
        ok = self._k32.WriteFile(h, buf, len(payload), ctypes.byref(written), ctypes.byref(ovl))
        if ok:
            return int(written.value)
        err = ctypes.get_last_error()
        if err == ERROR_IO_PENDING:
            try:
                return self._wait_overlapped(h, ovl, timeout, keepalive=buf)
            except TimeoutError as exc:
                raise UsbError(str(exc)) from exc
        raise UsbError(f"usbscan WriteFile({len(payload)}) failed (WinError {err})")

    def read_intr(self, timeout_ms: int | None = None) -> bytes:
        timeout = self.timeout_ms if timeout_ms is None else int(timeout_ms)
        out_buf = (ctypes.c_ubyte * 8)()
        try:
            got = self._ioctl(IOCTL_WAIT_ON_DEVICE_EVENT, None, out_buf, timeout)
        except TimeoutError:
            return b""
        return bytes(out_buf[:got])

    def clear_halt(self, *, endpoint: int | None = None) -> None:
        pipe = ctypes.c_uint32(PIPE_READ_DATA if endpoint is None else (PIPE_READ_DATA if endpoint & 0x80 else PIPE_WRITE_DATA))
        try:
            self._ioctl(IOCTL_RESET_PIPE, pipe, None, 2000)
        except Exception as exc:  # noqa: BLE001
            logger.debug("usbscan reset pipe failed: %s", exc)

    def abort_bulk_in(
        self,
        *,
        max_drain_bytes: int = 0xF000 * 4,
        chunk_size: int = 0xF000,
        drain_timeout_ms: int = 40,
    ) -> int:
        for pipe_id in (PIPE_READ_DATA, PIPE_WRITE_DATA):
            pipe = ctypes.c_uint32(pipe_id)
            try:
                self._ioctl(IOCTL_CANCEL_IO, pipe, None, 1000)
            except Exception as exc:  # noqa: BLE001
                logger.debug("usbscan pre-cancel pipe %d failed: %s", pipe_id, exc)
        drained = 0
        while drained < max_drain_bytes:
            try:
                data = self.bulk_read(min(chunk_size, max_drain_bytes - drained), timeout_ms=drain_timeout_ms)
            except UsbError:
                break
            if not data:
                break
            drained += len(data)
        for pipe_id in (PIPE_READ_DATA, PIPE_WRITE_DATA):
            pipe = ctypes.c_uint32(pipe_id)
            try:
                self._ioctl(IOCTL_CANCEL_IO, pipe, None, 1000)
                self._ioctl(IOCTL_RESET_PIPE, pipe, None, 1000)
            except Exception as exc:  # noqa: BLE001
                logger.debug("usbscan cancel/reset pipe %d failed: %s", pipe_id, exc)
        logger.info("usbscan abort_bulk_in drained=%d bytes", drained)
        return drained
