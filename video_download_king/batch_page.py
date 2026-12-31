"""In-memory download queue using the existing platform workers."""
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from PySide6.QtCore import QThread, Qt, Signal, QTimer, QUrl, QSize
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView, QPlainTextEdit, QMessageBox, QStyle, QLineEdit, QToolButton)

from .models import DownloadRequest, DouyinDownloadRequest, BilibiliDownloadRequest, XiaohongshuDownloadRequest, TaskResult
from .workers import DownloadWorker, AnalyzeWorker
from .douyin_workers import DouyinDownloadWorker, DouyinAnalyzeWorker
from .bilibili_workers import BilibiliDownloadWorker, BilibiliAnalyzeWorker
from .xiaohongshu_workers import XiaohongshuDownloadWorker, XiaohongshuAnalyzeWorker
from .duplicates import DuplicatePrompt, DuplicateDownloadWorker


@dataclass
class QueueItem:
    request: object
    title: str
    platform: str
    state: str = "等待下载"
    percent: int = 0
    detail: str = ""
    output_directory: Path | None = None


def link_key(text):
    """Compare pasted URLs without resolving redirects or dropping meaningful queries."""
    text = text.strip()
    match = re.search(r"https?://[^\s<>]+", text, re.IGNORECASE)
    if match:
        text = match.group().rstrip("，。；！、）)]}")
    try:
        parts = urlsplit(text)
    except ValueError:
        return text
    if parts.netloc:
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))
    return text


def make_worker(request):
    for request_type, worker_type in (
        (DownloadRequest, DownloadWorker), (DouyinDownloadRequest, DouyinDownloadWorker),
        (BilibiliDownloadRequest, BilibiliDownloadWorker), (XiaohongshuDownloadRequest, XiaohongshuDownloadWorker),
    ):
        if isinstance(request, request_type):
            return worker_type(request)
    raise ValueError("不支持的下载任务")


def make_analysis_worker(request):
    for request_type, worker_type in (
        (DownloadRequest, AnalyzeWorker), (DouyinDownloadRequest, DouyinAnalyzeWorker),
        (BilibiliDownloadRequest, BilibiliAnalyzeWorker), (XiaohongshuDownloadRequest, XiaohongshuAnalyzeWorker),
    ):
        if isinstance(request, request_type):
            return worker_type(request)
    raise ValueError("不支持的分析任务")


def apply_analysis(request, media):
    if isinstance(request, DownloadRequest):
        for target, source in (("media_title", "title"), ("media_id", "media_id"),
                               ("media_channel", "channel"), ("media_upload_date", "upload_date"),
                               ("media_platform", "platform")):
            setattr(request, target, getattr(media, source, ""))
    else:
        request.media = media
    if isinstance(request, BilibiliDownloadRequest):
        request.selected_pages = [p.page for p in media.parts if p.selected]
        if not request.selected_pages and media.parts:
            request.selected_pages = [media.parts[0].page]
    return request


