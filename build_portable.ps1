# SPDX-License-Identifier: GPL-3.0-or-later
# Build portable FS7200 Studio (Windows x64, self-contained, zero Python required).
param(
    [string]$Version = "",
    [string]$PythonExe = "",
    [string]$ArgyllDir = "",
    [string]$OutDir = "",
    [string]$ReleaseDir = "",
    [switch]$AllowNoArgyll
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
if (-not $PythonExe) {
    $venvPy = Join-Path $Root ".venv\Scripts\python.exe"
    if (Test-Path $venvPy) {
        $PythonExe = $venvPy
    } else {
        $PythonExe = "python"
    }
}

if (-not $Version) {
    $Version = (& $PythonExe -c "import re, pathlib; m = re.search(r'__version__\s*=\s*""([^""]+)""', pathlib.Path(r'$Root\studio\__init__.py').read_text(encoding='utf-8')); print(m.group(1) if m else '0.1.0')").Trim()
}

if (-not $OutDir) {
    $OutDir = Join-Path $Root "dist\FS7200_Studio_Portable"
}
if (-not $ReleaseDir) {
    $ReleaseDir = Join-Path $Root "release"
}

$BuildRoot = Join-Path $Root "build\portable"
$StageRoot = Join-Path $BuildRoot "stage"
$StageDir = Join-Path $StageRoot "FS7200_Studio_Portable"
$WorkDir = Join-Path $BuildRoot "work"
$TempDir = Join-Path $BuildRoot "temp"
$CfgDir = Join-Path $BuildRoot "pyinstaller_cfg"

$env:TEMP = $TempDir
$env:TMP = $TempDir
$env:PYINSTALLER_CONFIG_DIR = $CfgDir
if ($ArgyllDir) {
    $env:ARGYLL_DIR = $ArgyllDir
}
$env:FS7200_REQUIRE_ARGYLL = if ($AllowNoArgyll) { "0" } else { "1" }

New-Item -ItemType Directory -Force -Path $TempDir, $CfgDir, $WorkDir, $StageRoot, $ReleaseDir | Out-Null

& $PythonExe -m PyInstaller `
    --noconfirm --clean `
    --workpath $WorkDir `
    --distpath $StageRoot `
    (Join-Path $Root "fs7200_studio.spec")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

Copy-Item (Join-Path $Root "PORTABLE_README.txt") (Join-Path $StageDir "使用说明.txt") -Force
foreach ($docFile in @("LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.md")) {
    $srcDoc = Join-Path $Root $docFile
    if (Test-Path $srcDoc) {
        Copy-Item $srcDoc (Join-Path $StageDir $docFile) -Force
    }
}

$DriverOut = Join-Path $StageDir "driver"
New-Item -ItemType Directory -Force -Path $DriverOut | Out-Null
Copy-Item (Join-Path $Root "driver\install_winusb.ps1") (Join-Path $DriverOut "install_winusb.ps1") -Force
Copy-Item (Join-Path $Root "driver\安装扫描仪驱动.bat") (Join-Path $DriverOut "安装扫描仪驱动.bat") -Force

# Sync staged bundle into OutDir without removing OutDir itself (avoids WinError 32
# when Explorer is open in OutDir) and preserve existing portable user data/scans.
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
& robocopy $StageDir $OutDir /MIR /XD (Join-Path $OutDir "data") (Join-Path $OutDir "scans") /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "robocopy sync failed with exit code $LASTEXITCODE"
}

$ZipName = "FS7200-Studio-v$Version-win64-portable.zip"
$ZipPath = Join-Path $ReleaseDir $ZipName
if (Test-Path $ZipPath) {
    Remove-Item $ZipPath -Force
}
Compress-Archive -Path $StageDir -DestinationPath $ZipPath -CompressionLevel Optimal

$Hash = (Get-FileHash -Algorithm SHA256 -Path $ZipPath).Hash.ToLowerInvariant()
$ShaPath = Join-Path $ReleaseDir "SHA256SUMS.txt"
Set-Content -Path $ShaPath -Value "$Hash  $ZipName" -Encoding ascii

Write-Host "Portable build ready at: $OutDir\FS7200 Studio.exe"
Write-Host "Release ZIP archive at:  $ZipPath"
Write-Host "SHA256 checksum at:      $ShaPath ($Hash)"
