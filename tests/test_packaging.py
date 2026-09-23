from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_release_build_uses_fixed_pyinstaller_spec() -> None:
    script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")
    spec = (ROOT / "VideoDownloadKing.spec").read_text(encoding="utf-8")

    assert "VideoDownloadKing.spec" in script
    assert "--collect-all gmssl" not in script
    assert "collect_all" not in spec
    assert "'gmssl.func'" in spec
    assert "'gmssl.sm3'" in spec
    assert "'icuuc.dll', 'icudt78.dll'" in spec


def test_release_build_prunes_only_nonessential_qt_platform_plugins() -> None:
    script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")

    assert "Optimize-QtPackage" in script
    assert 'Remove-PackageItem (Join-Path $PySideDir "translations")' not in script
    assert "opengl32sw.dll" in script
    assert 'Remove-PackageItem (Join-Path $PySideDir "Qt6Quick.dll")' not in script
    assert 'Remove-PackageItem (Join-Path $PySideDir "Qt6Qml.dll")' not in script
    spec = (ROOT / "VideoDownloadKing.spec").read_text(encoding="utf-8")
    assert "'PySide6.QtWebEngineCore'" not in spec.split("excluded_modules =", 1)[1]
    assert "'PySide6.QtWebChannel'" not in spec.split("excluded_modules =", 1)[1]
    assert "Qt6Pdf.dll" in script
    assert '$_ .Name -ne "qwindows.dll"' not in script
    assert '$_.Name -ne "qwindows.dll"' in script


def test_release_build_copies_only_allowlisted_runtime_files() -> None:
    script = (ROOT / "build_release.ps1").read_text(encoding="utf-8")

    assert "$RuntimePackageFiles" in script
    assert 'Copy-Item "runtime"' not in script
    for path in (
        "runtime\\yt-dlp\\yt-dlp.exe",
        "runtime\\ffmpeg\\bin\\ffmpeg.exe",
        "runtime\\ffmpeg\\bin\\ffprobe.exe",
        "runtime\\deno\\deno.exe",
    ):
        assert f'"{path}"' in script
    assert "Unexpected backup or temporary file" in script
    assert '$_ .Name -in @("icuuc.dll", "icudt78.dll")' not in script
    assert '$_.Name -in @("icuuc.dll", "icudt78.dll")' in script
