# SPDX-License-Identifier: GPL-3.0-or-later
# Bind Uniscan FS7200 ICE (VID_07B3&PID_0C3F) to Microsoft's built-in
# WHQL-signed inbox winusb.inf (zero unsigned drivers, zero reboot, works
# with Secure Boot & Code Integrity Enforced on Windows 10 / 11 x64).
[CmdletBinding()]
param(
    [string]$HardwareIdFilter = "VID_07B3&PID_0C3F",
    [string]$FriendlyName = "Uniscan FS7200 ICE (WinUSB)",
    [string]$InterfaceGuid = "{9B3A7200-07B3-0C3F-8450-465337323030}"
)

$ErrorActionPreference = "Stop"

# Ensure Administrator privileges
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "请以管理员身份运行此驱动安装脚本。"
}

$csharp = @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class InboxWinUsbInstaller {
    public const uint DIGCF_PRESENT = 0x00000002;
    public const uint DIGCF_ALLCLASSES = 0x00000004;
    public const uint DI_ENUMSINGLEINF = 0x00010000;
    public const uint DI_QUIETINSTALL = 0x00800000;
    public const uint DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800;
    public const uint SPDIT_CLASSDRIVER = 0x00000001;
    public const uint SPDRP_CLASS = 0x00000007;
    public const uint SPDRP_CLASSGUID = 0x00000008;
    public const uint SPDRP_FRIENDLYNAME = 0x0000000C;
    public const uint SPDRP_SERVICE = 0x00000004;
    public const uint DICS_FLAG_GLOBAL = 0x00000001;
    public const uint DIREG_DEV = 0x00000001;
    public const uint KEY_SET_VALUE = 0x0002;
    public const uint KEY_QUERY_VALUE = 0x0001;
    public const uint REG_MULTI_SZ = 7;
    public const uint DIF_PROPERTYCHANGE = 0x00000012;
    public const uint DICS_PROPCHANGE = 0x00000003;
    public const uint DICS_DISABLE = 0x00000002;
    public const uint DICS_ENABLE = 0x00000001;
    public static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);

    [StructLayout(LayoutKind.Sequential, Pack = 8)]
    public struct SP_DEVINFO_DATA {
        public uint cbSize;
        public Guid ClassGuid;
        public uint DevInst;
        public IntPtr Reserved;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 8)]
    public struct SP_DEVINSTALL_PARAMS_W {
        public uint cbSize;
        public uint Flags;
        public uint FlagsEx;
        public IntPtr hwndParent;
        public IntPtr InstallMsgHandler;
        public IntPtr InstallMsgHandlerContext;
        public IntPtr FileQueue;
        public UIntPtr ClassInstallReserved;
        public uint Reserved;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string DriverPath;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 8)]
    public struct SP_DRVINFO_DATA_W {
        public uint cbSize;
        public uint DriverType;
        public UIntPtr Reserved;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string Description;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string MfgName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string ProviderName;
        public uint DriverDateLow;
        public uint DriverDateHigh;
        public ulong DriverVersion;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode, Pack = 8)]
    public struct SP_DRVINFO_DETAIL_DATA_W {
        public uint cbSize;
        public uint InfDateLow;
        public uint InfDateHigh;
        public uint CompatIDsOffset;
        public uint CompatIDsLength;
        public UIntPtr Reserved;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string SectionName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string InfFileName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)]
        public string DrvDescription;
        public char HardwareID;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 8)]
    public struct SP_CLASSINSTALL_HEADER {
        public uint cbSize;
        public uint InstallFunction;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 8)]
    public struct SP_PROPCHANGE_PARAMS {
        public SP_CLASSINSTALL_HEADER ClassInstallHeader;
        public uint StateChange;
        public uint Scope;
        public uint HwProfile;
    }

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr SetupDiGetClassDevsW(IntPtr ClassGuid, string Enumerator, IntPtr hwndParent, uint Flags);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern IntPtr SetupDiCreateDeviceInfoList(ref Guid ClassGuid, IntPtr hwndParent);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiOpenDeviceInfoW(IntPtr DeviceInfoSet, string DeviceInstanceId, IntPtr hwndParent, uint OpenFlags, ref SP_DEVINFO_DATA DeviceInfoData);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern bool SetupDiEnumDeviceInfo(IntPtr DeviceInfoSet, uint MemberIndex, ref SP_DEVINFO_DATA DeviceInfoData);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiGetDeviceInstanceIdW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, StringBuilder DeviceInstanceId, uint DeviceInstanceIdSize, out uint RequiredSize);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiSetDeviceRegistryPropertyW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, uint Property, byte[] PropertyBuffer, uint PropertyBufferSize);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiGetDeviceInstallParamsW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_DEVINSTALL_PARAMS_W DeviceInstallParams);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiSetDeviceInstallParamsW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_DEVINSTALL_PARAMS_W DeviceInstallParams);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern bool SetupDiBuildDriverInfoList(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, uint DriverType);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiEnumDriverInfoW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, uint DriverType, uint MemberIndex, ref SP_DRVINFO_DATA_W DriverInfoData);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiGetDriverInfoDetailW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_DRVINFO_DATA_W DriverInfoData, IntPtr DriverInfoDetailData, uint DriverInfoDetailDataSize, out uint RequiredSize);

    [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern bool SetupDiSetSelectedDriverW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_DRVINFO_DATA_W DriverInfoData);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern IntPtr SetupDiOpenDevRegKey(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, uint Scope, uint HwProfile, uint KeyType, uint samDesired);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern bool SetupDiSetClassInstallParamsW(IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_PROPCHANGE_PARAMS ClassInstallParams, uint ClassInstallParamsSize);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern bool SetupDiCallClassInstaller(uint InstallFunction, IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData);

    [DllImport("setupapi.dll", SetLastError = true)]
    public static extern bool SetupDiDestroyDeviceInfoList(IntPtr DeviceInfoSet);

    [DllImport("newdev.dll", SetLastError = true)]
    public static extern bool DiInstallDevice(IntPtr hwndParent, IntPtr DeviceInfoSet, ref SP_DEVINFO_DATA DeviceInfoData, ref SP_DRVINFO_DATA_W DriverInfoData, uint Flags, out bool NeedReboot);

    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern int RegSetValueExW(IntPtr hKey, string lpValueName, uint Reserved, uint dwType, byte[] lpData, uint cbData);

    [DllImport("advapi32.dll", SetLastError = true)]
    public static extern int RegCloseKey(IntPtr hKey);

    private static byte[] ToUnicodeNullTerminated(string s) {
        return Encoding.Unicode.GetBytes(s + "\0");
    }

    private static byte[] ToUnicodeMultiSz(string s) {
        return Encoding.Unicode.GetBytes(s + "\0\0");
    }

    public static List<string> FindMatchingInstances(string filterUpper) {
        var result = new List<string>();
        IntPtr h = SetupDiGetClassDevsW(IntPtr.Zero, "USB", IntPtr.Zero, DIGCF_PRESENT | DIGCF_ALLCLASSES);
        if (h == INVALID_HANDLE_VALUE) {
            throw new InvalidOperationException("SetupDiGetClassDevsW failed: " + Marshal.GetLastWin32Error());
        }
        try {
            var dev = new SP_DEVINFO_DATA { cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA)) };
            for (uint i = 0; SetupDiEnumDeviceInfo(h, i, ref dev); i++) {
                var sb = new StringBuilder(512);
                uint req;
                if (!SetupDiGetDeviceInstanceIdW(h, ref dev, sb, (uint)sb.Capacity, out req)) continue;
                string id = sb.ToString();
                if (id.ToUpperInvariant().Contains(filterUpper)) {
                    result.Add(id);
                }
            }
        } finally {
            SetupDiDestroyDeviceInfoList(h);
        }
        return result;
    }

    private static void SetClassToUsbDevice(string instanceId) {
        IntPtr h = SetupDiGetClassDevsW(IntPtr.Zero, "USB", IntPtr.Zero, DIGCF_PRESENT | DIGCF_ALLCLASSES);
        if (h == INVALID_HANDLE_VALUE) {
            throw new InvalidOperationException("SetupDiGetClassDevsW failed: " + Marshal.GetLastWin32Error());
        }
        try {
            var dev = new SP_DEVINFO_DATA { cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA)) };
            for (uint i = 0; SetupDiEnumDeviceInfo(h, i, ref dev); i++) {
                var sb = new StringBuilder(512);
                uint req;
                if (!SetupDiGetDeviceInstanceIdW(h, ref dev, sb, (uint)sb.Capacity, out req)) continue;
                if (!string.Equals(sb.ToString(), instanceId, StringComparison.OrdinalIgnoreCase)) continue;

                Guid usbGuid = new Guid("88BAE032-5A81-49f0-BC3D-A4FF138216D6");
                if (dev.ClassGuid != usbGuid) {
                    byte[] gBytes = ToUnicodeNullTerminated("{88BAE032-5A81-49f0-BC3D-A4FF138216D6}");
                    if (!SetupDiSetDeviceRegistryPropertyW(h, ref dev, SPDRP_CLASSGUID, gBytes, (uint)gBytes.Length)) {
                        throw new InvalidOperationException("SetClassGuid failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
                    }
                    byte[] cBytes = ToUnicodeNullTerminated("USBDevice");
                    SetupDiSetDeviceRegistryPropertyW(h, ref dev, SPDRP_CLASS, cBytes, (uint)cBytes.Length);
                }
                return;
            }
            throw new InvalidOperationException("Device disappeared: " + instanceId);
        } finally {
            SetupDiDestroyDeviceInfoList(h);
        }
    }

    private static void RestartDevice(IntPtr h, ref SP_DEVINFO_DATA dev) {
        foreach (uint state in new uint[] { DICS_DISABLE, DICS_ENABLE }) {
            var pc = new SP_PROPCHANGE_PARAMS {
                ClassInstallHeader = new SP_CLASSINSTALL_HEADER {
                    cbSize = (uint)Marshal.SizeOf(typeof(SP_CLASSINSTALL_HEADER)),
                    InstallFunction = DIF_PROPERTYCHANGE
                },
                StateChange = state,
                Scope = DICS_FLAG_GLOBAL,
                HwProfile = 0
            };
            if (SetupDiSetClassInstallParamsW(h, ref dev, ref pc, (uint)Marshal.SizeOf(typeof(SP_PROPCHANGE_PARAMS)))) {
                SetupDiCallClassInstaller(DIF_PROPERTYCHANGE, h, ref dev);
            }
        }
    }

    public static bool InstallWinUsbForInstance(string instanceId, string friendlyName, string interfaceGuid) {
        SetClassToUsbDevice(instanceId);

        Guid usbClass = new Guid("88BAE032-5A81-49f0-BC3D-A4FF138216D6");
        IntPtr h = SetupDiCreateDeviceInfoList(ref usbClass, IntPtr.Zero);
        if (h == INVALID_HANDLE_VALUE) {
            throw new InvalidOperationException("SetupDiCreateDeviceInfoList failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
        }
        try {
            var dev = new SP_DEVINFO_DATA { cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA)) };
            if (!SetupDiOpenDeviceInfoW(h, instanceId, IntPtr.Zero, 0, ref dev)) {
                throw new InvalidOperationException("SetupDiOpenDeviceInfoW failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }

            var ip = new SP_DEVINSTALL_PARAMS_W { cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINSTALL_PARAMS_W)) };
            if (!SetupDiGetDeviceInstallParamsW(h, ref dev, ref ip)) {
                throw new InvalidOperationException("GetInstallParams failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }
            ip.Flags |= DI_ENUMSINGLEINF | DI_QUIETINSTALL;
            ip.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS;
            ip.DriverPath = Environment.ExpandEnvironmentVariables(@"%SystemRoot%\INF\winusb.inf");
            if (!SetupDiSetDeviceInstallParamsW(h, ref dev, ref ip)) {
                throw new InvalidOperationException("SetInstallParams failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }
            if (!SetupDiBuildDriverInfoList(h, ref dev, SPDIT_CLASSDRIVER)) {
                throw new InvalidOperationException("BuildDriverInfoList failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }

            bool foundWinUsb = false;
            var chosen = new SP_DRVINFO_DATA_W { cbSize = (uint)Marshal.SizeOf(typeof(SP_DRVINFO_DATA_W)) };
            var drv = new SP_DRVINFO_DATA_W { cbSize = (uint)Marshal.SizeOf(typeof(SP_DRVINFO_DATA_W)) };
            for (uint j = 0; SetupDiEnumDriverInfoW(h, ref dev, SPDIT_CLASSDRIVER, j, ref drv); j++) {
                uint detSize = 4096;
                IntPtr detBuf = Marshal.AllocHGlobal((int)detSize);
                try {
                    Marshal.WriteInt32(detBuf, Marshal.SizeOf(typeof(SP_DRVINFO_DETAIL_DATA_W)));
                    uint detReq;
                    bool ok = SetupDiGetDriverInfoDetailW(h, ref dev, ref drv, detBuf, detSize, out detReq);
                    int err = Marshal.GetLastWin32Error();
                    if (ok || err == 122) {
                        var det = (SP_DRVINFO_DETAIL_DATA_W)Marshal.PtrToStructure(detBuf, typeof(SP_DRVINFO_DETAIL_DATA_W));
                        if (string.Equals(det.SectionName, "WINUSB.NT", StringComparison.OrdinalIgnoreCase) ||
                            string.Equals(det.SectionName, "WINUSB", StringComparison.OrdinalIgnoreCase)) {
                            chosen = drv;
                            foundWinUsb = true;
                            Console.WriteLine("Selected inbox driver: {0} ({1} -> {2})", drv.Description, det.InfFileName, det.SectionName);
                            break;
                        }
                    }
                } finally {
                    Marshal.FreeHGlobal(detBuf);
                }
            }
            if (!foundWinUsb) {
                throw new InvalidOperationException("Could not find WINUSB section in system winusb.inf");
            }

            if (!SetupDiSetSelectedDriverW(h, ref dev, ref chosen)) {
                throw new InvalidOperationException("SetSelectedDriver failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }

            bool needReboot = false;
            if (!DiInstallDevice(IntPtr.Zero, h, ref dev, ref chosen, 0, out needReboot)) {
                throw new InvalidOperationException("DiInstallDevice failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }

            if (!string.IsNullOrEmpty(friendlyName)) {
                byte[] fnBytes = ToUnicodeNullTerminated(friendlyName);
                SetupDiSetDeviceRegistryPropertyW(h, ref dev, SPDRP_FRIENDLYNAME, fnBytes, (uint)fnBytes.Length);
            }

            IntPtr hKey = SetupDiOpenDevRegKey(h, ref dev, DICS_FLAG_GLOBAL, 0, DIREG_DEV, KEY_SET_VALUE | KEY_QUERY_VALUE);
            if (hKey == INVALID_HANDLE_VALUE) {
                throw new InvalidOperationException("SetupDiOpenDevRegKey failed: 0x" + Marshal.GetLastWin32Error().ToString("X8"));
            }
            try {
                byte[] guidBytes = ToUnicodeMultiSz(interfaceGuid);
                int rc = RegSetValueExW(hKey, "DeviceInterfaceGUIDs", 0, REG_MULTI_SZ, guidBytes, (uint)guidBytes.Length);
                if (rc != 0) {
                    throw new InvalidOperationException("RegSetValueExW(DeviceInterfaceGUIDs) failed: " + rc);
                }
            } finally {
                RegCloseKey(hKey);
            }

            // Cycle device node so winusb.sys exposes the new DeviceInterfaceGUIDs immediately
            RestartDevice(h, ref dev);
            return needReboot;
        } finally {
            SetupDiDestroyDeviceInfoList(h);
        }
    }
}
'@

Add-Type -TypeDefinition $csharp

$filter = $HardwareIdFilter.ToUpperInvariant()
$instances = [InboxWinUsbInstaller]::FindMatchingInstances($filter)
if ($instances.Count -eq 0) {
    Write-Host "[未检测到扫描仪] 请先打开 Uniscan FS7200 ICE 电源并插好 USB 线，然后再运行本脚本。" -ForegroundColor Yellow
    exit 2
}

foreach ($inst in $instances) {
    Write-Host "正在为设备绑定微软官方 WinUSB 驱动: $inst ..."
    $reboot = [InboxWinUsbInstaller]::InstallWinUsbForInstance($inst, $FriendlyName, $InterfaceGuid)
    Write-Host "[成功] 驱动已安装完成 (需要重启=$reboot)。" -ForegroundColor Green
}
exit 0
