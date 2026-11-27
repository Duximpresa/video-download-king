from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QComboBox, QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout

from .ytdlp_versions import VersionWorker


class YtDlpVersionsDialog(QDialog):
    def __init__(self, proxy, timeout, parent=None):
        super().__init__(parent)
        self.setWindowTitle("yt-dlp 版本管理")
        self.resize(520, 320)
        self.proxy, self.timeout = proxy, timeout
        self.thread = None
        self.worker = None
        self.current = QLabel("当前版本：正在读取…")
        self.versions = QComboBox()
        self.update_button = QPushButton("一键更新到最新稳定版（保留旧版本）")
        self.switch_button = QPushButton("使用选中的历史版本")
        self.status = QLabel("历史版本指本机更新或切换时保留的版本。操作立即生效，无需另行保存。")
        self.status.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.close_button = QPushButton("关闭")
        layout = QVBoxLayout(self)
        for widget in (self.current, self.update_button, self.versions, self.switch_button, self.progress, self.status, self.close_button):
            layout.addWidget(widget)
        self.update_button.clicked.connect(lambda: self.start("update"))
        self.switch_button.clicked.connect(lambda: self.start("switch"))
        self.close_button.clicked.connect(self.reject)
        self.update_button.setEnabled(False)
        self.switch_button.setEnabled(False)
        QTimer.singleShot(0, lambda: self.start("refresh"))

    def start(self, action):
        if self.thread:
            return
        self.thread = QThread(self)
        self.worker = VersionWorker(action, self.proxy, self.timeout, self.versions.currentData() or "")
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.status.setText)
        self.worker.failed.connect(self.status.setText)
        self.worker.completed.connect(self.completed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.finished_work)
        self.thread.finished.connect(self.thread.deleteLater)
        for widget in (self.update_button, self.switch_button, self.versions, self.close_button):
            widget.setEnabled(False)
        self.progress.setRange(0, 0)
        self.status.setText("正在处理，请稍候…")
        self.thread.start()

    def completed(self, result):
        current, entries = result
        self.current.setText(f"当前版本：{current}")
        self.versions.clear()
        for label, filename in entries:
            self.versions.addItem(label, filename)
        self.status.setText("操作完成。更新或切换立即生效；重新分析视频后再下载。历史版本保存在 runtime/yt-dlp/versions。")

    def finished_work(self):
        self.thread = self.worker = None
        self.update_button.setEnabled(True)
        self.versions.setEnabled(True)
        self.switch_button.setEnabled(self.versions.count() > 0)
        self.close_button.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)

    def reject(self):
        if not self.thread:
            super().reject()

    def closeEvent(self, event):
        if self.thread:
            event.ignore()
        else:
            super().closeEvent(event)
