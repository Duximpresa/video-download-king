import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication
from video_download_king.config import AppSettings, SettingsStore
from video_download_king.bilibili_page import BilibiliPage
from video_download_king.douyin_page import DouyinPage
from video_download_king.xiaohongshu_page import XiaohongshuPage
from video_download_king.main_window import MainWindow
from video_download_king.models import TaskResult


@pytest.fixture(params=[MainWindow, DouyinPage, BilibiliPage, XiaohongshuPage])
def page(request, tmp_path, monkeypatch):
    application = QApplication.instance() or QApplication([])
    monkeypatch.setattr(MainWindow, "_check_runtime", lambda self: None)
    monkeypatch.setattr(MainWindow, "_save_ui_settings", lambda self: None)
    monkeypatch.setattr(SettingsStore, "load", lambda self: AppSettings())
    widget = request.param() if request.param is MainWindow else request.param(AppSettings(), SettingsStore(tmp_path / "settings.json"))
    yield widget
    widget.thread = None
    widget.deleteLater()
    application.processEvents()


def test_handoff_waits_for_thread_cleanup(page, monkeypatch):
    calls = []
    def analyze():
        page.thread = object()
        page.download_flow.started(True)
    def download():
        assert page.thread is None
        calls.append("download")
        page.thread = object()
        page.download_flow.started(False)
    monkeypatch.setattr(page, "_analyze", analyze)
    monkeypatch.setattr(page, "_download", download)
    page.analyze_download_button.click()
    page.download_flow.analysis_complete()
    assert calls == []
    assert not page.analyze_download_button.isEnabled()
    page._thread_finished()
    assert calls == ["download"]
    assert "正在下载" in page.download_status_label.text()


@pytest.mark.parametrize("outcome", ["failure", "cancel", "url_changed"])
def test_no_download_after_failure_cancel_or_url_change(page, monkeypatch, outcome):
    calls = []
    monkeypatch.setattr(page, "_analyze", lambda: setattr(page, "thread", object()))
    monkeypatch.setattr(page, "_download", lambda: calls.append(True))
    page.analyze_download_button.click()
    page.download_flow.analysis_complete()
    if outcome == "failure":
        page.download_flow.analysis_failed("网络错误")
    elif outcome == "cancel":
        page.download_flow.cancel()
    else:
        page.url_edit.setText("changed")
    page._thread_finished()
    assert not calls


def test_persistent_download_result(page):
    page.download_flow.download_complete(TaskResult(success=True, message="完成"))
    page._thread_finished()
    assert page.download_status_label.text() == "下载状态：下载成功"
    page.download_flow.download_complete(TaskResult(success=False, message="网络中断", error_category="网络错误"))
    page._thread_finished()
    assert page.download_status_label.text() == "下载状态：下载失败"

def test_url_row_has_three_download_actions(page):
    from PySide6.QtWidgets import QGridLayout
    row = next(layout for layout in page.findChildren(QGridLayout)
               if layout.indexOf(page.analyze_button) >= 0)
    buttons = [row.itemAtPosition(0, column).widget() for column in (3, 4, 5)]
    assert buttons == [page.analyze_button, page.download_button, page.analyze_download_button]
    assert [button.text() for button in buttons] == ["分析", "下载", "分析后下载"]
    assert not page.download_button.isEnabled()
    page.media = object()
    page._set_busy(False, "分析成功")
    assert all(button.isEnabled() for button in buttons)
