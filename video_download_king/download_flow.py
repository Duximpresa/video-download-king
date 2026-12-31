"""Shared analysis-to-download handoff and persistent task status."""
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QLabel, QPushButton, QLayout, QMessageBox


class DownloadFlow(QObject):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.pending = False
        self.ready = False
        self.url = ""
        self.analysis_url = None
        self._queue = None
        page.add_queue_button = QPushButton("加入下载队列", page)
        page.add_queue_button.clicked.connect(self.add_to_queue)
        page.analyze_download_button = QPushButton("分析后下载", page)
        page.analyze_download_button.setToolTip("分析成功后，按当前选项和分析后的默认版本立即下载")
        page.analyze_download_button.clicked.connect(self.analyze_download)
        page.download_status_label = QLabel("下载状态：未开始", page)
        page.download_status_label.setWordWrap(True)
        for layout in page.findChildren(QLayout):
            if layout.indexOf(page.analyze_button) >= 0:
                layout.addWidget(page.analyze_download_button, 0, 5)
                layout.addWidget(page.add_queue_button, 0, 6)
            index = layout.indexOf(page.progress_label)
            if index >= 0:
                layout.insertWidget(index, page.download_status_label)
        page.cancel_requested.connect(self.cancel)
        page.url_edit.textChanged.connect(self.update_queue_button)

    @property
    def queue(self):
        return self._queue

    @queue.setter
    def queue(self, queue):
        if self._queue is not None:
            self._queue.changed.disconnect(self.update_queue_button)
        self._queue = queue
        if queue is not None:
            queue.changed.connect(self.update_queue_button)
        self.update_queue_button()

    def update_queue_button(self):
        duplicate = self.queue is not None and self.queue.contains_url(self.page.url_edit.text())
        self.page.add_queue_button.setEnabled(not duplicate)
        self.page.add_queue_button.setToolTip("此链接已在下载队列中" if duplicate else "将当前链接加入下载队列")

    def status(self, text, color="#687386"):
        self.page.download_status_label.setText("下载状态：" + text)
        self.page.download_status_label.setStyleSheet(f"color: {color}; font-weight: bold")

    def analyze_download(self):
        if self.page.thread:
            return
        self.pending = True
        self.ready = False
        self.url = self.page.url_edit.text()
        self.page._analyze()
        if self.page.thread is None:
            self.pending = False

    def started(self, analyzing):
        self.page.analyze_download_button.setEnabled(False)
        self.ready = False
        if analyzing:
            self.analysis_url = self.page.url_edit.text()
            self.status("正在分析，成功后自动下载" if self.pending else "正在分析")
        else:
            self.pending = False
            self.status("正在下载", "#2563eb")

    def analysis_complete(self):
        self.ready = True
        self.status("分析成功，等待下载")

    def analysis_failed(self, category):
        self.pending = False
        self.ready = False
        self.status("分析已取消" if category == "已取消" else "分析失败，未下载", "#b45309")

    def cancel(self):
        self.pending = False
        self.ready = False

    def thread_finished(self):
        self.page.analyze_download_button.setEnabled(True)
        proceed = self.pending and self.ready
        self.pending = False
        self.ready = False
        if proceed:
            if self.page.url_edit.text() != self.url:
                self.status("链接已更改，请重新分析", "#b45309")
                return
            self.page._download()
            if self.page.thread is None:
                self.status("未启动下载，请检查下载选项", "#b45309")

    def download_complete(self, result):
        if result.success:
            if "跳过" in result.message:
                self.status("已跳过（文件已存在）", "#b45309")
            else:
                self.status("下载成功", "#15803d")
        elif result.error_category == "已取消":
            self.status("已取消", "#b45309")
        else:
            self.status("下载失败", "#dc2626")
        self.page.download_status_label.setToolTip(result.message)

    def download_allowed(self):
        if self.queue and (self.queue.running or self.queue.thread):
            QMessageBox.information(self.page, "批量下载运行中", "请先停止队列，或将此任务加入队列。")
            return False
        return True

    def add_to_queue(self):
        if self.queue is None or self.queue.contains_url(self.page.url_edit.text()):
            self.update_queue_button()
            return
        if self.page.thread:
            QMessageBox.information(self.page, "请稍候", "请等待当前任务结束后再加入队列。")
            return
        try:
            factory = getattr(self.page, "_request_from_ui", None) or self.page._request
            request = factory(for_queue=True)
            request = prepare_queue_request(request)
        except ValueError as exc:
            QMessageBox.warning(self.page, "无法加入队列", str(exc))
            return
        from .models import DownloadRequest, DouyinDownloadRequest, BilibiliDownloadRequest
        platform = ((request.media_platform or "单链接") if isinstance(request, DownloadRequest) else
                    "抖音" if isinstance(request, DouyinDownloadRequest) else
                    "B站" if isinstance(request, BilibiliDownloadRequest) else "小红书")
        self.queue.add_request(request, request.url, platform)
        self.status(f"已加入下载队列（共 {len(self.queue.items)} 项）", "#2563eb")


def prepare_queue_request(request):
    """Drop selections and metadata belonging to previously analyzed links."""
    from copy import deepcopy
    from .models import DownloadRequest, BilibiliDownloadRequest, DouyinDownloadRequest, XiaohongshuDownloadRequest
    request = deepcopy(request)
    if isinstance(request, DownloadRequest):
        for field in ("media_title", "media_id", "media_channel", "media_upload_date", "media_platform"):
            setattr(request, field, "")
        request.video_format_id = request.audio_format_id = None
        request.subtitle_selections = []
        request.download_subtitles = False
        if request.mode == "advanced":
            request.mode = "video_audio"
    else:
        request.media = None
    if isinstance(request, BilibiliDownloadRequest):
        request.selected_pages = []
        request.selected_subtitles = []
        request.video_quality = request.audio_quality = None
    if isinstance(request, DouyinDownloadRequest) and (not request.quality or request.quality.startswith("asset:")):
        request.quality = "highest"
    if isinstance(request, XiaohongshuDownloadRequest) and (not request.video_preference or request.video_preference.startswith("asset:")):
        request.video_preference = "resolution"
    return request
