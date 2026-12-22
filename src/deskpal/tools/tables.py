"""Trusted tabular tools. The optional transform runs solely in the phase-two interpreter."""
from collections.abc import Callable, Mapping
from hashlib import sha256
from pathlib import PureWindowsPath
from typing import Any

from deskpal.sandbox.document import extract_document
from deskpal.sandbox.errors import IsolationError
from deskpal.sandbox.python import run_python
from deskpal.sandbox.text import TextBroker
from .document_reader import DocumentReader, excel_fields
from .models import PermissionLevel, ToolCall, ToolContext, ToolResult, ToolSpec
from .table_data import Plot, parse_table


def _string(limit):
    return {"type": "string", "minLength": 1, "maxLength": limit}


def source_fields():
    return {"input_path": _string(512), "upload_name": _string(180),
            "csv_text": _string(16384), "transform": _string(32768), **excel_fields()}


def plot_fields():
    return dict(title=_string(80), kind={"type": "string", "enum": ["line", "bar", "scatter"]},
                x=_string(64), y={"type": "array", "minItems": 1, "maxItems": 4, "items": _string(64)},
                y_label=_string(48))


class TableTool:
    def __init__(self, broker: TextBroker, upload: Callable[[str, str], str], *,
                 reader: DocumentReader | None = None,
                 publish_check: Callable[[ToolCall, ToolContext], None] | None = None):
        self.broker = broker
        self.reader = reader
        self.upload = upload
        self.publish_check = publish_check

    @property
    def spec(self):
        properties = source_fields()
        source = ("数据源三选一：工作区 input_path、本任务附件 upload_name（含扩展名），均支持有表头的 CSV、TSV、JSON 对象数组或 XLSX"
                  "（指定 sheet 和含表头的 cell_range 如 A1:D30，转为 CSV，不计算公式）；"
                  "或直接给有表头的 csv_text。可选 transform 为受限 Python，读取原文 input_text，须 print 一个 JSON 对象数组。")
        required = []
        if self.publish_check is None:
            name, level = "analyze_table", PermissionLevel.AUTOMATIC
            description = "统计各列的缺失数、不同值数、数值范围、均值、中位数及总体标准差。" + source
        else:
            name, level = "plot_chart", PermissionLevel.CONFIRM
            properties.update(path=_string(512), **plot_fields())
            required = ["path", "title", "kind", "x", "y"]
            description = ("在工作区新建 .png 图并随回复展示。x 为列名，y 为数值列名数组。line、bar 按行顺序等距，"
                           "scatter 按数值横轴。bar 最多 24 组，其余最多 500 行。y_label 可注明单位。" + source)
        return ToolSpec(name, description, {"type": "object", "properties": properties,
                                           "required": required, "additionalProperties": False}, level)

    def _input(self, task, args):
        if sum(k in args for k in ("input_path", "upload_name", "csv_text")) != 1:
            raise IsolationError("请只提供一项数据源，选择工作区文件、本任务附件或 CSV 正文。")
        if "csv_text" in args:
            return args["csv_text"], ".csv"
        name = args.get("input_path") or args["upload_name"]
        suffix = PureWindowsPath(name).suffix.lower()
        if suffix == ".xlsx" and self.reader is not None:
            return self.reader.load(task, args)
        if suffix not in {".csv", ".tsv", ".json"}:
            raise IsolationError("表格文件只支持 XLSX、CSV、TSV 或 JSON 对象数组。")
        if "upload_name" in args:
            return self.upload(task, name), suffix
        return self.broker.workspace.read_bytes(name, broker_limit=1 << 20).decode("utf-8-sig"), suffix

    def load_table(self, task, arguments, *, snapshots=None):
        self.broker.check_active(task)
        key = tuple((field, arguments[field]) for field in ("input_path", "upload_name", "csv_text")
                    if field in arguments)
        if snapshots is not None and key in snapshots:
            source, suffix = snapshots[key]
        else:
            source, suffix = self._input(task, arguments)
            if snapshots is not None:
                snapshots[key] = (source, suffix)
        selection = {k: arguments[k] for k in ("sheet", "cell_range") if k in arguments}
        if suffix == ".xlsx":
            source = extract_document(source, suffix, "table", lambda: self.broker.check_active(task),
                                      **selection)["csv"]
            if len(source.encode()) > 1 << 20:
                raise IsolationError("区域转为 CSV 后超过 1 MiB，请缩小范围。")
            suffix = ".csv"
        elif selection:
            raise IsolationError("仅 XLSX 支持选择工作表和单元格区域。")
        if "transform" in arguments:
            source = run_python(arguments["transform"], source.encode(), report=True,
                                check=lambda: self.broker.check_active(task))
            suffix = ".json"
        table = parse_table(source, suffix)
        self.broker.check_active(task)
        return table

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        task = context.task_id
        check = self.publish_check
        self.broker.check_active(task)
        if check is not None:
            path = arguments["path"]
            if PureWindowsPath(path).suffix.lower() != ".png":
                raise IsolationError("图表只支持新建 .png 文件。")
            if self.broker.workspace.resolve_path(path, for_write=True).exists():
                raise IsolationError("同名文件已存在，请为图表另选新文件名。")
        table = self.load_table(task, arguments)
        if check is None:
            return ToolResult(True, output={**table.describe(), "transformed": "transform" in arguments})

        from .chart_png import render
        plot = Plot.prepare(table, arguments["kind"], arguments["title"], arguments["x"],
                            arguments["y"], arguments.get("y_label", ""))
        summary = plot.summary()
        png = render(plot)
        if len(png) > 1 << 20:
            raise IsolationError("图像超过 1 MiB，请减少数据点或系列。")
        call = ToolCall("plot_chart", arguments, context.call_id)

        def authorize():
            check(call, context)
            self.broker.check_active(task)

        authorize()
        receipt = self.broker.workspace.write_bytes(arguments["path"], png, before_publish=authorize)
        return ToolResult(True, output={**summary, **receipt, "transformed": "transform" in arguments,
                                        "chart_sha256": sha256(png).hexdigest()})
