# FS7200 Studio

**English** | [简体中文](README.md)

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Release](https://img.shields.io/badge/version-v0.1.0-amber.svg)](CHANGELOG.md)
[![Platform](https://img.shields.io/badge/platform-Windows%20x64%20%7C%20Python%203.11%2B-lightgrey.svg)](#quick-start-windows-portable)

An open-source darkroom desktop film scanning workstation built for the **Uniscan FS7200 ICE** (`07b3:0c3f`, Genesys GL845 ASIC) and compatible Plustek OpticFilm scanners.

Scan directly on Windows 10 / 11 **without legacy vendor QuickScan software, unsigned drivers, or disabling Secure Boot** — featuring **900–7200 dpi calibrated scanning, hardware ICE infrared dust removal, IT8.7/1-1993 ICC profiling, 16-bit Linear DNG RAW export, half-frame dual-box splitting, and 60fps interactive darkroom grading**.

![FS7200 Studio Main Interface](docs/screenshot_main.png)

---

## Key Features

- **Zero-QuickScan Windows 10 & 11 USB Support**
  - Dual transport: Microsoft's built-in WHQL-signed inbox **WinUSB** (via `pyusb` + `libusb-1.0`) and legacy Windows **`usbscan.sys`**;
  - Bundled one-click helper [`driver/安装扫描仪驱动.bat`](driver/%E5%AE%89%E8%A3%85%E6%89%AB%E6%8F%8F%E4%BB%AA%E9%A9%B1%E5%8A%A8.bat) binds `%SystemRoot%\INF\winusb.inf` via SetupAPI in ~2 seconds — offline, no reboot, Secure Boot intact;
  - Windows PnP diagnostics (distinguishing Code 28 driver missing, Code 22 disabled, busy port) and safe GL845 mid-scan cancellation.
- **Hardware ICE Infrared Dust & Scratch Removal**
  - Uses the scanner's infrared pass for 16-bit tiled Telea inpainting with silver B&W film protection;
  - Instant view switcher: Original, IR Cleaned, Split Curtain Compare, Dust Mask, and Infrared Channel.
- **Pro-Grade Export Formats**
  - **DNG (RAW)**: Adobe Camera Raw / Photoshop / Lightroom compatible 16-bit LinearRaw DNG with optional IT8 D50 `ForwardMatrix1`;
  - **48-bit Linear TIFF & 64-bit HDRi TIFF** (RGB + IR 4th channel);
  - **Finished PNG & JPG** (60–100% quality, optional ICC embedding, 100% WYSIWYG parity with preview);
  - Darkroom tone & grading adjustments apply strictly to PNG/JPG and **never alter RAW DNG / 48-bit TIFF / HDRi output**.
- **IT8.7/1-1993 Color Calibration**
  - Powered by ArgyllCMS 3.5.0 (`scanin`, `colprof`, `profcheck`, `icclu`) with auto-detection and manual 4-corner fiducial picking;
  - Generates standard ICC v2 profiles, CIEDE2000 accuracy reports, 33³ float32 3D LUT previews, and calibrated DNG matrices.
- **Auto-Crop, Geometry & Half-Frame Workflow**
  - 3-pass border auto-crop, 90° rotation, H/V flip, `-15°..+15°` straighten, and free 4-corner perspective correction;
  - **Half-Frame Mode**: auto-split plus independent dual crop boxes (`Frame 1` / `Frame 2`) exported cleanly as separate images;
  - Persistent default horizontal mirror toggle.
- **Persistent 60fps Darkroom Grading Panel**
  - Live RGB + Luma histogram (automatically excludes half-frame center gutter) with draggable Black/White Point triangles, **negative Black Point down to `-25.0%`** to lift crushed shadows, and double-click reset;
  - Film leader auto-detection and film-base eyedropper sampling;
  - Exposure (`-3.00..+3.00 EV`), Highlights, Shadows, Custom White Balance (Temp / Tint / Neutral Eyedropper), and Levels (BP `-25%..+45%` / WP `55%..100%` / Auto Levels);
  - Fused 16-bit LUT + 1024px interactive drag proxy with seamless full-resolution upgrade on release/zoom.
- **Image Quality Fixes**
  - Phase-locked 24-px host dark-shading slicing eliminates horizontal banding on cropped high-DPI sky areas;
  - GL845 7200 dpi CCD stagger sensor-column phase alignment eliminates 8-row horizontal-edge zipper/sawtooth artifacts.

---

## Supported Hardware

| Model | USB VID:PID | ASIC | Status |
| :--- | :---: | :---: | :--- |
| **Uniscan FS7200 ICE** | `07b3:0c3f` | GL845 | **Hardware tested** (WinUSB / usbscan, 900–7200 dpi, IR, IT8, ME) |
| Plustek OpticFilm 7600i v2 / 8200i / 8100 / 8200i SE / 8300i SE, etc. | `07b3:*` | GL845 / GL128 / GL843 | Inherited from upstream [`jboneng/pyopticfilm`](https://github.com/jboneng/pyopticfilm) |

---

## Quick Start (Windows Portable)

No Python installation required (Windows 10 / 11 x64):

1. Download `FS7200-Studio-v0.1.0-win64-portable.zip` from [Releases](https://github.com/Morugana-Alt/FS7200-Studio/releases) and extract it to any folder.
2. **First-time driver setup (~10 seconds)**:
   - Power on your Uniscan FS7200 ICE and plug in USB;
   - If the scanner shows Code 28 (no driver installed), double-click `driver\安装扫描仪驱动.bat` and accept the UAC prompt to bind Microsoft's built-in WHQL-signed WinUSB driver (offline, no reboot).
3. Launch `FS7200 Studio.exe` and start scanning. All runtime data (`data/` and `scans/`) stay strictly inside the portable folder.

---

## Running from Source

Requires **Python 3.11+**:

```bash
git clone https://github.com/Morugana-Alt/FS7200-Studio.git
cd FS7200-Studio

python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -e .
fs7200-studio
# or: python -m studio
```

### Optional: IT8.7/1-1993 Profiling Engine (ArgyllCMS)

The Windows portable bundle already includes ArgyllCMS 3.5.0. When running from source, download ArgyllCMS from [argyllcms.com](https://www.argyllcms.com/) and place it in `./tools/argyll/`, set `FS7200_ARGYLL_DIR` / `ARGYLL_DIR`, or add its `bin/` directory to `PATH`.

### Building the Windows Portable Bundle

```powershell
pip install -e ".[dev]"
.\build_portable.ps1
# Pass -AllowNoArgyll if ArgyllCMS is not staged locally
```

Outputs are generated in `dist\FS7200_Studio_Portable\` and `release\FS7200-Studio-v0.1.0-win64-portable.zip` (with `SHA256SUMS.txt`).

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## License & Attribution

- Licensed under **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** — see [LICENSE](LICENSE).
- Low-level Genesys ASIC scanner driver under `src/pyopticfilm/` is derived from [`jboneng/pyopticfilm`](https://github.com/jboneng/pyopticfilm) (`GPL-3.0-or-later`) and [SANE `genesys`](https://gitlab.com/sane-project/backends) (`GPL-2.0-or-later`); see [NOTICE](NOTICE).
- Third-party components bundled in portable releases (including **ArgyllCMS 3.5.0 · GNU AGPL-3.0**, PyQt6, libusb, OpenCV, NumPy, Pillow, tifffile) and corresponding source pointers are documented in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
