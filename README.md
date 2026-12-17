# FS7200 Studio

[English](README.en.md) | **简体中文**

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](LICENSE)
[![Release](https://img.shields.io/badge/version-v0.1.0-amber.svg)](CHANGELOG.md)
[![Platform](https://img.shields.io/badge/platform-Windows%20x64%20%7C%20Python%203.11%2B-lightgrey.svg)](#快速上手windows-便携版)

面向 **Uniscan FS7200 ICE**（`07b3:0c3f`，Genesys GL845）及兼容 Plustek OpticFilm 系列底片扫描仪的开源桌面暗房扫描工作台。

无需安装老旧原厂 QuickScan 驱动、无需关闭 Windows 安全启动 / 驱动签名强制，即可在 Windows 10 / 11 上直接驱动扫描仪，提供 **900–7200 dpi 扫描、硬件红外自动除尘（ICE）、IT8.7/1-1993 色卡校色、16-bit Linear DNG（RAW）导出、半格底片双框拆分与 60fps 实时暗房调色**。

![FS7200 Studio 主界面](docs/screenshot_main.png)

---

## 核心特性

- **零原厂驱动 / Windows 10 & 11 开箱直连**
  - 同时支持微软系统内置 WHQL 签名 **WinUSB**（经 `pyusb` + `libusb-1.0`）与传统 **`usbscan.sys`** 双通路；
  - 随包提供 [`driver/安装扫描仪驱动.bat`](driver/%E5%AE%89%E8%A3%85%E6%89%AB%E6%8F%8F%E4%BB%AA%E9%A9%B1%E5%8A%A8.bat)（调用 Windows SetupAPI 绑定 `%SystemRoot%\INF\winusb.inf`），无需未签名 INF、无需重启、无需关闭 Secure Boot；
  - 内置 PnP 设备状态诊断（精确区分未装驱动代码 28 / 已禁用代码 22 / 端口占用）与 GL845 扫描中途安全中止。
- **硬件红外（ICE）自动除尘修复**
  - 利用扫描仪红外通道精确定位灰尘与划痕，16-bit 分块修复（支持黑白银盐保护）；
  - 画布支持原图、IR 除尘后、分屏对比窗帘、尘埃掩膜、红外通道五种视图实时切换。
- **专业级输出格式**
  - **DNG (RAW)**：16-bit LinearRaw DNG（兼容 Adobe Camera Raw / Photoshop / Lightroom），可选写入 IT8 D50 `ForwardMatrix1`；
  - **TIFF 48-bit / HDRi 64-bit**（含红外第四通道，可用于 SilverFast HDR / VueScan 二次处理）；
  - **成品 PNG / 成品 JPG**（60–100% 质量可调，支持嵌入 ICC，与预览 100% 所见即所得）；
  - 所有暗房曝光/调色仅作用于成品 PNG/JPG，**严格不污染 DNG / 48-bit TIFF / HDRi 原始线性数据**。
- **IT8.7/1-1993 色卡色彩校准**
  - 集成 ArgyllCMS 3.5.0（`scanin` / `colprof` / `profcheck` / `icclu`），支持自动识别及手动四角定位；
  - 输出标准 ICC v2 配置文件、CIEDE2000 校验报告、33³ float32 3D LUT 实时预览，并同步写入 DNG 色彩矩阵。
- **高效裁切、几何校正与半格底片工作流**
  - 自动去白边/黑框裁切、90° 旋转、水平/垂直翻转、`-15°..+15°` 细微拉直、自由四角透视校正；
  - **半格底片模式**：支持自动拆分与手动双框独立微调（`图 1` / `图 2`），一次扫描按框精确导出两张成品；
  - 常驻「扫描默认镜像翻转」开关，偏好自动持久化。
- **常驻右侧实时暗房调色台（60fps 丝滑交互）**
  - 常驻 RGB + 亮度直方图（半格模式下自动排除中间黑缝），支持直接拖拽黑点 / 白点三角，**黑点支持拖至负值（`-25.0%..+45.0%`）提亮死黑暗部**，双击三角重置；
  - 片头自动识别与片基取样（支持吸管手动点选）；
  - 曝光（`-3.00..+3.00 EV`）、高光、阴影、自定义白平衡（色温 / 色调 / 灰点吸管）、黑点 / 白点（含吸管与自动色阶）；
  - 融合 16-bit LUT + 1024px 交互代理 + 停止拖拽自动回切全分辨率渲染，3600 dpi 大图拖动依然流畅。
- **画质与稳定性修正**
  - 相位锁定暗场校准切片，消除裁切区域扫描时大面积纯色天空出现水平条纹的问题；
  - 7200 dpi GL845 CCD 奇偶列错位（stagger）相位修正，消除水平边缘 8 行锯齿。

---

## 支持的硬件

| 型号 | USB VID:PID | ASIC | 状态 |
| :--- | :---: | :---: | :--- |
| **Uniscan FS7200 ICE** | `07b3:0c3f` | GL845 | **实机开发验证**（WinUSB / usbscan、900–7200 dpi、IR、IT8、ME） |
| Plustek OpticFilm 7600i v2 / 8200i / 8100 / 8200i SE / 8300i SE 等 | `07b3:*` | GL845 / GL128 / GL843 | 继承自 [`jboneng/pyopticfilm`](https://github.com/jboneng/pyopticfilm) 底层驱动支持 |

> 说明：本软件主要围绕 **Uniscan FS7200 ICE (`07b3:0c3f`)** 进行实机联调与界面打磨；其它 OpticFilm 型号由底层 `pyopticfilm` 提供协议支持，未全部逐台实测。

---

## 快速上手（Windows 便携版）

适合所有 Windows 10 / 11（64 位）用户，**无需安装 Python**，纯绿色免安装：

1. 前往本仓库 [Releases](https://github.com/Morugana-Alt/FS7200-Studio/releases) 页面下载 `FS7200-Studio-v0.1.0-win64-portable.zip` 并解压到任意英文或中文目录。
2. **首次连接扫描仪配置驱动（约 10 秒）**：
   - 打开扫描仪电源并连接 USB；
   - 若系统设备管理器显示未知设备，或软件提示「驱动未安装（代码 28）」，双击目录内的 `driver\安装扫描仪驱动.bat`，在管理员权限弹窗中点「是」；
   - 脚本将在约 2 秒内自动为 `07b3:0c3f` 绑定微软内置 WHQL 签名 WinUSB 驱动（无需联网、无需重启、无需关闭安全启动）。
3. 双击 `FS7200 Studio.exe` 启动，左上角显示绿色「已连接」即可开始预扫与扫描。

便携版所有校准缓存、偏好设置、ICC 配置文件与默认导出图片均保存在程序同级 `data/` 与 `scans/` 目录下，不向系统盘写入用户配置。

---

## 从源码运行

需要 **Python 3.11+**（已在 Python 3.11–3.15 验证）：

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
# 或：python -m studio
```

### 可选：配置 IT8.7/1-1993 校色引擎（ArgyllCMS）

便携版已内置 ArgyllCMS 3.5.0；源码运行如需使用 IT8 色卡校准，请从 [argyllcms.com](https://www.argyllcms.com/) 下载 ArgyllCMS，解压到以下任一位置即可自动识别：

- 仓库内 `./tools/argyll/`（需包含 `bin/scanin(.exe)`、`colprof`、`profcheck`、`icclu` 与 `ref/it8.cht`）
- 或通过环境变量 `FS7200_ARGYLL_DIR` / `ARGYLL_DIR` 指定目录，或将其 `bin/` 加入系统 `PATH`。

### 自定义运行目录（可选环境变量）

源码运行时默认将数据写入仓库下的 `./data/` 与 `./scans/`，可通过以下环境变量覆盖：

- `FS7200_DATA_DIR` / `PYOPTICFILM_CACHE_DIR`：校准缓存与偏好目录
- `FS7200_PROFILES_DIR`：IT8 生成的 ICC 配置目录
- `FS7200_EXPORT_DIR`：默认导出目录
- `FS7200_ARGYLL_DIR`：ArgyllCMS 目录

---

## 本地构建 Windows 便携版

```powershell
pip install -e ".[dev]"
.\build_portable.ps1
# 若本机未放置 ArgyllCMS，可追加 -AllowNoArgyll 跳过内置 IT8 工具
```

构建产物会自动生成在 `dist\FS7200_Studio_Portable\` 与 `release\FS7200-Studio-v0.1.0-win64-portable.zip`（附 `SHA256SUMS.txt`）。

---

## 运行测试

```bash
python -m unittest discover -s tests -v
```

---

## 开源协议与致谢

- 本项目采用 **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)** 开源，详见 [LICENSE](LICENSE)。
- 底层扫描仪 USB 协议与 ASIC 驱动基于 [`jboneng/pyopticfilm`](https://github.com/jboneng/pyopticfilm)（`GPL-3.0-or-later`）及 [SANE `genesys`](https://gitlab.com/sane-project/backends)（`GPL-2.0-or-later`），完整版权与修改说明见 [NOTICE](NOTICE)。
- 便携版打包的第三方开源组件（包括 **ArgyllCMS 3.5.0 · GNU AGPL-3.0**、PyQt6、libusb、OpenCV、NumPy、Pillow、tifffile）许可与源码获取地址详见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
