from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from video_download_king.douyin import DouyinService
from video_download_king.models import DouyinDownloadRequest
from video_download_king.processes import ProcessCancelled


ID = "7604129988555574538"


def test_argus_rejection_does_not_retry_or_blame_cookie():
    class Response:
        status = 403

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def read(self):
            return b"Blocked by ArgusSecurityPlugin Uifid Not Found"

    class Session:
        calls = 0

        def get(self, *args, **kwargs):
            self.calls += 1
            return Response()

    session = Session()
    with pytest.raises(RuntimeError, match="平台请求校验"):
        asyncio.run(DouyinService()._get_detail(session, ID, {}, None, lambda _: None))
    assert session.calls == 1


def test_analysis_falls_back_to_browser_and_keeps_all_versions(monkeypatch, tmp_path):
    service = DouyinService()

    async def rejected(*args):
        raise RuntimeError("HTTP 403")

    monkeypatch.setattr(service, "_get_detail", rejected)
    monkeypatch.setattr(service, "_browser_detail", lambda *args: {
        "aweme_id": ID, "video": {"bit_rate": [
            {"bit_rate": 100, "play_addr": {"url_list": ["https://cdn.example/a"]}},
            {"bit_rate": 200, "play_addr": {"url_list": ["https://cdn.example/b"]}},
        ]},
    })
    request = DouyinDownloadRequest(url=f"https://www.douyin.com/video/{ID}", output_dir=tmp_path)
    media = service.analyze(request)
    assert media.media_id == ID
    assert len(media.video_assets) == 2


def test_cancelled_analysis_never_opens_browser(monkeypatch, tmp_path):
    service = DouyinService()

    async def cancelled(*args):
        raise ProcessCancelled("任务已取消")

    monkeypatch.setattr(service, "_get_detail", cancelled)
    monkeypatch.setattr(service, "_browser_detail", lambda *args: pytest.fail("browser opened"))
    with pytest.raises(ProcessCancelled):
        service.analyze(DouyinDownloadRequest(url=f"https://www.douyin.com/video/{ID}", output_dir=tmp_path))


@pytest.mark.parametrize("returned_id", [ID, "999"])
def test_browser_ipc_checks_identity_and_cleans_private_files(monkeypatch, tmp_path, returned_id):
    service = DouyinService()
    paths = []

    def fake_run(command, **kwargs):
        source, target = map(Path, command[-2:])
        paths.extend([source, target])
        payload = json.loads(source.read_text(encoding="utf-8"))
        assert payload["cookies"] == {"sessionid": "private-test-value"}
        assert "private-test-value" not in " ".join(command)
        target.write_text(json.dumps({"aweme_id": returned_id, "video": {}}), encoding="utf-8")
        return 0, ""

    monkeypatch.setattr(service.browser_runner, "run", fake_run)
    request = DouyinDownloadRequest(url=f"https://www.douyin.com/video/{ID}", output_dir=tmp_path)
    if returned_id == ID:
        assert service._browser_detail(ID, {"sessionid": "private-test-value"}, request)["aweme_id"] == ID
    else:
        with pytest.raises(RuntimeError, match="不一致"):
            service._browser_detail(ID, {"sessionid": "private-test-value"}, request)
    assert all(not path.exists() for path in paths)
