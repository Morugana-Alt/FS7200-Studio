# Third-Party Open-Source Licenses

FS7200 Studio is licensed under the **GNU General Public License v3.0 or later**
(`GPL-3.0-or-later`; see `LICENSE`).

Both source and portable Windows releases incorporate or invoke the following
open-source projects:

| Component | Purpose | License | Upstream / Source |
| :--- | :--- | :--- | :--- |
| **pyopticfilm** | Genesys ASIC USB film scanner driver (`src/pyopticfilm/`) | GPL-3.0-or-later | https://github.com/jboneng/pyopticfilm |
| **SANE (`genesys`)** | Derived ASIC register tables and motor/sensor profiles | GPL-2.0-or-later | https://gitlab.com/sane-project/backends |
| **ArgyllCMS 3.5.0** *(bundled in portable release)* | External CLI tools (`scanin`, `colprof`, `profcheck`, `icclu`) & chart templates (`it8.cht`, `it8Wolf.cht`) invoked via subprocess for IT8.7/1-1993 ICC calibration | GNU AGPL-3.0 | https://www.argyllcms.com/ |
| **PyQt6 / Qt 6** | Desktop GUI framework | GPL-3.0 / LGPL-3.0 | https://www.riverbankcomputing.com/software/pyqt/ |
| **PyUSB** | Python USB access layer | BSD-3-Clause | https://github.com/pyusb/pyusb |
| **libusb / libusb-package** | Cross-platform USB library (`libusb-1.0.dll` in Windows bundle) | LGPL-2.1-or-later / MIT | https://libusb.info/ · https://github.com/pyocd/libusb-package |
| **NumPy** | Array computation & 16-bit image processing | BSD-3-Clause | https://numpy.org/ |
| **OpenCV (`opencv-python-headless`)** | IR dust inpainting, perspective warp, image resizing | Apache-2.0 | https://opencv.org/ |
| **Pillow** | PNG / JPG encoding and ICC profile embedding | MIT-CMU (HPND) | https://python-pillow.org/ |
| **tifffile** | 48-bit TIFF, 64-bit HDRi TIFF, and Linear DNG writing/reading | BSD-3-Clause | https://github.com/cgohlke/tifffile |

## ArgyllCMS Distribution Notice (Portable Releases)

Windows portable releases bundle unmodified official ArgyllCMS 3.5.0 command-line
executables (`scanin.exe`, `colprof.exe`, `profcheck.exe`, `icclu.exe`) together
with ArgyllCMS's verbatim GNU AGPL v3.0 license file (`_internal/argyll/License.txt`).
FS7200 Studio invokes these binaries strictly as separate child processes via
standard CLI arguments and I/O (an aggregate distribution).

Complete corresponding source code for ArgyllCMS 3.5.0 (`Argyll_V3.5.0_src.zip`) is
publicly available from the official ArgyllCMS website:

- https://www.argyllcms.com/downloadsrc.html

## Windows USB Driver Script (`driver/install_winusb.ps1`)

The bundled driver helper does **not** redistribute any proprietary or unsigned third-party
driver binaries. It calls documented Windows SetupAPI functions to bind the connected
`USB\VID_07B3&PID_0C3F` scanner to Microsoft's built-in WHQL-signed inbox driver
`%SystemRoot%\INF\winusb.inf` (`winusb.sys`) already present on Windows 10 / 11.
