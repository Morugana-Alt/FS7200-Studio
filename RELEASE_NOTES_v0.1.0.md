# FS7200 Studio v0.1.0 (Initial Public Release)

首个公开预览版 **FS7200 Studio v0.1.0**，面向 **Uniscan FS7200 ICE (`07b3:0c3f`, GL845)** 及兼容 Plustek OpticFilm 系列底片扫描仪的开源桌面暗房扫描工作台。

## 下载与快速使用（Windows 64 位免安装）

- 下载附件 **`FS7200-Studio-v0.1.0-win64-portable.zip`** 并完整解压（无需安装 Python）。
- 首次连接扫描仪若提示「驱动未安装（代码 28）」，双击目录内的 `driver\安装扫描仪驱动.bat` 绑定微软自带 WHQL 签名 WinUSB 驱动（无需联网、无需关闭 Secure Boot、无需重启）。
- 双击 `FS7200 Studio.exe` 即可开始预扫与扫描。

## 主要功能

- **零原厂驱动直连**：支持微软内置 WinUSB 与原厂 `usbscan.sys` 双通路，内置设备状态诊断（代码 28 / 代码 22）及扫描中途安全中止。
- **硬件红外自动除尘（ICE）**：16-bit 分块修复、银盐黑白保护、原图 / 除尘后 / 分屏对比 / 掩膜 / 红外通道五视图。
- **IT8.7/1-1993 色卡校色**：内置 ArgyllCMS 3.5.0，支持自动 / 四角定位生成 ICC v2、CIEDE2000 校验与 33³ 3D LUT 实时预览。
- **全格式导出**：Adobe 兼容 16-bit Linear DNG (RAW)、48-bit TIFF、64-bit HDRi TIFF、成品 PNG / JPG（暗房调色仅作用于 PNG/JPG，严格不修改 RAW）。
- **裁切与半格底片工作流**：自动裁切、旋转/翻转/拉直/自由四角透视、扫描默认镜像翻转开关、半格底片双框独立调整并分别导出。
- **60fps 常驻右侧暗房调色**：实时 RGB 直方图、片头自动识别与片基取样、曝光/高光/阴影、自定义白平衡与灰点吸管、支持负值的黑点（`-25.0%..+45.0%`）与白点调节。

## 重要说明（v0.1.0 预览版透明度说明）

- **已实机验证**：Uniscan FS7200 ICE (`07b3:0c3f`) 本机 WinUSB 驱动一键绑定与直连、900/1800/3600/7200 dpi 扫描、硬件 IR 除尘、IT8.7/1-1993 校色、DNG/TIFF/HDRi/PNG/JPG 导出、半格双框导出、实时暗房调色与便携版无 Python 环境启动。
- **待更多实机样本复核**：
  - 7200 dpi CCD 奇偶列错位锯齿修复（已通过实拍样本数学/视觉复原与单元测试验证，建议更新后实扫 7200 dpi 复核）；
  - 裁切区域 3600 dpi 水平条纹修复及扫描中途取消（已通过真实校准数据与回归测试验证）；
  - 便携版与 WinUSB 脚本目前在单台 Windows 10 主机验证通过，欢迎在更多 Windows 10 / 11 机器反馈体验与 Issue。

## 完整性校验

请对照同版本附件 `SHA256SUMS.txt` 核对压缩包 SHA256。

## 开源致谢

基于 [`jboneng/pyopticfilm`](https://github.com/jboneng/pyopticfilm)（GPL-3.0-or-later）与 SANE `genesys`（GPL-2.0-or-later）；便携版内置未修改的 ArgyllCMS 3.5.0 命令行工具（AGPL-3.0）。完整开源声明见仓库内 `LICENSE`、`NOTICE` 与 `THIRD_PARTY_LICENSES.md`。
