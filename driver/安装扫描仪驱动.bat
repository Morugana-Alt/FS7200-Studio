@echo off
chcp 65001 >nul
setlocal
title FS7200 Studio - 安装扫描仪 WinUSB 驱动

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo 正在申请管理员权限以安装微软官方 WinUSB 扫描仪驱动...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

echo ============================================================
echo   Uniscan FS7200 ICE 扫描仪驱动安装 (微软官方内置 WinUSB)
echo   无需关闭驱动签名强制、无需重启、支持 Windows 10 / 11
echo ============================================================
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_winusb.ps1"
set RC=%errorlevel%
echo.
if %RC% equ 0 (
    echo 驱动安装成功！现在可以打开 FS7200 Studio 或点击左上角 ↻ 刷新连接。
) else (
    echo 安装未完成 (退出码: %RC%)，请确认扫描仪电源已打开且 USB 线已连接。
)
echo.
pause
exit /b %RC%
