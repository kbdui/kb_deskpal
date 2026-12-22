"""Two fixed capabilities. A program never gets to choose an input or output path."""
from collections.abc import Callable, Mapping
from pathlib import PureWindowsPath
from typing import Any

from deskpal.sandbox.errors import IsolationError
from deskpal.sandbox.python import run_python
from deskpal.sandbox.text import TextBroker
from .models import PermissionLevel, ToolCall, ToolContext, ToolResult, ToolSpec


class PythonTool:
    def __init__(self, broker: TextBroker, *, publish_check: Callable[[ToolCall, ToolContext], None] | None = None):
        self._broker = broker
        self._publish_check = publish_check

    @property
    def spec(self) -> ToolSpec:
        publishing = self._publish_check is not None
        properties = {
            "code": {"type": "string", "minLength": 1, "maxLength": 32768},
            "input_path": {"type": "string", "minLength": 1, "maxLength": 512},
        }
        if publishing:
            properties["path"] = {"type": "string", "minLength": 1, "maxLength": 512}
        purpose = ("将 print 输出原样新建到工作区 path（txt/md/csv/tsv/json，≤256 KiB，不覆盖）。"
                   if publishing else "仅计算，返回 print 输出（≤16 KiB），不写文件。")
        return ToolSpec("python_to_file" if publishing else "run_python",
                        purpose + "受限 Python 子集，每次独立，代码≤32 KiB。可选 input_path 将工作区 UTF-8 文件"
                        "注入字符串 input_text。无直接文件访问、网络、外部包或系统命令。",
                        {"type": "object", "properties": properties,
                         "required": ["code", "path"] if publishing else ["code"], "additionalProperties": False},
                        PermissionLevel.CONFIRM if publishing else PermissionLevel.AUTOMATIC)

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        task = context.task_id
        workspace = self._broker.workspace
        self._broker.check_active(task)
        check = self._publish_check
        if check is not None:
            path = arguments["path"]
            suffix = PureWindowsPath(path).suffix.lower()
            if suffix not in {".txt", ".md", ".json", ".csv", ".tsv"}:
                raise IsolationError("仅可新建 .txt、.md、.csv、.tsv 或 .json 文本文件。")
            if workspace.resolve_path(path, for_write=True).exists():
                raise IsolationError("目标文件已存在，请另选新文件名。此工具不允许覆盖。")
        data = (workspace.read_bytes(arguments["input_path"], broker_limit=1 << 20)
                if "input_path" in arguments else b"")
        stdout = run_python(arguments["code"], data, report=check is not None,
                            check=lambda: self._broker.check_active(task))
        if check is None:
            return ToolResult(True, output={"stdout": stdout})

        # The host alone chooses the destination and generates the file receipt.
        call = ToolCall("python_to_file", arguments, context.call_id)
        receipt = self._broker.write(task, {"path": arguments["path"], "text": stdout}, lambda: check(call, context))
        return ToolResult(True, output=receipt)
