"""Bounded rectangular tables shared by the analysis and chart tools."""
import csv
from dataclasses import dataclass
import io
import json
import math
import statistics

from deskpal.sandbox.errors import IsolationError

MAX_ROWS = 10000
MAX_COLUMNS = 24
MAX_CELLS = 100000


def _record(pairs):
    if len(dict(pairs)) != len(pairs):
        raise IsolationError("JSON 数据存在重复字段。")
    return dict(pairs)


def _invalid_number(_):
    raise IsolationError("JSON 数据不支持 NaN 或无穷大。")


def _records(text):
    try:
        rows = json.loads(text, object_pairs_hook=_record, parse_int=str, parse_float=str,
                          parse_constant=_invalid_number)
    except (ValueError, RecursionError):
        raise IsolationError("请提供合法的 JSON 对象数组。") from None
    if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
        raise IsolationError("JSON 表格应为非空对象数组，每个对象代表一行。")
    names = tuple(rows[0])
    yield names
    for row in rows:
        if not isinstance(row, dict) or row.keys() != rows[0].keys():
            raise IsolationError("JSON 各行的字段必须相同。")
        if any(isinstance(v, (list, dict)) for v in row.values()):
            raise IsolationError("JSON 表格不接受嵌套对象或数组。")
        yield [str(row[key]) if row[key] is not None else "" for key in names]


def _number(value):
    if not value or len(value) > 100 or "_" in value:
        return None
    try:
        x = float(value)
    except ValueError:
        return None
    return x if math.isfinite(x) and abs(x) <= 1e100 else None


@dataclass(frozen=True)
class Table:
    columns: dict[str, list[str]]
    size: int

    def column(self, name):
        if name not in self.columns:
            raise IsolationError("没有找到指定列，请先用 analyze_table 核对列名。")
        return self.columns[name]

    def numeric(self, name):
        values = []
        for i, raw in enumerate(self.column(name), 1):
            number = _number(raw)
            if number is None:
                raise IsolationError(f"列“{name}”第 {i} 条数据为空或不是有效数值，请先清洗数据。")
            values.append(number)
        return values

    def describe(self):
        summaries = []
        for name, column in self.columns.items():
            items = [v for v in column if v]
            numbers = [_number(v) for v in items]
            numeric = [n for n in numbers if n is not None]
            info = dict(name=name, missing=self.size-len(items), numeric_count=len(numeric),
                        distinct=len(set(items)))
            if numeric and len(numeric) == len(items):
                info.update(min=min(numeric), max=max(numeric), mean=statistics.fmean(numeric),
                            median=statistics.median(numeric), population_stddev=statistics.pstdev(numeric))
            summaries.append(info)
        return dict(rows=self.size, columns=summaries)


def parse_table(text: str, suffix: str) -> Table:
    if not text.strip() or "\0" in text or len(text.encode("utf-8")) > 1 << 20:
        raise IsolationError("表格为空、含空字符或超过 1 MiB。")
    if suffix == ".json":
        rows = _records(text)
    else:
        delimiter = "\t" if suffix == ".tsv" else ","
        rows = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        names = [s.strip() for s in next(rows, [])]
        if (not 1 <= len(names) <= MAX_COLUMNS or len(set(names)) != len(names)
                or any(not s or len(s) > 64 or not s.isprintable() for s in names)):
            raise IsolationError("表头需要 1–24 个不重复的列名，每个列名限 64 个可显示字符。")
        columns = {name: [] for name in names}
        count = 0
        for row in rows:
            if not row:
                continue
            count += 1
            if len(row) != len(names):
                raise IsolationError(f"第 {count} 条数据与表头列数不一致。")
            if count > MAX_ROWS or count*len(names) > MAX_CELLS:
                raise IsolationError("表格最多 10000 条数据、100000 个单元格，请分批处理。")
            for key, raw in zip(names, row):
                columns[key].append(raw.strip())
    except (csv.Error, UnicodeError):
        raise IsolationError("无法解析表格，请检查引号、单元格长度和文本编码。") from None
    if not count:
        raise IsolationError("表格只有表头，缺少数据行。")
    return Table(columns, count)


@dataclass(frozen=True)
class Plot:
    kind: str
    title: str
    x_name: str
    y_label: str
    labels: list[str]
    x: list[float]
    series: dict[str, list[float]]

    @classmethod
    def prepare(cls, table, kind, title, x, y, y_label=""):
        if not title.strip() or not title.isprintable() or (y_label and not y_label.isprintable()):
            raise IsolationError("请填写可显示的图表标题和轴名称。")
        if len(set(y)) != len(y) or x in y:
            raise IsolationError("横轴和各数据系列需使用不同的列。")
        if table.size > (24 if kind == "bar" else 500):
            raise IsolationError("柱状图最多 24 组，折线和散点图最多 500 行，请先分组汇总或抽样并说明。")
        labels = table.column(x)
        if any(not v or len(v) > 100 or not v.isprintable() for v in labels):
            raise IsolationError("横轴标签不能为空、含控制字符或超过 100 字。")
        axis = table.numeric(x) if kind == "scatter" else list(range(len(labels)))
        return cls(kind, title.strip(), x, y_label, labels, axis, {name: table.numeric(name) for name in y})

    def summary(self):
        result = {}
        for name, values in self.series.items():
            stats = dict(min=min(values), max=max(values), mean=statistics.fmean(values))
            if self.kind == "scatter" and len(set(self.x)) > 1 and len(set(values)) > 1:
                try:
                    coeff = statistics.correlation(self.x, values)
                    if math.isfinite(coeff):
                        stats["pearson_r"] = coeff
                except (ArithmeticError, statistics.StatisticsError):
                    pass
            result[name] = stats
        return dict(chart_kind=self.kind, title=self.title, x=self.x_name, rows=len(self.x), series=result)
