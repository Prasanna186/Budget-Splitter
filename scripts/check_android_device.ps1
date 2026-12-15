param(
    [string]$Adb = "adb",
    [string]$Serial = "",
    [switch]$Launch
)

$ErrorActionPreference = "Stop"
$package = "app.budgetsplitter.mobile"
$deviceArgs = @()
if ($Serial) { $deviceArgs = @("-s", $Serial) }

if (-not (Get-Command $Adb -ErrorAction SilentlyContinue)) {
    throw "ADB was not found. Install Android SDK Platform-Tools or pass -Adb with the full path to adb.exe."
}

$deviceState = & $Adb @deviceArgs get-state 2>&1
if ($LASTEXITCODE -ne 0 -or "$deviceState".Trim() -ne "device") {
    throw "No authorized Android device selected. Enable USB debugging, authorize this computer, and use -Serial if needed."
}

$installed = & $Adb @deviceArgs shell pm path $package 2>&1
if ($LASTEXITCODE -ne 0 -or -not ("$installed" -match "package:")) {
    throw "Budget Splitter is not installed on the selected device. Install the signed APK first."
}

Write-Output "Installed package: $package"
Write-Output "Android version:"
& $Adb @deviceArgs shell getprop ro.build.version.release
Write-Output "App Link verification state:"
& $Adb @deviceArgs shell pm get-app-links $package
if ($Launch) {
    & $Adb @deviceArgs shell am start -n "$package/.MainActivity"
    if ($LASTEXITCODE -ne 0) { throw "Could not launch Budget Splitter." }
}
Write-Output "Complete the manual checks in android/README.md on this device."
