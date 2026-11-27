from pathlib import Path
from threading import Thread

import pytest

from video_download_king.duplicates import DuplicateDownloadWorker, publish_files
from video_download_king.processes import ProcessCancelled


@pytest.mark.parametrize("action", ["skip", "overwrite", "keep"])
def test_gallery_conflict_is_one_decision_for_whole_album(tmp_path, action):
    staging = tmp_path / "staging"
    destination = tmp_path / "downloads"
    album = staging / "作者" / "图集 [123]"
    existing = destination / "作者" / "图集 [123]"
    album.mkdir(parents=True)
    existing.mkdir(parents=True)
    files = [album / f"{i:02d}.webp" for i in range(1, 4)]
    for path in files:
        path.write_bytes(b"new")
        (existing / path.name).write_bytes(b"old")
    (existing / "stale.jpg").write_bytes(b"stale")
    decisions = []
    def decide(info):
        decisions.append(info)
        return action
    output, skipped = publish_files(files, staging, destination, decide, gallery=True)
    assert len(decisions) == 1
    assert decisions[0] == {"paths": [existing], "gallery": True}
    if action == "skip":
        assert skipped
        assert (existing / "01.webp").read_bytes() == b"old"
        assert len(output) == 4
    else:
        assert not skipped
        assert len(output) == 3
        assert all(p.read_bytes() == b"new" for p in output)
        if action == "keep":
            assert output[0].parent.name == "图集 [123] (1)"
            assert (existing / "01.webp").read_bytes() == b"old"
        else:
            assert output[0].parent == existing
            assert not (existing / "stale.jpg").exists()


@pytest.mark.parametrize("action", ["skip", "overwrite", "keep"])
def test_task_files_share_one_decision_and_sidecar_stem(tmp_path, action):
    staging = tmp_path / "staging"
    destination = tmp_path / "downloads"
    staging.mkdir()
    destination.mkdir()
    names = ["标题 [123].mp4", "标题 [123].en.srt", "标题 [123].cover.jpg"]
    files = [staging / n for n in names]
    for path in files:
        path.write_bytes(b"new")
        (destination / path.name).write_bytes(b"old")
    decisions = []
    def decide(info):
        decisions.append(info)
        return action
    output, skipped = publish_files(files, staging, destination, decide)
    assert len(decisions) == 1
    assert len(decisions[0]["paths"]) == 3
    assert skipped == (action == "skip")
    assert all(p.read_bytes() == (b"old" if skipped else b"new") for p in output)
    if action == "keep":
        assert [p.name for p in output] == [
            "标题 [123] (1).mp4", "标题 [123] (1).en.srt", "标题 [123] (1).cover.jpg"]


def test_overwrite_failure_restores_all_original_files(tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    destination = tmp_path / "downloads"
    staging.mkdir()
    destination.mkdir()
    files = [staging / "one.mp4", staging / "two.mp4"]
    for path in files:
        path.write_bytes(b"new")
        (destination / path.name).write_bytes(b"old")
    replace = Path.replace
    def fail_second(source, target):
        if source == files[1]:
            raise OSError("模拟磁盘错误")
        return replace(source, target)
    monkeypatch.setattr(Path, "replace", fail_second)
    with pytest.raises(OSError):
        publish_files(files, staging, destination, lambda info: "overwrite")
    assert all((destination / p.name).read_bytes() == b"old" for p in files)
    assert all(p.read_bytes() == b"new" for p in files)


def test_cancel_while_waiting_does_not_leave_worker_blocked():
    worker = DuplicateDownloadWorker()
    outcomes = []
    def decide():
        try:
            outcomes.append(worker._decide_duplicate({"paths": [], "gallery": False}))
        except ProcessCancelled:
            outcomes.append("cancel")
    thread = Thread(target=decide, daemon=True)
    thread.start()
    worker.cancel_duplicate()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert outcomes == ["cancel"]


@pytest.mark.parametrize("failure", [False, True])
def test_transcoding_preserves_source_on_request_or_failure(tmp_path, failure):
    from video_download_king.models import DownloadArtifacts, DownloadRequest, TranscodeConfig
    from video_download_king.workers import DownloadWorker
    worker = DownloadWorker(DownloadRequest("https://www.youtube.com/watch?v=abc", tmp_path,
        classify_by_platform=False, transcode=TranscodeConfig(enabled=True, keep_source=True)))
    source_paths = []
    def download(request, directory, *args):
        source = directory / "original.webm"
        source.write_bytes(b"source")
        source_paths.append(source)
        return DownloadArtifacts(source)
    def convert(source, *args):
        if failure:
            raise RuntimeError("模拟转码失败")
        result = source.with_name("converted.mp4")
        result.write_bytes(b"converted")
        return result
    worker.downloader.download = download
    worker.transcoder.convert = convert
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert results[0].success == (not failure)
    source = source_paths[0] if failure else tmp_path / "original.webm"
    assert source.read_bytes() == b"source"
    assert worker.request.output_dir == tmp_path
    if not failure:
        assert (tmp_path / "converted.mp4").read_bytes() == b"converted"


@pytest.mark.parametrize("platform", ["generic", "douyin", "bilibili", "xiaohongshu"])
def test_all_download_workers_publish_to_real_destination(tmp_path, platform):
    from video_download_king.bilibili_workers import BilibiliDownloadWorker
    from video_download_king.douyin_workers import DouyinDownloadWorker
    from video_download_king.xiaohongshu_workers import XiaohongshuDownloadWorker
    from video_download_king.workers import DownloadWorker
    from video_download_king.models import (
        BilibiliDownloadRequest, DouyinDownloadRequest, DouyinMediaInfo,
        DownloadArtifacts, DownloadRequest, XiaohongshuDownloadRequest, XiaohongshuMediaInfo,
    )
    existing = tmp_path / "video.mp4"
    existing.write_bytes(b"old")
    if platform == "generic":
        worker = DownloadWorker(DownloadRequest("https://www.youtube.com/watch?v=abc", tmp_path,
                                               mode="video_only", classify_by_platform=False))
        service = worker.downloader
    elif platform == "douyin":
        worker = DouyinDownloadWorker(DouyinDownloadRequest("https://www.douyin.com/video/1", tmp_path,
            classify_by_platform=False, media=DouyinMediaInfo("url", "1", "title")))
        service = worker.native
        # Avoid real analysis of the minimal stub metadata.
        service.analyze = lambda *args: worker.request.media
    elif platform == "bilibili":
        worker = BilibiliDownloadWorker(BilibiliDownloadRequest("https://www.bilibili.com/video/BV123", tmp_path,
                                                               classify_by_platform=False))
        service = worker.service
    else:
        worker = XiaohongshuDownloadWorker(XiaohongshuDownloadRequest("https://www.xiaohongshu.com/explore/1", tmp_path,
            classify_by_platform=False, media=XiaohongshuMediaInfo("url", "1", "title")))
        service = worker.service
    def download(request, *args):
        path = (args[0] if platform == "generic" else request.output_dir) / "video.mp4"
        path.write_bytes(b"new")
        return DownloadArtifacts(path) if platform == "generic" else [path]
    service.download = download
    decisions = []
    def decide(info):
        decisions.append(info)
        worker.resolve_duplicate("overwrite")
    worker.duplicate_requested.connect(decide)
    results = []
    worker.completed.connect(results.append)
    worker.run()
    assert len(decisions) == 1
    assert results[0].success
    assert results[0].output_files == [existing]
    assert existing.read_bytes() == b"new"
    assert worker.request.output_dir == tmp_path
    assert not any(p.name.startswith(".vdk-pending-") for p in tmp_path.iterdir())
