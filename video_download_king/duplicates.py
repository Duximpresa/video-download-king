from __future__ import annotations

import shutil
import tempfile
from functools import wraps
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QMessageBox

from .processes import ProcessCancelled


def publish_files(files, staging, destination, decide, *, gallery=False):
    """Ask once for the task, then publish verified files on the same filesystem."""
    files = list(files)
    if not files:
        return [], False
    album = files[0].parent if gallery and len({p.parent for p in files}) == 1 else None
    sources = [album] if album else files
    targets = [destination / p.relative_to(staging) for p in sources]
    conflicts = [p for p in targets if p.exists()]
    action = decide({"paths": conflicts, "gallery": bool(album)}) if conflicts else "overwrite"
    if action == "cancel":
        raise ProcessCancelled("任务已取消")
    if action not in {"skip", "overwrite", "keep"}:
        raise ValueError("未知重复文件处理方式")
    if action == "skip" and album and conflicts:
        target = targets[0]
        return (sorted(p for p in target.rglob("*") if p.is_file()) if target.is_dir() else [target]), True
    if action == "keep" and conflicts:
        if album:
            target = targets[0]
            index = 1
            while target.with_name(f"{target.name} ({index})").exists():
                index += 1
            targets = [target.with_name(f"{target.name} ({index})")]
        else:
            # Keep media and its subtitles/cover under the same renamed stem.
            media_stems = [p.stem for p in files if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".opus", ".wav"}]
            def renamed(path, index):
                stem = next((s for s in sorted(media_stems, key=len, reverse=True)
                             if path.name.startswith(s + ".") or path.name.startswith(s + "_")), path.stem)
                return path.with_name(f"{stem} ({index}){path.name[len(stem):]}")
            index = 1
            while any(renamed(p, index).exists() for p in targets):
                index += 1
            targets = [renamed(p, index) for p in targets]
    moved = []
    backups = []
    output = []
    skipped = False
    backup_dir = staging / ".replaced"
    try:
        for source, target in zip(sources, targets):
            if action == "skip" and target.exists():
                output.append(target)
                skipped = True
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                if source.is_dir() != target.is_dir():
                    raise ValueError(f"文件与目录类型冲突，无法覆盖：{target}")
                backup_dir.mkdir(exist_ok=True)
                backup = backup_dir / str(len(backups))
                target.replace(backup)
                backups.append((backup, target))
            source.replace(target)
            moved.append((target, source))
            output.append(target)
    except Exception:
        for target, source in reversed(moved):
            target.replace(source)
        for backup, target in reversed(backups):
            backup.replace(target)
        raise
    if album:
        output = [output[0] / p.relative_to(album) for p in files]
    return output, skipped


def staged_download(run):
    @wraps(run)
    def wrapped(self):
        destination = self.request.output_dir
        try:
            destination.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".vdk-pending-", dir=destination))
        except Exception as exc:
            from .models import TaskResult
            self.completed.emit(TaskResult(False, str(exc), error_category="文件保存"))
            self.finished.emit()
            return
        self._destination = destination
        self._staging = staging
        self._published = False
        self.request.output_dir = staging
        try:
            return run(self)
        finally:
            self.request.output_dir = destination
            if self._published or not any(p.is_file() for p in staging.rglob("*")):
                shutil.rmtree(staging, ignore_errors=True)
            else:
                self.log.emit(f"任务未完成，已下载的源文件保留在：{staging}")
    return wrapped


class DuplicateDownloadWorker(QObject):
    duplicate_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self._duplicate_event = Event()
        self._duplicate_action = "cancel"
        self._duplicate_cancelled = False
        self.publication_message = "下载完成"

    def _decide_duplicate(self, info):
        if self._duplicate_cancelled:
            raise ProcessCancelled("任务已取消")
        self._duplicate_event.clear()
        self.duplicate_requested.emit(info)
        while not self._duplicate_event.wait(0.1):
            if self._duplicate_cancelled:
                return "cancel"
        return "cancel" if self._duplicate_cancelled else self._duplicate_action

    def resolve_duplicate(self, action):
        self._duplicate_action = action
        self._duplicate_event.set()

    def cancel_duplicate(self):
        self._duplicate_cancelled = True
        self._duplicate_event.set()

    def publish(self, files, *, gallery=False):
        if self._duplicate_cancelled:
            raise ProcessCancelled("任务已取消")
        result, skipped = publish_files(files, self._staging, self._destination,
                                       self._decide_duplicate, gallery=gallery)
        self._published = True
        self.publication_message = "已跳过重复文件" if skipped else "下载完成"
        self.log.emit(self.publication_message)
        return result


class DuplicatePrompt(QObject):
    def __init__(self, parent, worker):
        super().__init__(parent)
        self.worker = worker
        worker.duplicate_requested.connect(self.ask)
        worker.finished.connect(self.deleteLater)

    @Slot(object)
    def ask(self, info):
        if self.worker._duplicate_cancelled:
            self.worker.resolve_duplicate("cancel")
            return
        paths = info["paths"]
        box = QMessageBox(self.parent())
        box.setWindowTitle("发现重复下载")
        box.setIcon(QMessageBox.Question)
        text = "已有同名图片合集，本次选择统一应用于整个合集。" if info["gallery"] else f"发现 {len(paths)} 个同名文件，本次选择统一应用于本任务的所有重复文件。"
        box.setText(text)
        box.setInformativeText("跳过：保留已有内容\n覆盖：用本次下载替换已有内容\n保留两份：追加序号另存")
        box.setDetailedText("\n".join(str(p) for p in paths))
        skip = box.addButton("跳过", QMessageBox.RejectRole)
        overwrite = box.addButton("覆盖", QMessageBox.DestructiveRole)
        keep = box.addButton("保留两份", QMessageBox.AcceptRole)
        cancel = box.addButton("取消任务", QMessageBox.RejectRole)
        box.setDefaultButton(skip)
        box.setEscapeButton(cancel)
        box.exec()
        action = {skip: "skip", overwrite: "overwrite", keep: "keep"}.get(box.clickedButton(), "cancel")
        self.worker.resolve_duplicate(action)
