import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from video_download_king.models import ProxyConfig
from video_download_king.ytdlp_versions import YtDlpVersions


@pytest.fixture
def manager(tmp_path, monkeypatch):
    service = YtDlpVersions(tmp_path / "runtime" / "yt-dlp.exe")
    service.executable.parent.mkdir()
    service.executable.write_text("2026.08.19")
    monkeypatch.setattr(service, "version", lambda path: path.read_text())
    return service


def test_update_preserves_old_and_switch_preserves_new(manager, tmp_path):
    candidate = tmp_path / "new.exe"
    candidate.write_text("2026.11.23")
    manager.install(candidate, "2026.11.23")
    current, entries = manager.snapshot()
    assert current == "2026.11.23"
    assert len(entries) == 2
    old = next(name for label, name in entries if label.startswith("2026.08.19"))
    manager.switch(old)
    assert manager.executable.read_text() == "2026.08.19"
    assert len(manager.snapshot()[1]) == 2


def test_invalid_version_and_tampered_archive_do_not_replace(manager, tmp_path):
    candidate = tmp_path / "new.exe"
    candidate.write_text("2026.11.23")
    with pytest.raises(RuntimeError, match="不一致"):
        manager.install(candidate, "2026.11.22")
    assert manager.executable.read_text() == "2026.08.19"
    manager.install(candidate, "2026.11.23")
    name = manager.snapshot()[1][0][1]
    (manager.history / name).write_text("tampered")
    with pytest.raises(RuntimeError, match="SHA256"):
        manager.switch(name)
    assert manager.executable.read_text() == "2026.11.23"
    with pytest.raises(ValueError):
        manager.switch("../yt-dlp.exe")


def test_replace_failure_keeps_active_and_cleans_staging(manager, tmp_path, monkeypatch):
    candidate = tmp_path / "new.exe"
    candidate.write_text("2026.11.23")
    original = Path.replace

    def replace(source, target):
        if target == manager.executable:
            raise PermissionError("locked")
        return original(source, target)

    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(PermissionError):
        manager.install(candidate, "2026.11.23")
    assert manager.executable.read_text() == "2026.08.19"
    assert len(manager.snapshot()[1]) == 2
    assert not list(manager.executable.parent.glob("switch-*"))


@pytest.mark.parametrize("bad_checksum", [False, True])
def test_official_update_checksum_and_cleanup(manager, monkeypatch, bad_checksum):
    payload = b"2026.11.23"
    checksum = "0" * 64 if bad_checksum else hashlib.sha256(payload).hexdigest()
    base = "https://github.com/yt-dlp/yt-dlp/releases/download/2026.11.23/"
    release = {"tag_name": "2026.11.23", "assets": [
        {"name": name, "browser_download_url": base + name}
        for name in ("yt-dlp.exe", "SHA2-256SUMS")
    ]}

    class Response:
        def __init__(self, data):
            self.data = data
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def raise_for_status(self):
            pass

        async def iter_chunked(self, size):
            yield self.data

    class Session(Response):
        def __init__(self, **kwargs):
            pass

        def get(self, url, **kwargs):
            if url.endswith("/latest"):
                return Response(json.dumps(release).encode())
            if url.endswith("SHA2-256SUMS"):
                return Response(f"{checksum}  yt-dlp.exe\n".encode())
            return Response(payload)

    monkeypatch.setattr("video_download_king.ytdlp_versions.aiohttp.ClientSession", Session)
    if bad_checksum:
        with pytest.raises(RuntimeError, match="SHA256"):
            asyncio.run(manager.update(ProxyConfig(), 10, lambda _: None))
        assert manager.executable.read_text() == "2026.08.19"
    else:
        asyncio.run(manager.update(ProxyConfig(), 10, lambda _: None))
        assert manager.executable.read_text() == "2026.11.23"
    assert not list(manager.executable.parent.glob("update-*"))


def test_dialog_blocks_close_during_work(monkeypatch):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from video_download_king.ytdlp_versions_dialog import YtDlpVersionsDialog
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(YtDlpVersionsDialog, "start", lambda *args: None)
    dialog = YtDlpVersionsDialog(ProxyConfig(), 10)
    dialog.show()
    app.processEvents()
    dialog.thread = object()
    dialog.reject()
    dialog.close()
    assert dialog.isVisible()
    dialog.thread = None
    dialog.reject()
    assert not dialog.isVisible()
