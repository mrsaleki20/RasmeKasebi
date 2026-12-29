[CmdletBinding()]
param(
    [ValidateSet("x86", "x64")]
    [string]$Architecture = "x64",
    [string]$PythonExe = "",
    [string]$InnoSetupCompiler = ""
)
$ErrorActionPreference = "Stop"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
$SourceRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$Version = (Get-Content -LiteralPath (Join-Path $SourceRoot "VERSION.txt") -Raw).Trim()
$IssPath = Join-Path $SourceRoot "packaging\RasmeKasebi.iss"
$IssText = Get-Content -LiteralPath $IssPath -Raw -Encoding UTF8
if ($IssText -notmatch [regex]::Escape("#define ProductVersion `"$Version`"")) { throw "Version in packaging\RasmeKasebi.iss does not match VERSION.txt ($Version)." }
$ReleaseRoot = Join-Path $SourceRoot "build\commercial_release_source"

function Stop-Build([string]$Message) {
    Write-Host "\nBUILD STOPPED: $Message" -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $pyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $found = & $pyLauncher.Source -3.8 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { $PythonExe = ($found | Select-Object -Last 1).Trim() }
    }
}
if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    $pythonCommand = Get-Command "python.exe" -ErrorAction SilentlyContinue
    if ($pythonCommand) { $PythonExe = $pythonCommand.Source }
}
if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) { Stop-Build "Python 3.8 پیدا نشد. مسیر دقیق python.exe نسخه 3.8 را با -PythonExe بدهید." }

$pyInfoText = & $PythonExe -c "import json,platform,sys; print(json.dumps({'version':sys.version_info[:3], 'bits':platform.architecture()[0]}))"
if ($LASTEXITCODE -ne 0) { Stop-Build "اجرای Python انتخاب‌شده ناموفق بود." }
$pyInfo = $pyInfoText | ConvertFrom-Json
if ($pyInfo.version[0] -ne 3 -or $pyInfo.version[1] -ne 8) { Stop-Build "این ساخت فقط با Python 3.8 انجام می‌شود؛ نسخه فعلی: $($pyInfo.version -join '.')." }
$expectedBits = if ($Architecture -eq "x64") { "64bit" } else { "32bit" }
if ($pyInfo.bits -ne $expectedBits) { Stop-Build "معماری Python ($($pyInfo.bits)) با -Architecture $Architecture یکسان نیست." }

Write-Host "ساخت نسخه تجاری رسم کاسبی $Version با Python $($pyInfo.bits)" -ForegroundColor Cyan
if (Test-Path -LiteralPath $ReleaseRoot) { Remove-Item -LiteralPath $ReleaseRoot -Recurse -Force }
New-Item -ItemType Directory -Force -Path $ReleaseRoot | Out-Null
$excludeDirs = @(".git", ".pytest_cache", "__pycache__", "build", "dist", "installer_output", "deployment", "support_service", "tests", ".venv", "venv", "DEV_TEST_DATA_STAGE395")
$excludeFiles = @("*.sqlite", "*.sqlite3", "*.db", "*.env", "*.pyc", "*.pyo", "*.log")
$robocopy = Get-Command robocopy.exe -ErrorAction SilentlyContinue
if (-not $robocopy) { Stop-Build "robocopy.exe لازم است و در ویندوز پیدا نشد." }
$copyArgs = @($SourceRoot, $ReleaseRoot, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
if ($excludeDirs.Count) { $copyArgs += "/XD"; $copyArgs += $excludeDirs }
if ($excludeFiles.Count) { $copyArgs += "/XF"; $copyArgs += $excludeFiles }
& $robocopy.Source @copyArgs | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Build "کپی نسخه ساخت ناموفق بود؛ کد robocopy=$LASTEXITCODE" }

# Pin the issuer's current and historical public verification keys in this
# isolated commercial build. The issuer private key is never read or copied.
$issuerRingPath = $env:ALMAS_ISSUER_PUBLIC_KEYRING
if ([string]::IsNullOrWhiteSpace($issuerRingPath)) {
    $issuerRingPath = Join-Path $env:APPDATA "ALMAS\LicenseManager\public_keyring.json"
}
if (-not (Test-Path -LiteralPath $issuerRingPath -PathType Leaf)) {
    Stop-Build "حلقه عمومی صادرکننده پیدا نشد: $issuerRingPath. مدیر مجوز را یک‌بار اجرا و کلید عمومی فعال را ثبت کن؛ ساخت نسخه بدون کلید مورداعتماد متوقف شد."
}
$embedScript = Join-Path $SourceRoot "tools\embed_issuer_keyring.py"
$trustOutput = Join-Path $ReleaseRoot "src\rasme_kasebi_persian\issuer_trust.py"
& $PythonExe $embedScript --input $issuerRingPath --output $trustOutput
if ($LASTEXITCODE -ne 0) { Stop-Build "تثبیت کلیدهای عمومی صادرکننده در نسخه مشتری ناموفق بود." }

# Never ship issuer or licensing-registry implementation on the customer PC.
foreach ($internalTool in @("license_issuer.py", "license_registry.py")) {
    $internalPath = Join-Path $ReleaseRoot ("src\rasme_shared_core\" + $internalTool)
    if (Test-Path -LiteralPath $internalPath) { Remove-Item -LiteralPath $internalPath -Force }
}

# Convert this isolated copy to a commercial/license-enforced build.
$policyPath = Join-Path $ReleaseRoot "src\rasme_kasebi_persian\build_policy.py"
$policy = Get-Content -LiteralPath $policyPath -Raw -Encoding UTF8
$developmentLine = 'BUILD_CHANNEL = "development"'
if (($policy.Split($developmentLine).Count - 1) -ne 1) { Stop-Build "خط BUILD_CHANNEL در build_policy.py دقیقاً یک‌بار پیدا نشد؛ تغییر خودکار متوقف شد." }
$policy = $policy.Replace($developmentLine, 'BUILD_CHANNEL = "commercial"')
Set-Content -LiteralPath $policyPath -Value $policy -Encoding UTF8

# Developer-only unrestricted launchers and instructions must not ship to customers.
foreach ($developerArtifact in @("RUN_RASME_DEVELOPER.bat", "DEVELOPER_MODE_README_FA.md")) {
    $developerArtifactPath = Join-Path $ReleaseRoot $developerArtifact
    if (Test-Path -LiteralPath $developerArtifactPath) {
        Remove-Item -LiteralPath $developerArtifactPath -Force
    }
}

# Bundle the exact Vazirmatn version expected by the app so customers do not need internet at first launch.
$fontPath = Join-Path $ReleaseRoot "src\rasme_kasebi_persian\assets\fonts\Vazirmatn-Regular.ttf"
if (-not (Test-Path -LiteralPath $fontPath)) {
    $fontUrl = "https://raw.githubusercontent.com/rastikerdar/vazirmatn/v33.003/fonts/ttf/Vazirmatn-Regular.ttf"
    try { Invoke-WebRequest -Uri $fontUrl -OutFile $fontPath -UseBasicParsing } catch { Stop-Build "دریافت فونت رسمی Vazirmatn v33.003 ناموفق بود: $_" }
}
$fontBytes = [System.IO.File]::ReadAllBytes($fontPath)
$header = [System.BitConverter]::ToString($fontBytes[0..3])
if ($fontBytes.Length -lt 10000 -or $fontBytes.Length -gt 12582912 -or @("00-01-00-00", "4F-54-54-4F", "74-72-75-65", "74-79-70-31") -notcontains $header) {
    Stop-Build "فایل Vazirmatn-Regular.ttf معتبر به نظر نمی‌رسد؛ فونت را از منبع رسمی بررسی کنید."
}

# Inno Setup does not ship Farsi in every installation; fetch the maintained Farsi translation.
$farsiPath = Join-Path $ReleaseRoot "packaging\Farsi.isl"
if (-not (Test-Path -LiteralPath $farsiPath)) {
    $farsiUrl = "https://raw.githubusercontent.com/jrsoftware/issrc/main/Files/Languages/Unofficial/Farsi.isl"
    try { Invoke-WebRequest -Uri $farsiUrl -OutFile $farsiPath -UseBasicParsing } catch { Stop-Build "دریافت ترجمه فارسی رسمی/مشارکتی Inno Setup ناموفق بود: $_" }
}
$farsiText = Get-Content -LiteralPath $farsiPath -Raw -Encoding UTF8
if ($farsiText.Length -lt 1000 -or $farsiText -notmatch "LanguageName=فارسی" -or $farsiText -notmatch "RightToLeft=yes") {
    Stop-Build "فایل Farsi.isl معتبر نیست یا راست‌چین نیست."
}

# Build inside an isolated Python 3.8 venv.
$Venv = Join-Path $ReleaseRoot ".build_venv"
& $PythonExe -m venv $Venv
if ($LASTEXITCODE -ne 0) { Stop-Build "ساخت محیط مجازی Python ناموفق بود." }
$VenvPython = Join-Path $Venv "Scripts\python.exe"
& $VenvPython -m pip install --upgrade "pip<25" "setuptools==68.2.2" "wheel==0.43.0"
if ($LASTEXITCODE -ne 0) { Stop-Build "نصب ابزارهای پایه ساخت ناموفق بود." }
& $VenvPython -m pip install -r (Join-Path $ReleaseRoot "packaging\requirements-windows-py38.txt")
if ($LASTEXITCODE -ne 0) { Stop-Build "نصب وابستگی‌های قفل‌شده ناموفق بود." }

$dist = Join-Path $ReleaseRoot "dist"
$workMain = Join-Path $ReleaseRoot "build\pyinstaller-main"
$workWorker = Join-Path $ReleaseRoot "build\pyinstaller-worker"
& $VenvPython -m PyInstaller --noconfirm --clean --distpath $dist --workpath $workMain (Join-Path $ReleaseRoot "packaging\RasmeKasebi.spec")
if ($LASTEXITCODE -ne 0) { Stop-Build "بسته‌بندی برنامه Tkinter ناموفق بود." }
& $VenvPython -m PyInstaller --noconfirm --clean --distpath $dist --workpath $workWorker (Join-Path $ReleaseRoot "packaging\RasmeKasebi_Bale_Background.spec")
if ($LASTEXITCODE -ne 0) { Stop-Build "بسته‌بندی سرویس پس‌زمینه بله ناموفق بود." }

$mainExe = Join-Path $dist "RasmeKasebi\RasmeKasebi.exe"
$workerExe = Join-Path $dist "RasmeKasebi_Bale_Background.exe"
if (-not (Test-Path $mainExe) -or -not (Test-Path $workerExe)) { Stop-Build "فایل اجرایی برنامه یا سرویس پس‌زمینه ساخته نشده است." }
if (-not (Test-Path (Join-Path $ReleaseRoot "REMOVE_BALE_BACKGROUND.vbs"))) { Stop-Build "اسکریپت پاک‌سازی سرویس پس‌زمینه هنگام حذف نصب وجود ندارد." }
$forbidden = Get-ChildItem -LiteralPath $dist -Recurse -File | Where-Object { $_.Extension -in @(".sqlite", ".sqlite3", ".db", ".env", ".pfx", ".p12", ".key") }
if ($forbidden) { Stop-Build "فایل داده/محرمانه در خروجی پیدا شد: $($forbidden.FullName -join ', ')" }

if ([string]::IsNullOrWhiteSpace($InnoSetupCompiler)) {
    $candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 7\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    foreach ($candidate in $candidates) { if (Test-Path -LiteralPath $candidate) { $InnoSetupCompiler = $candidate; break } }
}
if ([string]::IsNullOrWhiteSpace($InnoSetupCompiler) -or -not (Test-Path -LiteralPath $InnoSetupCompiler)) {
    Write-Host "\nفایل‌های EXE ساخته شدند، اما ISCC.exe پیدا نشد؛ برای ساخت Setup، Inno Setup 7 یا 6.7 را نصب کنید و دوباره همین دستور را اجرا کنید." -ForegroundColor Yellow
    Write-Host "پوشه خروجی: $dist"
    exit 2
}

$iss = Join-Path $ReleaseRoot "packaging\RasmeKasebi.iss"
& $InnoSetupCompiler "/DBuildArchitectures=$Architecture" $iss
if ($LASTEXITCODE -ne 0) { Stop-Build "کامپایل فایل Setup با Inno Setup ناموفق بود." }
$setup = Join-Path $ReleaseRoot "installer_output\RasmeKasebi_Setup_$Version.exe"
if (-not (Test-Path $setup)) { Stop-Build "فایل Setup نهایی پیدا نشد." }

Write-Host "\nساخت فایل نصب پایان یافت:" -ForegroundColor Green
Write-Host $setup -ForegroundColor Green
Write-Host "این خروجی هنوز باید روی Windows 7 SP1 واقعی و Windows 10/11 نصب و آزمایش شود."
Write-Host "داده‌های کاربر خارج از پوشه نصب در LOCALAPPDATA نگهداری می‌شوند و با حذف برنامه پاک نمی‌شوند."
