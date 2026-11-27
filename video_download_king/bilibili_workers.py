from __future__ import annotations

from PySide6.QtCore import QObject, Signal, Slot

from .bilibili import BilibiliService
from .duplicates import DuplicateDownloadWorker, staged_download
from .errors import categorize_error
from .models import BilibiliDownloadRequest, TaskResult
from .processes import ProcessCancelled


class BilibiliAnalyzeWorker(QObject):
    log = Signal(str)
    completed = Signal(object)
    failed = Signal(str, str)
    finished = Signal()

    def __init__(self, request: BilibiliDownloadRequest) -> None:
        super().__init__(); self.request=request; self.service=BilibiliService()

    @Slot()
    def run(self) -> None:
        try: self.completed.emit(self.service.analyze(self.request,self.log.emit))
        except ProcessCancelled: self.failed.emit("已取消","任务已取消")
        except Exception as exc: self.failed.emit(categorize_error(str(exc)),str(exc))
        finally: self.finished.emit()

    @Slot()
    def cancel(self) -> None: self.service.cancel()


class BilibiliDownloadWorker(DuplicateDownloadWorker):
    log = Signal(str)
    progress = Signal(object)
    completed = Signal(object)
    finished = Signal()

    def __init__(self, request: BilibiliDownloadRequest) -> None:
        super().__init__(); self.request=request; self.service=BilibiliService(); self._last=0.0

    @Slot()
    @staged_download
    def run(self) -> None:
        try:
            def progress(item):
                if item.total_percent is not None: self._last=max(self._last,item.total_percent); item.total_percent=self._last
                self.progress.emit(item)
            files=self.service.download(self.request,progress,self.log.emit)
            files=self.publish(files)
            self.completed.emit(TaskResult(True,self.publication_message,files[0] if files else None,files))
        except ProcessCancelled: self.completed.emit(TaskResult(False,"任务已取消",error_category="已取消"))
        except Exception as exc: self.completed.emit(TaskResult(False,str(exc),error_category=categorize_error(str(exc))))
        finally: self.finished.emit()

    @Slot()
    def cancel(self) -> None:
        self.cancel_duplicate()
        self.service.cancel()
