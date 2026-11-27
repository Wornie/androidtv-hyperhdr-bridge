# Installs the newest built HyperHDR Bridge module on the TV over adb and restarts the bridge.
# Usage (PowerShell):  .\install-to-tv.ps1 -Tv <tv-ip>:5555      (wireless or network ADB must be enabled)
param([Parameter(Mandatory = $true)][string]$Tv)
$ErrorActionPreference = "Stop"
$zip = Get-ChildItem "$PSScriptRoot\build\hyperhdr-bridge-*.zip" | Sort-Object LastWriteTime | Select-Object -Last 1
if (-not $zip) { throw "No built module zip in $PSScriptRoot\build" }
Write-Host "Installing $($zip.Name) on $Tv"
adb connect $Tv | Out-Host
adb -s $Tv push $zip.FullName "/data/local/tmp/$($zip.Name)" | Out-Host
# Install, then stop the running bridge; its launcher restarts it with the new code within a few seconds.
# Magisk only swaps modules_update/ in at reboot, so also copy the files into the live module folder.
$cmd = "magisk --install-module /data/local/tmp/$($zip.Name) && rm -f /data/local/tmp/$($zip.Name) && " +
       "cp /data/adb/modules_update/hyperhdr-bridge/* /data/adb/modules/hyperhdr-bridge/ 2>/dev/null; " +
       "for p in `$(pidof app_process); do grep -q hyperbridge /proc/`$p/cmdline 2>/dev/null && kill `$p; done; " +
       "sleep 8; tail -n 4 /data/adb/hyperhdr-bridge/bridge.log"
adb -s $Tv shell "su -c '$cmd'" | Out-Host
