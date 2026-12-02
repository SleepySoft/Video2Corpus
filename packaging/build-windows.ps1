param(
    [string]$FFmpegBin,
    [string]$Python = "python",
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
        '--collect-data', 'video2corpus', '--collect-data', 'faster_whisper',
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
