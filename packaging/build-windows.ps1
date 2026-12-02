param(
    [string]$FFmpegBin,
    [string]$Python = ".\.venv\Scripts\python.exe",
    [string]$DistPath = "dist",
    [string]$ModelCache = "build\release-models",
    [switch]$PortableZip
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if ($FFmpegBin) {
    $FFmpegBin = (Resolve-Path -LiteralPath $FFmpegBin).Path
}
Push-Location -LiteralPath $root
try {
    $existingOutput = Join-Path $DistPath 'VideoStudy\output'
    if (Test-Path -LiteralPath $existingOutput) {
        throw "Move your existing results out of '$existingOutput' before rebuilding, or choose another -DistPath. PyInstaller replaces the application directory."
    }
    if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
        throw "Build Python not found: $Python. Create the Python 3.11 x64 .venv as described in README.md, or pass -Python."
    }
    $buildPython = & $Python -c "import platform, struct, sys; print(sys.platform, sys.version_info[:2], platform.machine(), struct.calcsize('P'))"
    if ($LASTEXITCODE -ne 0 -or $buildPython -ne 'win32 (3, 11) AMD64 8') {
        throw "The Windows x64 release requires Python 3.11 x64. Found: $buildPython. Set -Python to the correct environment."
    }
    & $Python -c "import PyInstaller, av, ctranslate2, faster_whisper, sentencepiece, yt_dlp; from PySide6 import QtWidgets"
    if ($LASTEXITCODE -ne 0) {
        throw "Build dependencies missing or broken. Install packaging\requirements-windows.txt with the selected Python."
    }
    if (-not $FFmpegBin) {
        . (Join-Path $PSScriptRoot 'fetch-asset.ps1')
        $ffmpegCache = 'build\release-ffmpeg'
        $archive = 'ffmpeg-9.1-essentials_build.zip'
        Get-Asset $ffmpegCache $archive "https://github.com/GyanD/codexffmpeg/releases/download/9.1/$archive" 'b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd'
        Expand-Archive -LiteralPath (Join-Path $ffmpegCache $archive) -DestinationPath $ffmpegCache -Force
        $FFmpegBin = Join-Path $ffmpegCache 'ffmpeg-9.1-essentials_build\bin'
    }
    $bin = (Resolve-Path -LiteralPath $FFmpegBin).Path
    foreach ($exe in @('ffmpeg.exe', 'ffprobe.exe')) {
        if (-not (Test-Path -LiteralPath (Join-Path $bin $exe) -PathType Leaf)) {
            throw "Missing $exe from the supplied FFmpeg directory."
        }
    }
    & (Join-Path $PSScriptRoot 'fetch-models.ps1') -Destination $ModelCache
    $buildArgs = @(
        '--clean', '--noconfirm', '--onedir', '--hide-console', 'hide-early',
        '--name', 'VideoStudy', '--distpath', $DistPath,
        '--paths', '.\src', '--add-data', 'src\video2corpus\study.html:video2corpus',
        '--collect-data', 'faster_whisper',
        '--collect-submodules', 'yt_dlp.extractor', '--copy-metadata', 'yt-dlp',
        '--copy-metadata', 'faster-whisper', '--copy-metadata', 'ctranslate2',
        '--copy-metadata', 'av', '.\packaging\videostudy.py'
    )
    & $Python -m PyInstaller @buildArgs
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed: $LASTEXITCODE" }
    $runtime = Join-Path $DistPath 'VideoStudy\runtime'
    New-Item -ItemType Directory -Force -Path $runtime | Out-Null
    foreach ($exe in @('ffmpeg.exe', 'ffprobe.exe')) {
        Copy-Item -LiteralPath (Join-Path $bin $exe) -Destination $runtime
    }
    $ffmpegLicense = Join-Path (Split-Path -Parent $bin) 'LICENSE'
    if (Test-Path -LiteralPath $ffmpegLicense -PathType Leaf) {
        Copy-Item -LiteralPath $ffmpegLicense -Destination (Join-Path $runtime 'FFmpeg-LICENSE.txt')
    }
    $models = Join-Path $DistPath 'VideoStudy\models'
    New-Item -ItemType Directory -Force -Path $models | Out-Null
    foreach ($name in @('whisper-tiny', 'm2m100-int8')) {
        Copy-Item -LiteralPath (Join-Path $ModelCache $name) -Destination $models -Recurse
    }
    $exe = (Resolve-Path -LiteralPath (Join-Path $DistPath 'VideoStudy\VideoStudy.exe')).Path
    $smoke = Start-Process -FilePath $exe -ArgumentList '--smoke-test' -PassThru
    if (-not $smoke.WaitForExit(30000)) {
        Stop-Process -Id $smoke.Id -ErrorAction SilentlyContinue
        throw "VideoStudy startup check timed out; the package was not published."
    }
    if ($smoke.ExitCode -ne 0) {
        throw "VideoStudy startup check failed (exit $($smoke.ExitCode)); the package was not published."
    }
    if ($PortableZip) {
        $zip = Join-Path (Resolve-Path -LiteralPath $DistPath).Path 'VideoStudy-Windows-x64.zip'
        $temporaryZip = "$zip.partial.zip"
        & tar.exe -a -cf $temporaryZip -C $DistPath 'VideoStudy'
        if ($LASTEXITCODE -ne 0) { throw "Portable ZIP creation failed: $LASTEXITCODE" }
        Move-Item -Force -LiteralPath $temporaryZip -Destination $zip
    }
} finally {
    Pop-Location
}
