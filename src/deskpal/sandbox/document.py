"""Only bytes and bounded document selectors cross the fixed worker boundary."""
from collections.abc import Callable
import json
import struct

from deskpal._limits import MAX_DOCUMENT_BYTES
from .errors import IsolationError
from .process import execute

FORMATS = {".pdf", ".docx", ".xlsx"}


def extract_document(blob: bytes, ext: str, mode: str, check: Callable[[], None], **options) -> dict:
    if not blob or len(blob) > MAX_DOCUMENT_BYTES or ext not in FORMATS:
        raise IsolationError("只支持非空的 Word、Excel 和 PDF 文件，单份最多 10 MiB。")
    fields = {".docx": {"section"}, ".pdf": {"page", "end_page"}, ".xlsx": {"sheet", "cell_range"}}
    if mode not in {"overview", "read", "search", "table"} or (
        mode == "table" and ext != ".xlsx"
    ):
        raise IsolationError("该文档不支持此操作。")
    allowed = {"offset"} if mode == "overview" else fields[ext] | {"offset", "limit", "query", "hits"}
    if options.keys() - allowed:
        raise IsolationError("阅读参数与格式不符，请先查看概览，再按页、章节或单元格读取。")
    meta = json.dumps(dict(options, ext=ext, mode=mode), ensure_ascii=False).encode()
    frame = struct.pack("<II", len(meta), len(blob)) + meta + blob
    output_size = (2 << 20) if mode == "table" else 65536
    reply = execute(frame.ljust(output_size + 4, b"\0"), check, document_job=True)
    size, = struct.unpack_from("<I", reply)
    if not 0 < size <= min(len(reply)-4, output_size):
        raise IsolationError("文档读取结果长度异常。")
    result = json.loads(reply[4:4+size])
    if "error" in result:
        raise IsolationError(result["error"])
    return result
