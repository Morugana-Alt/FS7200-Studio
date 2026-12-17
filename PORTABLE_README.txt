FS7200 Studio v0.1.0 便携版 (Windows 64位 · 免安装 · 无需 Python)
==================================================================

一、运行方式
1. 将整个 FS7200_Studio_Portable 文件夹解压/复制到任意目录或 U 盘（保持 FS7200 Studio.exe 与 _internal 文件夹在同一目录）。
2. 双击 FS7200 Studio.exe 即可直接运行，不需要安装 Python 或额外运行库。

二、扫描仪驱动与连接（新电脑约 10 秒配好）
- 本程序同时支持微软官方内置 WinUSB 驱动与原厂 usbscan.sys 驱动，不需要安装原厂 QuickScan 软件。
- 若在新电脑首次连接扫描仪，或软件提示「驱动未安装（代码 28）」：
  1. 先打开 Uniscan FS7200 ICE 电源并插好 USB 线；
  2. 双击本目录下的 driver\安装扫描仪驱动.bat（弹出权限提示点「是」）；
  3. 约 2 秒自动绑定 Windows 自带微软签名 WinUSB 驱动（无需关闭驱动签名强制、无需重启电脑、无需联网）；
  4. 回到 FS7200 Studio 点击左上角 ↻ 刷新连接即可开始扫描。

三、内置工具与数据目录（纯绿色，所有运行数据保存在程序目录内）
- driver\          一键绑定微软官方 WinUSB 扫描仪驱动脚本（离线可用）
- scans\           默认扫描输出目录（支持 DNG RAW / 48-bit TIFF / 64-bit HDRi / PNG / JPG）
- data\cache\      暗场/白场校准缓存 (calib_v2.json) 与界面偏好设置 (studio_prefs.json)
- data\profiles\   IT8.7/1-1993 色卡生成的 ICC 配置文件
- _internal\argyll\ 已内置 ArgyllCMS 3.5.0 色卡校准引擎 (scanin / colprof / profcheck / icclu)

四、开源协议与第三方声明
- 本软件基于 GNU GPL v3.0 或更高版本开源（详见同目录 LICENSE、NOTICE）。
- 便携版内置的第三方组件（含 pyopticfilm、SANE genesys、ArgyllCMS AGPLv3、PyQt6、libusb、OpenCV 等）许可与源码获取方式详见 THIRD_PARTY_LICENSES.md 与 _internal\argyll\License.txt。
