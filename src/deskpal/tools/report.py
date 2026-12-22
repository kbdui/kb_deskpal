"""Structured, data-only export. Never accept templates, arbitrary markup or external media."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
import math
from pathlib import PureWindowsPath
import re
from typing import Any
from unicodedata import category, east_asian_width

from deskpal._limits import MAX_DOCUMENT_BYTES
from deskpal.sandbox.errors import IsolationError
from .models import PermissionLevel, ToolCall, ToolContext, ToolResult, ToolSpec
from .table_data import Plot, Table
from .tables import TableTool, plot_fields, source_fields


def _text(value: str, *, multiline=False) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not value or any(not c.isprintable() and category(c) != "Zs" and not (multiline and c in "\n\t")
                        for c in value):
        raise IsolationError("文档标题和正文不能为空或含不可显示的字符。")
    return value


def units(value: str) -> int:
    return sum(2 if east_asian_width(c) in ("F", "W") else 1 for c in value)


def number(value: str) -> float | None:
    # Preserve identifiers, leading zeros, and values Excel would round to 15 digits.
    if not re.fullmatch(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d{1,3})?", value, re.ASCII):
        return None
    if len(Decimal(value).as_tuple().digits) > 15:
        return None
    v = float(value)
    if not math.isfinite(v) or (abs(v) < 1e-307 and Decimal(value) != 0):
        return None
    return v


@dataclass(frozen=True)
class Section:
    heading: str
    text: str
    table: Table | None
    chart: Plot | None
    numeric: frozenset[str]

    def widths(self, width: float):
        weights = [min(42, max(10, units(name), max(map(units, values))))
                   for name, values in self.table.columns.items()]
        return [width*w/sum(weights) for w in weights]

    def rows(self):
        return zip(*self.table.columns.values())


def _section(data, table, excel):
    heading = _text(data["heading"]) if "heading" in data else ""
    text = _text(data["text"], multiline=True) if "text" in data else ""
    if not table:
        if any(k in data for k in ("chart", "transform", "sheet", "cell_range")) or not text:
            raise IsolationError("每节都需要正文或表格，绘图和转换必须指定本节的数据源。")
        return Section(heading, text, None, None, frozenset())
    if not excel and len(table.columns) > 8:
        raise IsolationError("Word 和 PDF 表格最多 8 列，宽表请改用 Excel 或筛选列。")
    numeric = set()
    for name, values in table.columns.items():
        for value in values:
            if len(value) > (1024 if excel else 120) or any(not c.isprintable() for c in value):
                raise IsolationError("表格含过长的单元格或不可显示字符，请先精简内容。")
        if any(values) and all(number(v) is not None for v in values if v):
            numeric.add(name)
    chart = None
    if "chart" in data:
        chart = Plot.prepare(table, **data["chart"])
        if excel and (not numeric.issuperset(chart.series) or
                      (chart.kind == "scatter" and chart.x_name not in numeric)):
            raise IsolationError("图表数值含前导零、超长数字或文本，无法保真写入 Excel，请先转换。")
    return Section(heading, text, table, chart, frozenset(numeric))


class ReportTool:
    def __init__(self, tables: TableTool, publish_check: Callable[[ToolCall, ToolContext], None]):
        self.tables = tables
        self.publish_check = publish_check

    @property
    def spec(self):
        fields = source_fields()
        fields.update(heading={"type": "string", "minLength": 1, "maxLength": 80},
                      text={"type": "string", "minLength": 1, "maxLength": 8000},
                      chart={"type": "object", "properties": plot_fields(),
                             "required": ["kind", "title", "x", "y"], "additionalProperties": False})
        return ToolSpec("create_document",
            "按 path 后缀新建 .docx / .xlsx / .pdf 并随聊天交付。sections 按序，每节可有 heading、纯文本 text、"
            "一张表和基于该表的 chart。表格来源和 transform 同 analyze_table。Excel 每节一个工作表，"
            "Word/PDF 每表最多 8 列。最多 4 张表，单份文件最多 10 MiB，工作区限制更小时取较小值。不使用 HTML、公式或宏。",
            {"type": "object", "additionalProperties": False, "required": ["path", "title", "sections"],
             "properties": {"path": {"type": "string", "minLength": 1, "maxLength": 512},
                            "title": {"type": "string", "minLength": 1, "maxLength": 100},
                            "sections": {"type": "array", "minItems": 1, "maxItems": 12,
                                         "items": {"type": "object", "properties": fields,
                                                   "additionalProperties": False}}}}, PermissionLevel.CONFIRM)

    def execute(self, arguments: Mapping[str, Any], context: ToolContext) -> ToolResult:
        task, path = context.task_id, arguments["path"]
        broker = self.tables.broker
        broker.check_active(task)
        suffix = PureWindowsPath(path).suffix.lower()
        if suffix not in {".docx", ".xlsx", ".pdf"}:
            raise IsolationError("仅可新建 .docx、.xlsx 或 .pdf 文档。")
        if broker.workspace.resolve_path(path, for_write=True).exists():
            raise IsolationError("目标文档已存在，请另选文件名，不允许覆盖。")
        title = _text(arguments["title"])
        sections = []
        cells = strings = tables = 0
        excel = suffix == ".xlsx"
        if sum(len(s.get("text", "")) for s in arguments["sections"]) > 24000:
            raise IsolationError("文档正文合计最多 24000 字，请分卷生成。")
        if sum(len(s.get("text", "").splitlines()) for s in arguments["sections"]) > 400:
            raise IsolationError("文档正文合计最多 400 行，请合并短段落或分卷生成。")
        # A file or upload is read once per report, even if two sections use different transforms.
        snapshots = {}
        for data in arguments["sections"]:
            table = None
            if any(k in data for k in ("input_path", "upload_name", "csv_text")):
                tables += 1
                if tables > 4:
                    raise IsolationError("单份文档最多 4 张表。")
                table = self.tables.load_table(task, data, snapshots=snapshots)
                cells += len(table.columns)*table.size
                strings += sum(len(v) for col in table.columns.values() for v in col)
                if cells > (50000 if excel else 1600) or strings > (500000 if excel else 48000):
                    raise IsolationError("表格内容超出单份文档的排版预算，请筛选、汇总或拆分。")
            sections.append(_section(data, table, excel))

        def check():
            broker.check_active(task)

        check()
        try:
            if excel:
                from .report_excel import render
            elif suffix == ".docx":
                from .report_word import render
            else:
                from .report_pdf import render
            blob = render(title, sections, check)
        except IsolationError:
            raise
        except ImportError as exc:
            raise IsolationError("实验环境缺少对应的文档生成依赖。") from exc
        except Exception as exc:
            raise IsolationError("文档排版失败，请缩短正文或表格，未写入文件。") from exc
        if not blob:
            raise IsolationError("生成的文档为空，未写入文件。")
        limit = min(broker.workspace.max_file_bytes, MAX_DOCUMENT_BYTES)
        if len(blob) > limit:
            cap = f"{limit // (1 << 20)} MiB" if limit % (1 << 20) == 0 else f"{limit:,} 字节"
            raise IsolationError(f"文档超过当前上限（{cap}），请减少图表或拆分。")
        call = ToolCall("create_document", arguments, context.call_id)

        def authorize():
            self.publish_check(call, context)
            check()

        authorize()
        receipt = broker.workspace.write_bytes(path, blob, before_publish=authorize)
        return ToolResult(True, output={**receipt, "format": suffix[1:], "title": title,
                                        "section_count": len(sections), "table_count": tables,
                                        "chart_count": sum(s.chart is not None for s in sections)})
