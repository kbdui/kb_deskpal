"""输入框附件在两个聊天窗口之间共享，文件读取不占用界面线程。"""

from pathlib import Path

from PySide6.QtCore import QObject, QThreadPool, Signal, Qt, QBuffer, QIODevice

from deskpal.conversation.extract import prepare
from deskpal.conversation.uploads import MAX_ONE, MAX_COUNT, Upload, UploadError, validate


class UploadDrafts(QObject):
    changed = Signal(str)
    loaded = Signal(int, str, object, str)
    notice = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.generation = 0
        self.files: dict[str, tuple[Upload, ...]] = {}
        self.busy: set[str] = set()
        self.loaded.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    def clear(self):
        self.generation += 1
        self.files.clear()
        self.busy.clear()

    def set(self, key, files):
        if files:
            self.files[key] = files
        else:
            self.files.pop(key, None)
        self.changed.emit(key)

    def add(self, key, files):
        try:
            merged = self.files.get(key, ()) + files
            validate(merged)
            if (
                sum(len(f.content) for batch in self.files.values() for f in batch)
                + sum(len(f.content) for f in files)
                > 48 * 1024 * 1024
            ):
                raise UploadError("附件草稿总量超过 48 MiB，请先发送或移除部分附件。")
            self.set(key, merged)
        except UploadError as error:
            self.notice.emit(str(error))

    def load(self, key, paths=(), image=None):
        if not key or not (paths or image is not None):
            return
        if key in self.busy:
            self.notice.emit("正在读取附件，请稍后再添加。")
            return
        if len(self.files.get(key, ())) + (len(paths) or 1) > MAX_COUNT:
            self.notice.emit("每条消息最多添加 4 个附件。")
            return
        generation = self.generation
        self.busy.add(key)
        self.changed.emit(key)

        def work():
            batch = []
            reason = ""
            try:
                if image is not None:
                    buffer = QBuffer()
                    buffer.open(QIODevice.WriteOnly)
                    if not image.save(buffer, "PNG"):
                        raise UploadError("剪贴板图片无法读取。")
                    batch.append(prepare("粘贴图片.png", bytes(buffer.data())))
                for path in paths:
                    source = Path(path)
                    if not source.is_file():
                        raise UploadError("请添加本机文件，不能上传文件夹。")
                    with source.open("rb") as stream:
                        batch.append(prepare(source.name, stream.read(MAX_ONE + 1)))
                    validate(tuple(batch))
            except UploadError as error:
                reason = str(error)
            except Exception:
                reason = "文件读取失败，请检查文件是否可访问。"
            try:
                self.loaded.emit(generation, key, tuple(batch), reason)
            except RuntimeError:
                pass  # 窗口已关闭

        QThreadPool.globalInstance().start(work)

    def _finish(self, generation, key, files, error):
        if generation != self.generation:
            return
        self.busy.discard(key)
        self.changed.emit(key)
        if error:
            self.notice.emit(error)
        else:
            self.add(key, files)
