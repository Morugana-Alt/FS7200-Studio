# Changelog

All notable changes to **FS7200 Studio** will be documented in this file.

## [0.1.0] - 2026-12-17

Initial public release of **FS7200 Studio** for Uniscan FS7200 ICE (`07b3:0c3f`, GL845) and compatible Plustek OpticFilm scanners.

### Added
- **Uniscan FS7200 ICE (`07b3:0c3f`) support** built on top of `pyopticfilm` (`v1.3.12` base).
- **Dual Windows USB transport (`WinUSB` + `usbscan.sys`)** and offline one-click WHQL-signed inbox WinUSB binding script (`driver/安装扫描仪驱动.bat` + `driver/install_winusb.ps1`), plus Windows PnP Code 28 / Code 22 diagnostics.
- **Hardware ICE infrared automatic dust removal** (16-bit tiled Telea inpainting, B&W silver film protection, 5 canvas view modes including split curtain compare).
- **IT8.7/1-1993 ICC calibration** via ArgyllCMS 3.5.0 (`scanin`, `colprof`, `profcheck`, `icclu`) with 33³ float32 3D LUT preview, CIEDE2000 audit report, ICC embedding, and D50 Linear DNG `ForwardMatrix1`.
- **Multi-format export**: Adobe-compatible 16-bit LinearRaw DNG (RAW), 48-bit linear TIFF, 64-bit HDRi TIFF (with IR plane), finished PNG, and finished JPG (60–100% quality).
- **Geometry & half-frame workflow**: 3-pass auto-crop, 90° rotate, H/V flip, straighten (`-15°..+15°`), free 4-corner perspective quad, persistent default auto-mirror toggle, and dual independent half-frame boxes exported as separate images.
- **60fps persistent right darkroom panel**: live RGB + Luma histogram (gutter-free in half-frame mode), film leader auto-detection & film-base sampling, Exposure / Highlights / Shadows, Custom White Balance + neutral eyedropper, bipolar Black Point (`-25.0%..+45.0%`) & White Point (`55.0%..100.0%`), fused 16-bit LUT + 1024px interactive drag proxy, and strict RAW export isolation.
- **Self-contained Windows x64 portable build** (`FS7200 Studio.exe`, zero Python required, bundled ArgyllCMS 3.5.0 + WinUSB driver helper + full license disclosures).

### Fixed
- **GL845 safe mid-scan cancel**: cleanly halts carriage & ASIC capture on user cancel.
- **Cropped high-DPI horizontal banding**: phase-locked 24-px dark sub-window slicing in host shading calibration.
- **7200 dpi horizontal-edge zipper/sawtooth**: aligned GL845 `Model8200i` CCD stagger parity to physical sensor column (`stagger_follows_sensor_column = True`).
- **Large JPG write failures**: disabled Pillow `optimize=True` overflow path on high-megapixel scans.
- **Half-frame export & WYSIWYG parity**: preserved independent dual crop boxes and ensured PNG/JPG exports match preview grading bit-for-bit.
