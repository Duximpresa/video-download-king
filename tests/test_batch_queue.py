import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QObject, Signal, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QAction
from video_download_king import batch_page
from video_download_king.models import DownloadRequest, TaskResult, TaskProgress
from test_download_flow import page


@pytest.fixture
def queue(monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(batch_page, "make_analysis_worker", Analyzer)
    widget = batch_page.BatchPage()
    yield widget
    assert widget.shutdown()
    application.processEvents()
    widget.deleteLater()


def wait_until(predicate):
    loop = QEventLoop()
    timer = QTimer()
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start(5)
    QTimer.singleShot(3000, loop.quit)
    loop.exec()
    assert predicate()


class Worker(QObject):
    progress = Signal(object)
    log = Signal(str)
    completed = Signal(object)
    finished = Signal()

    def __init__(self, request, calls, blocking=False):
        super().__init__()
        self.request = request
        self.calls = calls
        self.blocking = blocking
        self.cancelled = Event()

    def run(self):
        self.calls.append(self.request.url)
        if self.blocking:
            self.cancelled.wait(2)
        self.progress.emit(TaskProgress("下载", total_percent=60))
        self.progress.emit(TaskProgress("下载", total_percent=20))
        if self.cancelled.is_set():
            result = TaskResult(False, "取消", error_category="已取消")
        else:
            result = TaskResult(self.request.url != "fail", "完成", error_category="网络")
        self.completed.emit(result)
        self.finished.emit()

    def cancel(self):
        self.cancelled.set()


class Analyzer(QObject):
    log = Signal(str)
    completed = Signal(object)
    failed = Signal(str, str)
    finished = Signal()

    def __init__(self, request):
        super().__init__()
        self.request = request

    def run(self):
        from types import SimpleNamespace
        if self.request.url == "analysis-fail":
            self.failed.emit("网络错误", "无法分析")
        else:
            self.completed.emit(SimpleNamespace(title="分析后的标题", media_id="id", platform="YouTube"))
        self.finished.emit()

    def cancel(self):
        pass


def test_snapshot_and_serial_failure_continuation(queue, monkeypatch, tmp_path):
    calls = []
    request = DownloadRequest("fail", tmp_path)
    queue.add_request(request, "第一个", "YouTube")
    request.url = "ok"
    request.proxy.host = "changed"
    queue.add_request(request, "第二个", "YouTube")
    assert queue.items[0].request.url == "fail"
    assert queue.items[0].request.proxy.host != "changed"
    monkeypatch.setattr(batch_page, "make_worker", lambda req: Worker(req, calls))
    queue.start()
    wait_until(lambda: not queue.running and queue.thread is None)
    assert calls == ["fail", "ok"]
    assert [item.state for item in queue.items] == ["下载失败", "下载成功"]
    assert queue.items[0].percent == 60
    queue.retry()
    assert [item.state for item in queue.items] == ["等待下载", "下载成功"]
    queue.clear_completed()
    assert len(queue.items) == 1
    queue.table.selectRow(0)
    queue.remove_selected()
    assert not queue.items


def test_stop_preserves_waiting_tasks(queue, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(batch_page, "make_worker", lambda req: Worker(req, calls, True))
    for url in ("one", "two"):
        queue.add_request(DownloadRequest(url, tmp_path), url, "YouTube")
    queue.start()
    QTimer.singleShot(30, queue.stop)
    wait_until(lambda: queue.thread is None)
    assert calls == ["one"]
    assert [item.state for item in queue.items] == ["已取消", "等待下载"]


def test_all_pages_queue_without_analysis(page, monkeypatch):
    from PySide6.QtWidgets import QLayout
    target = batch_page.BatchPage()
    page.download_flow.queue = target
    page.media = None
    page.url_edit.setText("https://www.youtube.com/watch?v=test")
    request = DownloadRequest(page.url_edit.text(), Path("output"), media_title="旧标题", video_format_id="old")
    name = "_request_from_ui" if hasattr(page, "_request_from_ui") else "_request"
    monkeypatch.setattr(page, name, lambda **kwargs: request)
    page.add_queue_button.click()
    assert len(target.items) == 1
    assert target.items[0].title == request.url
    assert not target.items[0].request.media_title
    assert target.items[0].request.video_format_id is None
    assert any(layout.indexOf(page.url_edit) >= 0 and layout.indexOf(page.add_queue_button) >= 0 for layout in page.findChildren(QLayout))
    target.deleteLater()


def test_analysis_failure_skips_download_and_continues(queue, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(batch_page, "make_worker", lambda req: Worker(req, calls))
    for url in ("analysis-fail", "ok"):
        queue.add_request(DownloadRequest(url, tmp_path), url, "YouTube")
    queue.start()
    wait_until(lambda: not queue.running and queue.thread is None)
    assert calls == ["ok"]
    assert queue.items[0].state == "下载失败"
    assert "分析阶段" in queue.items[0].detail
    assert queue.items[1].title == "分析后的标题"


def test_analysis_handoff_cancel_does_not_download(queue, monkeypatch, tmp_path):
    from types import SimpleNamespace
    queue.add_request(DownloadRequest("ok", tmp_path), "ok", "YouTube")
    queue.active = queue.items[0]
    queue.worker = SimpleNamespace(request=queue.active.request)
    queue._analysis_complete(SimpleNamespace(title="标题"))
    queue.running = False
    calls = []
    monkeypatch.setattr(batch_page, "make_worker", lambda req: calls.append(req))
    queue._finished()
    assert not calls
    assert queue.items[0].state == "已取消"


def test_real_page_request_without_media(page, monkeypatch, tmp_path):
    target = batch_page.BatchPage()
    page.download_flow.queue = target
    page.media = None
    page.url_edit.setText("https://example.com/video")
    page.path_edit.setText(str(tmp_path))
    page.add_queue_button.click()
    assert len(target.items) == 1
    assert target.items[0].request.url == "https://example.com/video"
    target.deleteLater()


def test_duplicate_link_and_row_delete_restore_button(page, tmp_path):
    target = batch_page.BatchPage()
    page.download_flow.queue = target
    page.url_edit.setText("https://example.com/video?p=2")
    request = DownloadRequest(page.url_edit.text(), tmp_path)
    assert target.add_request(request, "title", "test")
    assert not page.add_queue_button.isEnabled()
    assert not target.add_request(request, "duplicate", "test")
    assert len(target.items) == 1
    page.url_edit.setText("https://example.com/video?p=3")
    assert page.add_queue_button.isEnabled()
    page.url_edit.setText("  https://example.com/video?p=2  ")
    assert not page.add_queue_button.isEnabled()
    target.table.cellWidget(0, 0).click()
    assert not target.items
    assert page.add_queue_button.isEnabled()
    target.deleteLater()


def test_folder_opens_actual_output_and_delete_keeps_files(queue, tmp_path, monkeypatch):
    actual = tmp_path / "YouTube" / "author"
    actual.mkdir(parents=True)
    output = actual / "video.mp4"
    output.write_bytes(b"video")
    queue.add_request(DownloadRequest("url", tmp_path), "title", "test")
    assert not queue.table.cellWidget(0, 5).findChild(QAction, "openFolder").isEnabled()
    queue.active = queue.items[0]
    queue._complete(TaskResult(True, "完成", output_path=output))
    queue.active = None
    queue.refresh()
    opened = []
    monkeypatch.setattr(batch_page.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    queue.table.cellWidget(0, 5).findChild(QAction, "openFolder").trigger()
    assert Path(opened[0]) == actual
    queue.table.cellWidget(0, 0).click()
    assert not queue.items
    assert output.exists()


def test_delete_waiting_row_preserves_active_task(queue, tmp_path):
    for url in ("one", "two", "three"):
        queue.add_request(DownloadRequest(url, tmp_path), url, "test")
    queue.active = queue.items[0]
    queue.refresh()
    assert not queue.table.cellWidget(0, 0).isEnabled()
    queue.remove_item(queue.active)
    assert len(queue.items) == 3
    queue.table.cellWidget(1, 0).click()
    assert [i.request.url for i in queue.items] == ["one", "three"]
    queue.table.cellWidget(1, 0).click()
    assert [i.request.url for i in queue.items] == ["one"]
    queue.active = None
