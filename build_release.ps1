param(
    [string]$Version = "0.8.8"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Invalid release version: $Version"
}
$CodeVersion = (python -c "from video_download_king import __version__; print(__version__)").Trim()
if ($LASTEXITCODE -ne 0 -or $CodeVersion -ne $Version) {
    throw "Release version must match code version: $CodeVersion"
}

$PythonPrefix = (python -c "import sys; print(sys.prefix)").Trim()
$PythonLibraryBin = Join-Path $PythonPrefix "Library\bin"
if (Test-Path $PythonLibraryBin) {
    $env:PATH = "$PythonLibraryBin;$env:PATH"
}

$Required = @(
    "runtime\yt-dlp\yt-dlp.exe",
    "runtime\ffmpeg\bin\ffmpeg.exe",
    "runtime\ffmpeg\bin\ffprobe.exe",
    "runtime\deno\deno.exe"
)
foreach ($Item in $Required) {
    if (-not (Test-Path $Item)) {
        throw "Missing runtime file: $Item"
    }
}

$RuntimePackageFiles = @(
    "runtime\yt-dlp\yt-dlp.exe",
    "runtime\ffmpeg\LICENSE",
    "runtime\ffmpeg\README.txt",
    "runtime\ffmpeg\bin\ffmpeg.exe",
    "runtime\ffmpeg\bin\ffprobe.exe",
    "runtime\deno\deno.exe"
)

function Remove-PackageItem {
    param(
        [Parameter(Mandatory=$true)]
        [string]$Path
    )

    if (Test-Path $Path) {
        $Resolved = [System.IO.Path]::GetFullPath($Path)
        $ReleaseRoot = [System.IO.Path]::GetFullPath((Join-Path $Root "release")) + [System.IO.Path]::DirectorySeparatorChar
        if (-not $Resolved.StartsWith($ReleaseRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to remove path outside release directory: $Resolved"
        }
        Remove-Item -LiteralPath $Path -Recurse -Force
    }
}

function Optimize-QtPackage {
    param(
        [Parameter(Mandatory=$true)]
        [string]$PackageDir
    )

    $PySideDir = Join-Path $PackageDir "_internal\PySide6"
    if (-not (Test-Path $PySideDir)) {
        return
    }

    # QtWebEngine requires its resources and qtwebengine_locales in portable builds.
    Remove-PackageItem (Join-Path $PySideDir "opengl32sw.dll")
    Remove-PackageItem (Join-Path $PySideDir "Qt6Pdf.dll")

    $PlatformsDir = Join-Path $PySideDir "plugins\platforms"
    if (Test-Path $PlatformsDir) {
        Get-ChildItem -LiteralPath $PlatformsDir -File |
            Where-Object { $_.Name -ne "qwindows.dll" } |
            Remove-Item -Force
    }
}

python -m pytest
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
python -m PyInstaller --noconfirm --clean VideoDownloadKing.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

$PackageName = "VideoDownloadKing-v$Version-Windows-x64"
$PackageDir = Join-Path $Root "release\$PackageName"
$Archive = Join-Path $Root "release\$PackageName.zip"
Remove-PackageItem $PackageDir
Remove-PackageItem $Archive
New-Item -ItemType Directory -Force $PackageDir | Out-Null

Copy-Item "dist\VideoDownloadKing\*" $PackageDir -Recurse
Optimize-QtPackage $PackageDir
foreach ($Item in $RuntimePackageFiles) {
    $Destination = Join-Path $PackageDir $Item
    New-Item -ItemType Directory -Force (Split-Path -Parent $Destination) | Out-Null
    Copy-Item -LiteralPath $Item -Destination $Destination
}
Copy-Item "README.md","CHANGELOG.md","THIRD_PARTY_NOTICES.md" $PackageDir
New-Item -ItemType Directory -Force (Join-Path $PackageDir "config"),(Join-Path $PackageDir "downloads") | Out-Null
$UnexpectedFiles = Get-ChildItem -LiteralPath $PackageDir -Recurse -File |
    Where-Object {
        $_.Name -match '\.(back|bak|tmp|log)$' -or
        $_.Name -in @("icuuc.dll", "icudt78.dll")
    }
if ($UnexpectedFiles) {
    throw "Unexpected backup or temporary file in release package: $($UnexpectedFiles.FullName -join ', ')"
}
Compress-Archive -Path "$PackageDir\*" -DestinationPath $Archive -CompressionLevel Optimal
Write-Host "Release created: $Archive"
