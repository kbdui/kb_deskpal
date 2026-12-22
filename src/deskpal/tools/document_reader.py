"""Read structured files by workspace-relative path or a task-scoped upload name."""
from collections.abc import Callable
from pathlib import PureWindowsPath

from deskpal._limits import MAX_DOCUMENT_BYTES
from deskpal.sandbox.document import FORMATS, extract_document
from deskpal.sandbox.errors import IsolationError, PathViolation
from deskpal.sandbox.text import TextBroker
from .models import PermissionLevel, ToolResult, ToolSpec


def _string(size):
    return {"type": "string", "minLength": 1, "maxLength": size}


def _integer(low, high):
    return {"type": "integer", "minimum": low, "maximum": high}


def excel_fields():
    return {"sheet": _string(64), "cell_range": _string(32)}


class DocumentReader:
    def __init__(self, broker: TextBroker, upload: Callable[[str, str], bytes]):
        self.broker = broker
        self.upload = upload

    def load(self, task, arguments):
        self.broker.check_active(task)
        if ("input_path" in arguments) == ("upload_name" in arguments):
            raise IsolationError("请指定一个工作区 input_path 或本任务 upload_name。")
        name = arguments.get("input_path") or arguments["upload_name"]
        ext = PureWindowsPath(name).suffix.lower()
        if ext not in FORMATS:
            raise IsolationError("只支持 .docx、.xlsx、.pdf。普通文本请使用 read_text。")
        if "upload_name" in arguments:
            blob = self.upload(task, name)
        else:
            blob = self.broker.workspace.read_bytes(name, broker_limit=MAX_DOCUMENT_BYTES)
        return blob, ext

    @property
    def spec(self):
        props = dict(input_path=_string(512), upload_name=_string(180),
                     mode={"type": "string", "enum": ["overview", "read", "search"]},
                     page=_integer(1, 500), end_page=_integer(1, 500), section=_integer(1, 100000),
                     query=_string(100), offset=_integer(0, 32 << 20), limit=_integer(1, 8000), **excel_fields())
        return ToolSpec("read_document",
            "指定工作区 input_path 或本任务 upload_name。默认 overview 看目录/页数/工作表，"
            "read 按 Word section 编号（含子节）、PDF page 至 end_page（最多10页）、Excel sheet 和 cell_range 如 A1:C20 阅读。"
            "search 用 query 查找并定位原文。页码和章节从1开始，续读沿用原参数并传 offset=next_offset。",
            {"type": "object", "properties": props, "additionalProperties": False}, PermissionLevel.AUTOMATIC)

    def execute(self, arguments, context):
        task = context.task_id
        options = {k: v for k, v in arguments.items() if k not in {"input_path", "upload_name", "mode"}}
        mode = arguments.get("mode", "search" if "query" in options else
                             "read" if options.keys() - {"offset"} else "overview")
        if (mode == "search") != ("query" in options):
            raise IsolationError("关键词检索请指定 mode=search 和 query。")
        blob, ext = self.load(task, arguments)
        result = extract_document(blob, ext, mode, lambda: self.broker.check_active(task), **options)
        source = {k: arguments[k] for k in ("input_path", "upload_name") if k in arguments}
        return ToolResult(True, output=dict(source, mode=mode, **result))


class DocumentContentSearch:
    def __init__(self, reader: DocumentReader):
        self.reader = reader

    @property
    def spec(self):
        return ToolSpec("search_documents",
            "在工作区目录 path（默认根目录）递归查找 Word、Excel 和 PDF 正文关键词。"
            "每批最多6份，每份最多3条匹配，offset=next_offset 继续。查看单份更多结果用 read_document。",
            {"type": "object", "required": ["query"], "additionalProperties": False,
             "properties": {"query": _string(100), "path": _string(512), "offset": _integer(0, 1000)}},
            PermissionLevel.AUTOMATIC)

    def execute(self, arguments, context):
        task = context.task_id
        broker = self.reader.broker
        query = arguments["query"].strip()
        if not query:
            raise IsolationError("请提供非空关键词。")
        broker.check_active(task)
        # Filter before applying the file count cap; unrelated files must not hide reports.
        listing = broker.workspace.search_files(arguments.get("path"), limit=1000, suffixes=FORMATS)
        files = listing["files"]
        start = arguments.get("offset", 0)
        results = []
        for item in files[start:start+6]:
            broker.check_active(task)
            path = item["path"]
            try:
                blob, ext = self.reader.load(task, {"input_path": path})
                data = extract_document(blob, ext, "search", lambda: broker.check_active(task),
                                        query=query, hits=3)
            except (IsolationError, OSError, ValueError, PathViolation):
                broker.check_active(task)
                results.append(dict(path=path, error="未检索此文件，请单独读取以核对原因。"))
                continue
            results.append(dict(path=path, matches=data["matches"], more=data["next_offset"] is not None,
                                pages_without_text=len(data.get("pages_without_text", []))))
        end = start + len(results)
        return ToolResult(True, output=dict(files=results, truncated=listing["truncated"],
                                            next_offset=end if end < len(files) else None))
