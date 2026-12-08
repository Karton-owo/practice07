[CmdletBinding()]
param(
    [string]$OutputDir = ''
)

$ErrorActionPreference = 'Stop'

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $OutputDir) {
    $OutputDir = Join-Path $scriptDir 'dist'
}

$repo = Split-Path -Parent $scriptDir
$build = Join-Path $scriptDir 'build'
$icon = Join-Path $scriptDir 'neuropulse.ico'

if (-not (Test-Path $icon)) {
    & (Join-Path $scriptDir 'make_icon.ps1')
}

if (Test-Path $build) {
    Remove-Item -Path $build -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $build | Out-Null

Write-Host "Собираю файлы приложения..." -ForegroundColor Cyan
$stage = Join-Path $build 'payload'
New-Item -ItemType Directory -Force -Path $stage | Out-Null

$items = @(
    'app',
    'deploy',
    'migrations',
    'tools',
    'main.py',
    'alembic.ini',
    'docker-compose.yml',
    'Dockerfile',
    '.dockerignore',
    'requirements.txt',
    'README.md'
)

foreach ($item in $items) {
    $src = Join-Path $repo $item
    if (-not (Test-Path $src)) {
        throw "Не найден обязательный элемент: $src"
    }
    Copy-Item -Path $src -Destination (Join-Path $stage $item) -Recurse -Force
}

Get-ChildItem -Path $stage -Recurse -Directory -Filter '__pycache__' |
    Remove-Item -Recurse -Force
Get-ChildItem -Path $stage -Recurse -File -Include '*.pyc', '*.pyo' |
    Remove-Item -Force

$payloadZip = Join-Path $build 'payload.zip'
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $payloadZip -CompressionLevel Optimal

foreach ($name in @('install.cmd', 'install.ps1', 'launch.ps1', 'neuropulse.ico')) {
    Copy-Item -Path (Join-Path $scriptDir $name) -Destination (Join-Path $build $name) -Force
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$target = Join-Path $OutputDir 'NeuroPulseSetup.exe'
if (Test-Path $target) {
    Remove-Item -Path $target -Force
}
$oldTarget = Join-Path $OutputDir 'Practice07Setup.exe'
if (Test-Path $oldTarget) {
    Remove-Item -Path $oldTarget -Force
}

$sed = @"
[Version]
Class=IEXPRESS
SEDVersion=3
[Options]
PackagePurpose=InstallApp
ShowInstallProgramWindow=1
HideExtractAnimation=0
UseLongFileName=1
InsideCompressed=1
CAB_FixedSize=0
CAB_ResvCodeSigning=0
RebootMode=N
InstallPrompt=
DisplayLicense=
FinishMessage=
TargetName=$target
FriendlyName=NeuroPulse
AppLaunched=cmd.exe /c install.cmd
PostInstallCmd=<None>
AdminQuietInstCmd=
UserQuietInstCmd=
SourceFiles=SourceFiles
[Strings]
FILE0="install.cmd"
FILE1="install.ps1"
FILE2="launch.ps1"
FILE3="neuropulse.ico"
FILE4="payload.zip"
[SourceFiles]
SourceFiles0=$build
[SourceFiles0]
%FILE0%=
%FILE1%=
%FILE2%=
%FILE3%=
%FILE4%=
"@

$sedPath = Join-Path $build 'setup.sed'
Set-Content -Path $sedPath -Value $sed -Encoding ASCII

Write-Host "Собираю установщик..." -ForegroundColor Cyan
& (Join-Path $env:WINDIR 'System32\iexpress.exe') /N /Q $sedPath

# IExpress может вернуть управление раньше, чем допишет файл: ждём его появления.
$deadline = (Get-Date).AddMinutes(2)
while ((Get-Date) -lt $deadline) {
    if (Test-Path $target) {
        $size = (Get-Item $target).Length
        if ($size -gt 100000) {
            Start-Sleep -Seconds 1
            if ((Get-Item $target).Length -eq $size) {
                break
            }
        }
    }
    Start-Sleep -Seconds 1
}

if (-not (Test-Path $target)) {
    throw "Установщик не создан: $target"
}

$size = (Get-Item $target).Length / 1MB
Write-Host ("Готово: {0} ({1:N1} МБ)" -f $target, $size) -ForegroundColor Green