class BatchPage(QWidget):
    cancel_requested = Signal()
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.items = []
        self.thread = None
        self.worker = None
        self.active = None
        self.running = False
        self.can_start = lambda: True
        root = QVBoxLayout(self)
        root.addWidget(QLabel("粘贴链接即可加入队列，执行时逐项自动分析并下载；队列仅在本次运行中保留。"))
        controls = QHBoxLayout()
        self.start_button = QPushButton("开始队列")
        self.stop_button = QPushButton("停止队列")
        self.retry_button = QPushButton("重试失败 / 已取消")
        self.remove_button = QPushButton("移除选中")
        self.clear_button = QPushButton("清除已完成")
        for button, callback in ((self.start_button, self.start), (self.stop_button, self.stop),
                                 (self.retry_button, self.retry), (self.remove_button, self.remove_selected),
                                 (self.clear_button, self.clear_completed)):
            controls.addWidget(button)
            button.clicked.connect(callback)
        root.addLayout(controls)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["", "平台", "链接 / 任务", "状态", "进度", "保存目录", "详情"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.table.setColumnWidth(0, 30)
        root.addWidget(self.table, 1)
        self.summary = QLabel()
        root.addWidget(self.summary)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        root.addWidget(self.log)
        self.refresh()

    def contains_url(self, url):
        key = link_key(url)
        return any(link_key(item.request.url) == key for item in self.items)

    def add_request(self, request, title, platform):
        if self.contains_url(request.url):
            return False
        self.items.append(QueueItem(deepcopy(request), title, platform))
        self.refresh()
        return True

    def refresh(self):
        self.table.setRowCount(len(self.items))
        for row, item in enumerate(self.items):
            for col, value in enumerate((item.platform, item.title, item.state,
                                         f"{item.percent}%", str(item.output_directory or item.request.output_dir), item.detail), start=1):
                cell = QTableWidgetItem("" if col == 5 else value)
                cell.setToolTip(value)
                self.table.setItem(row, col, cell)
            link = QLineEdit(str(item.output_directory or item.request.output_dir))
            link.setReadOnly(True)
            link.setObjectName("queueDirectory")
            link.setToolTip(link.text())
            link.setStyleSheet("QLineEdit#queueDirectory { border: none; border-radius: 0; background: transparent; padding: 0 3px; min-height: 0; }")
            link.setCursorPosition(0)
            self.table.item(row, 2).setToolTip(f"{item.title}\n{item.request.url}")
            folder = link.addAction(self.style().standardIcon(QStyle.SP_DirOpenIcon), QLineEdit.TrailingPosition)
            folder.setObjectName("openFolder")
            folder.setText("打开下载文件夹")
            folder.setToolTip(str(item.output_directory) if item.output_directory else "下载完成后可打开文件夹")
            folder.setVisible(item.output_directory is not None)
            folder.setEnabled(item.output_directory is not None)
            folder.triggered.connect(lambda checked=False, target=item: self.open_output(target))
            self.table.setCellWidget(row, 5, link)
            delete = QToolButton()
            delete.setObjectName("removeTask")
            delete.setIcon(self.style().standardIcon(QStyle.SP_LineEditClearButton))
            delete.setIconSize(QSize(14, 14))
            delete.setAutoRaise(True)
            delete.setAccessibleName("删除任务")
            delete.setStyleSheet("QToolButton { border: none; background: transparent; padding: 0; } QToolButton:hover { background: #e8edf3; }")
            delete.setToolTip("删除此任务（不删除已下载文件）" if item is not self.active else "当前任务运行中，请先停止队列")
            delete.setEnabled(item is not self.active)
            delete.clicked.connect(lambda checked=False, target=item: self.remove_item(target))
            self.table.setCellWidget(row, 0, delete)
        pending = sum(i.state == "等待下载" for i in self.items)
        success = sum(i.state in ("下载成功", "已跳过") for i in self.items)
        failed = sum(i.state == "下载失败" for i in self.items)
        self.summary.setText(f"共 {len(self.items)} 项 · 等待 {pending} · 完成 {success} · 失败 {failed}")
        busy = self.thread is not None or self.running
        self.start_button.setEnabled(not busy and pending > 0)
        self.stop_button.setEnabled(busy)
        self.retry_button.setEnabled(not busy and any(i.state in ("下载失败", "已取消") for i in self.items))
        self.remove_button.setEnabled(not busy)
        self.clear_button.setEnabled(not busy)
        self.changed.emit()

    def start(self):
        if self.thread or self.running:
            return
        if not self.can_start():
            QMessageBox.information(self, "请稍候", "请等待各页面当前任务结束后再启动批量下载。")
            return
        self.running = True
        self._next()

    def _next(self):
        if not self.running or self.thread:
            return
        self.active = next((i for i in self.items if i.state == "等待下载"), None)
        if self.active is None:
            self.running = False
            self.refresh()
            return
        self.active.state = "正在分析"
        self.active.percent = 0
        self.log.appendPlainText(f"开始：{self.active.title}")
        try:
            worker = make_analysis_worker(deepcopy(self.active.request))
        except Exception as exc:
            self._complete(TaskResult(False, str(exc), error_category="启动失败"))
            self.active = None
            QTimer.singleShot(0, self._next)
            return
        self._start_worker(worker, analyzing=True)

    def _start_worker(self, worker, analyzing=False):
        self.worker = worker
        thread = QThread(self)
        self.thread = thread
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        self.cancel_requested.connect(worker.cancel, Qt.DirectConnection)
        if hasattr(worker, "progress"):
            worker.progress.connect(self._progress)
        worker.log.connect(self.log.appendPlainText)
        if analyzing:
            worker.completed.connect(self._analysis_complete)
            worker.failed.connect(self._analysis_failed)
        else:
            worker.completed.connect(self._complete)
        if isinstance(worker, DuplicateDownloadWorker):
            DuplicatePrompt(self, worker)
        if hasattr(worker, "gpu_fallback_requested"):
            worker.gpu_fallback_requested.connect(self._gpu_fallback)
        if hasattr(worker, "engine_fallback_requested"):
            worker.engine_fallback_requested.connect(self._engine_fallback)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(self._finished)
        thread.finished.connect(thread.deleteLater)
        self.refresh()
        thread.start()

    def _analysis_complete(self, media):
        if self.active is None:
            return
        self._prepared_request = apply_analysis(deepcopy(self.worker.request), media)
        self.active.title = media.title
        self.active.state = "分析完成"
        self.active.detail = "等待启动下载"
        self.refresh()

    def _analysis_failed(self, category, message):
        self._complete(TaskResult(False, "分析阶段：" + message, error_category=category))

    def _progress(self, progress):
        if self.active is None:
            return
        if progress.total_percent is not None:
            self.active.percent = max(self.active.percent, min(100, int(progress.total_percent)))
        self.active.detail = " ".join(v for v in (progress.stage, progress.current_item, progress.speed, progress.message) if v)
        self.refresh()

    def _complete(self, result):
        if self.active is None:
            return
        if result.success:
            self.active.state = "已跳过" if "跳过" in result.message else "下载成功"
            self.active.percent = 100
        else:
            self.active.state = "已取消" if result.error_category == "已取消" else "下载失败"
        self.active.output_directory = result.output_directory if result.success else None
        paths = result.output_files or ([result.output_path] if result.output_path else [])
        self.active.detail = result.message + ("\n" + "\n".join(map(str, paths)) if paths else "")
        self.log.appendPlainText(f"{self.active.title}：{self.active.state} · {self.active.detail}")
        self.refresh()

    def _finished(self):
        if self.active and self.active.state in ("正在下载", "正在分析"):
            self._complete(TaskResult(False, "任务未返回结果", error_category="任务异常"))
        self.thread = None
        self.worker = None
        if self.active and self.active.state == "分析完成":
            if self.running:
                self.active.state = "正在下载"
                try:
                    self._start_worker(make_worker(self._prepared_request))
                    return
                except Exception as exc:
                    self._complete(TaskResult(False, str(exc), error_category="启动失败"))
            else:
                self._complete(TaskResult(False, "任务已取消", error_category="已取消"))
        self.active = None
        self.refresh()
        if self.running:
            self._next()

    def stop(self):
        self.running = False
        if self.worker:
            self.cancel_requested.emit()
        self.refresh()

    def retry(self):
        if self.thread or self.running:
            return
        for item in self.items:
            if item.state in ("下载失败", "已取消"):
                item.state, item.percent, item.detail = "等待下载", 0, ""
        self.refresh()

    def remove_item(self, item):
        if item is self.active:
            return
        self.items = [candidate for candidate in self.items if candidate is not item]
        self.refresh()

    def open_output(self, item):
        path = item.output_directory
        if path is None:
            return
        if not path.is_dir():
            QMessageBox.warning(self, "目录不存在", f"下载目录已移动或删除：{path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
            QMessageBox.warning(self, "无法打开目录", str(path))

    def remove_selected(self):
        if self.thread or self.running:
            return
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        self.items = [item for row, item in enumerate(self.items) if row not in rows]
        self.refresh()

    def clear_completed(self):
        if self.thread or self.running:
            return
        self.items = [i for i in self.items if i.state not in ("下载成功", "已跳过")]
        self.refresh()

    def _gpu_fallback(self, diagnostic):
        allowed = self.running and QMessageBox.question(self, "GPU 转码失败", diagnostic + "\n是否改用 CPU 继续？", QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes
        if self.worker:
            self.worker.resolve_gpu_fallback(allowed)

    def _engine_fallback(self, target, diagnostic):
        allowed = self.running and QMessageBox.question(self, "下载引擎失败", diagnostic + f"\n是否切换到 {target} 继续？", QMessageBox.Yes | QMessageBox.No) == QMessageBox.Yes
        if self.worker:
            self.worker.resolve_engine_fallback(allowed)

    def shutdown(self):
        self.stop()
        if self.thread:
            self.thread.quit()
            return self.thread.wait(3000)
        return True
