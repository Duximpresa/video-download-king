from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path

import aiohttp
from aiohttp_socks import ProxyConnector
from PySide6.QtCore import QObject, Signal, Slot

from .models import ProxyConfig
from .paths import yt_dlp_path
from .processes import ProcessRunner

VERSION = re.compile(r"\d{4}\.\d{2}\.\d{2}(?:[.\w-]*)")
ARCHIVE = re.compile(r"(\d{4}\.\d{2}\.\d{2}[.\w-]*?)-([a-f0-9]{64})\.exe")
LATEST = "https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class YtDlpVersions:
    def __init__(self, executable: Path | None = None) -> None:
        self.executable = executable or yt_dlp_path()
        self.history = self.executable.parent / "versions"

    def version(self, path: Path) -> str:
        code, output = ProcessRunner().run([path, "--version"], capture=True, timeout=20)
        value = output.strip()
        if code or not VERSION.fullmatch(value):
            raise RuntimeError("yt-dlp 版本验证失败，当前版本未更换")
        return value

    def snapshot(self) -> tuple[str, list[tuple[str, str]]]:
        current = self.version(self.executable) if self.executable.exists() else "未安装"
        entries = []
        if self.history.exists():
            for path in sorted(self.history.glob("*.exe"), reverse=True):
                match = ARCHIVE.fullmatch(path.name)
                if match:
                    entries.append((f"{match[1]} ({match[2][:8]})", path.name))
        return current, entries

    def _archive(self, path: Path, version: str) -> None:
        self.history.mkdir(parents=True, exist_ok=True)
        target = self.history / f"{version}-{digest(path)}.exe"
        if target.exists() and digest(target) == digest(path):
            return
        with tempfile.TemporaryDirectory(dir=self.history, prefix="stage-") as folder:
            staged = Path(folder) / "yt-dlp.exe"
            shutil.copyfile(path, staged)
            staged.replace(target)

    def install(self, candidate: Path, expected_version: str) -> None:
        if self.version(candidate) != expected_version:
            raise RuntimeError("下载文件的版本与发布版本不一致，当前版本未更换")
        self.executable.parent.mkdir(parents=True, exist_ok=True)
        if self.executable.exists():
            self._archive(self.executable, self.version(self.executable))
        self._archive(candidate, expected_version)
        # Same-volume staging makes replacement atomic. A locked Windows EXE
        # causes replacement to fail without modifying the current executable.
        with tempfile.TemporaryDirectory(dir=self.executable.parent, prefix="switch-") as folder:
            staged = Path(folder) / "yt-dlp.exe"
            shutil.copyfile(candidate, staged)
            staged.replace(self.executable)

    def switch(self, filename: str) -> None:
        match = ARCHIVE.fullmatch(filename)
        if not match:
            raise ValueError("无效的历史版本")
        candidate = self.history / filename
        if digest(candidate) != match[2]:
            raise RuntimeError("历史版本 SHA256 校验失败，当前版本未更换")
        self.install(candidate, match[1])

    async def update(self, proxy: ProxyConfig, timeout: int, progress) -> None:
        proxy_url = proxy.url()
        connector = None
        if proxy_url and proxy.scheme in {"socks4", "socks5"}:
            connector = ProxyConnector.from_url(proxy_url)
            proxy_url = None
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=300, sock_connect=timeout, sock_read=timeout),
            headers={"User-Agent": "VideoDownloadKing", "Accept": "application/vnd.github+json"},
        ) as session:
            async def fetch(url: str, destination: Path, limit: int) -> None:
                async with session.get(url, proxy=proxy_url) as response:
                    response.raise_for_status()
                    size = 0
                    with destination.open("wb") as stream:
                        async for chunk in response.content.iter_chunked(256 * 1024):
                            size += len(chunk)
                            if size > limit:
                                raise RuntimeError("更新文件超出允许大小")
                            stream.write(chunk)
                            if limit > 10_000_000:
                                progress(f"正在下载 yt-dlp：{size / 1048576:.1f} MB")

            self.executable.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.executable.parent, prefix="update-") as folder:
                root = Path(folder)
                progress("正在检查官方最新稳定版…")
                await fetch(LATEST, root / "release.json", 2_000_000)
                release = json.loads((root / "release.json").read_text("utf-8"))
                version = release["tag_name"]
                if not VERSION.fullmatch(version) or release.get("prerelease") or release.get("draft"):
                    raise RuntimeError("官方发布信息无效")
                assets = {item["name"]: item["browser_download_url"] for item in release["assets"]}
                # Only download assets from the selected official release.
                prefix = f"https://github.com/yt-dlp/yt-dlp/releases/download/{version}/"
                for name in ("SHA2-256SUMS", "yt-dlp.exe"):
                    if assets.get(name) != prefix + name:
                        raise RuntimeError("官方发布缺少 Windows 程序或校验文件")
                await fetch(assets["SHA2-256SUMS"], root / "checksums", 1_000_000)
                expected = None
                for line in (root / "checksums").read_text("utf-8").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1].lstrip("*") == "yt-dlp.exe":
                        expected = parts[0].lower()
                if not expected or not re.fullmatch(r"[a-f0-9]{64}", expected):
                    raise RuntimeError("官方 SHA256 校验信息缺失")
                candidate = root / "yt-dlp.exe"
                await fetch(assets["yt-dlp.exe"], candidate, 128 * 1024 * 1024)
                if digest(candidate) != expected:
                    raise RuntimeError("下载文件 SHA256 校验失败，当前版本未更换")
                progress("正在验证新版本并备份旧版本…")
                self.install(candidate, version)


class VersionWorker(QObject):
    progress = Signal(str)
    completed = Signal(object)
    failed = Signal(str)
    finished = Signal()

    def __init__(self, action: str, proxy: ProxyConfig, timeout: int, filename: str = "") -> None:
        super().__init__()
        self.action, self.proxy, self.timeout, self.filename = action, proxy, timeout, filename

    @Slot()
    def run(self) -> None:
        try:
            manager = YtDlpVersions()
            if self.action == "update":
                asyncio.run(manager.update(self.proxy, self.timeout, self.progress.emit))
            elif self.action == "switch":
                manager.switch(self.filename)
            self.completed.emit(manager.snapshot())
        except Exception as exc:
            message = str(exc)
            for secret in (self.proxy.url(), self.proxy.password):
                if secret:
                    message = message.replace(secret, "[已隐藏]")
            self.failed.emit(f"操作失败：{message}")
        finally:
            self.finished.emit()
