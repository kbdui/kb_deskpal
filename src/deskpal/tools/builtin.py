"""The four trusted V0.1 tools; all filesystem I/O uses one sandbox policy."""

from datetime import datetime, timezone
from typing import Any, Mapping

from deskpal.llm.budget import page
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.sandbox.text import TextBroker

from .models import PermissionLevel, ToolContext, ToolResult, ToolSpec


class EchoTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("echo", "原样返回文本。", {
            "type": "object", "properties": {"text": {"type": "string"}},
            "required": ["text"], "additionalProperties": False,
        })

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult(True, output=arguments["text"])


class TimeTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("time", "返回当前 UTC 时间（ISO 8601）。", {
            "type": "object", "properties": {}, "additionalProperties": False,
        })

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult(True, output=datetime.now(timezone.utc).isoformat())


class ReadTextTool:
    def __init__(self, sandbox: WorkspaceSandbox, broker: TextBroker | None = None) -> None:
        self._sandbox = sandbox
        self._broker = broker

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("read_text", "读取工作区 UTF-8 文件。按字符 offset、limit 分段，续读用 next_offset。query 查找下一个原文片段并带前后文。独立文件可用 additional_paths 附加最多三份并行读取。", {
            "type": "object", "properties": {"path": {"type": "string"},
                "offset": {"type":"integer","minimum":0}, "limit":{"type":"integer","minimum":1,"maximum":8000},
                "additional_paths":{"type":"array","maxItems":3,"items":{"type":"string","minLength":1,"maxLength":512}},
                "query":{"type":"string","minLength":1,"maxLength":256}},
            "required": ["path"], "additionalProperties": False,
        })

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        if arguments.get("additional_paths"):
            # 只并行本地纯读，仍由调用线程通过一条授权及执行记录提交有序结果。
            from concurrent.futures import ThreadPoolExecutor
            from deskpal.sandbox.errors import PathViolation
            paths = list(dict.fromkeys([arguments["path"], *arguments["additional_paths"]]))
            def read(path: str) -> dict:
                try:
                    options = dict(arguments, path=path, additional_paths=[], limit=min(arguments.get('limit', 2000), 4000))
                    return dict(path=path, success=True, output=self._read(options, context))
                except (ValueError, OSError, PathViolation):
                    return dict(path=path, success=False, error='文件不可读取，请核对路径、大小和编码。')
            with ThreadPoolExecutor(max_workers=3, thread_name_prefix='deskpal-read') as pool:
                return ToolResult(True, output=dict(items=list(pool.map(read, paths))))
        return ToolResult(True, output=self._read(arguments, context))

    def _read(self, arguments: Mapping[str, Any], context: ToolContext) -> Any:
        if self._broker is not None:
            return self._broker.read(context.task_id, arguments)
        text = self._sandbox.read_text(arguments["path"])
        if len(text) <= 4000 and len(arguments) == 1:
            return text
        start, limit = arguments.get('offset', 0), arguments.get('limit', 4000)
        query = arguments.get('query')
        if query:
            match = text.find(query, start)
            if match < 0:
                return dict(found=False, total_chars=len(text), next_offset=None)
            limit = max(limit, len(query))
            start = max(start, match - min(256, (limit - len(query)) // 2))
        output = page(text, start, limit)
        if query:
            output.update(found=True, match_offset=match, next_search_offset=match + len(query))
        return output


class WriteTextTool:
    def __init__(self, sandbox: WorkspaceSandbox) -> None:
        self._sandbox = sandbox

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec("write_text", "写入工作区 UTF-8 文件；默认不覆盖，覆盖需显式设置 overwrite。", {
            "type": "object", "properties": {
                "path": {"type": "string"}, "text": {"type": "string"},
                "overwrite": {"type": "boolean", "default": False},
            }, "required": ["path", "text"], "additionalProperties": False,
        }, PermissionLevel.CONFIRM)

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        output = self._sandbox.write_text(arguments["path"], arguments["text"],
                                          overwrite=arguments.get("overwrite", False))
        return ToolResult(True, output=output)
