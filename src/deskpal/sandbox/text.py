"""File broker for the two Windows text tools. Only bytes enter the guest."""
from collections.abc import Callable, Mapping
import struct
from threading import Event
from typing import Any

from .errors import IsolationError
from . import process
from .workspace import WorkspaceSandbox

_HEADER = struct.Struct("<6I")
_NONE = 0xFFFFFFFF
_CAP = 1 << 20


class TextBroker:
    def __init__(self, workspace: WorkspaceSandbox, cancelled: Callable[[str], bool]):
        self.workspace = workspace
        self.cancelled = cancelled
        self._stop = Event()

    def stop(self) -> None:
        self._stop.set()

    def check_active(self, task: str) -> None:
        if self._stop.is_set() or self.cancelled(task):
            raise IsolationError("任务已停止，未提交本次文件操作。")

    def _call(self, task, op, data, query="", offset=0, limit=4000):
        encoded = query.encode("utf-8")
        if not 0 <= offset < _NONE or not 1 <= limit <= 8000 or len(query) > 256:
            raise ValueError("Invalid page")
        request = _HEADER.pack(op, len(data), len(encoded), offset, limit, len(query))
        result = process.execute(request + data + encoded, lambda: self.check_active(task))
        if len(result) < _HEADER.size:
            raise IsolationError("文件处理结果不完整。")
        code, total, start, match, lo, hi = _HEADER.unpack_from(result)
        if code == 1:
            raise UnicodeError("Invalid UTF-8")
        if code == 2:
            raise ValueError("Invalid page or size")
        if code or hi < lo or hi > len(data) or _HEADER.size + hi - lo > len(result):
            raise IsolationError("文件处理结果无效。")
        payload = result[_HEADER.size:_HEADER.size + hi - lo]
        return total, start, match, lo, hi, payload

    def read(self, task: str, args: Mapping[str, Any]):
        self.check_active(task)
        data = self.workspace.read_bytes(args["path"], broker_limit=_CAP)
        query = args.get("query", "")
        offset = args.get("offset", 0)
        limit = max(len(query), args.get("limit", 4000))
        total, start, match, lo, hi, raw = self._call(task, 0, data, query, offset, limit)
        if not start <= total <= len(data) or hi - lo > 4 * limit or raw != data[lo:hi]:
            raise IsolationError("读取范围校验失败。")
        if query and match == _NONE:
            return dict(found=False, total_chars=total, next_offset=None)
        text = raw.decode("utf-8")
        end = start + len(text)
        if start < offset or end != min(start + limit, total) or (not query and start != offset):
            raise IsolationError("分页结果校验失败。")
        if total <= 4000 and len(args) == 1:
            return text
        result = dict(text=text, offset=start, total_chars=total, next_offset=end if end < total else None)
        if query:
            if not start <= match < end or not text.startswith(query, match - start):
                raise IsolationError("搜索结果校验失败。")
            result.update(found=True, match_offset=match, next_search_offset=match + len(query))
        return result

    def write(self, task: str, args: Mapping[str, Any], authorize: Callable[[], None]):
        self.check_active(task)
        path, text = args["path"], args["text"]
        self.workspace.resolve_path(path, for_write=True)
        if len(text) > min(self.workspace.max_file_bytes, _CAP):
            raise ValueError("File too large")
        _, _, _, lo, _, encoded = self._call(task, 1, text.encode("utf-32-le"))
        if lo or len(encoded) > _CAP or encoded.decode("utf-8") != text:
            raise IsolationError("写入内容与已批准的原文不一致。")

        def before_publish():
            authorize()
            self.check_active(task)

        # Worker exits and the job is reaped before any mutation begins.
        before_publish()
        return self.workspace.write_bytes(path, encoded, overwrite=args.get("overwrite", False),
                                          before_publish=before_publish)
