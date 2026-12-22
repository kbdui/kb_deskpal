"""Synthetic local data only. Render real PNGs and verify file and runtime boundaries."""
import io
import sys
import pytest

from deskpal.sandbox.errors import IsolationError, PathViolation, PermissionDenied
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.models import ToolCall, ToolContext
from deskpal.tools.tables import TableTool
from deskpal.tools.table_data import parse_table, Plot
from deskpal.plugins.manifest import FILES


def test_table_statistics_and_alignment():
    table = parse_table('name,value,group\r\n"甲,乙",-1,b\r\nC,3,c\r\nD,,c', ".csv")
    assert table.column("name")[0] == "甲,乙"
    stats = table.describe()["columns"][1]
    assert stats == dict(name="value", missing=1, distinct=2, numeric_count=2,
                         mean=1, median=1, population_stddev=2, min=-1, max=3)
    with pytest.raises(IsolationError, match="第 3 条"):
        Plot.prepare(table, "line", "变化", "name", ["value"])
    table = parse_table('[{"x":3,"y":4},{"y":8,"x":1},{"x":2,"y":6}]', ".json")
    plot = Plot.prepare(table, "scatter", "负相关", "x", ["y"])
    assert plot.summary()["series"]["y"]["pearson_r"] == pytest.approx(-1)
    assert plot.x == [3, 1, 2]
    assert "pearson_r" not in Plot.prepare(parse_table("x,y\n1,1\n1,1", ".csv"),
                                          "scatter", "恒定", "x", ["y"]).summary()["series"]["y"]


@pytest.mark.parametrize("source,format", [
    ("a,b\n1,2,3", ".csv"), ("a,a\n1,2", ".csv"), ("x,y", ".csv"),
    ('[{"k":1,"k":2}]', ".json"), ('[{"x":NaN}]', ".json"),
    ('[{"k":1},{"x":2}]', ".json"), pytest.param("a,b\n"+"1,2\n"*10001, ".csv", id="too-many-rows")
])
def test_invalid_table_is_not_silently_repaired(source, format):
    with pytest.raises(IsolationError):
        parse_table(source, format)


@pytest.fixture
def chart_tools(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows chart tools")
    policy = WorkspaceSandbox(tmp_path)
    broker = TextBroker(policy, lambda _: False)
    manager = BuiltinToolManager(policy, text_broker=broker)
    manager.register_plugin_tool(FILES, TableTool(broker, None, publish_check=manager.check_permission))
    manager.register_plugin_tool(FILES, TableTool(broker, None))
    return manager, ToolContext("chart", tmp_path, frozenset({"plot_chart"}))


@pytest.mark.parametrize("kind", ["line", "bar", "scatter"])
def test_plot_workspace_data(chart_tools, kind):
    from PIL import Image
    manager, ctx = chart_tools
    (ctx.workspace_dir / "source.tsv").write_text("x\t甲\t乙\n1\t-3\t0\n2\t2\t0\n3\t6\t0", encoding="utf-8-sig")
    call = ToolCall("plot_chart", dict(path="图.png", input_path="source.tsv", x="x",
                                       y=["甲", "乙"], kind=kind, title="对比"))
    result = manager.execute(call, ctx)
    assert result.success, result.error
    assert result.output["series"]["甲"]["min"] == -3
    assert result.output["rows"] == 3
    data = (ctx.workspace_dir / "图.png").read_bytes()
    assert result.output["bytes_written"] == len(data)
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "PNG" and image.size == (1440, 840)
        image.verify()
    assert not manager.execute(call, ctx).success
    assert (ctx.workspace_dir / "图.png").read_bytes() == data


def test_chart_boundaries_and_revoke(chart_tools):
    manager, ctx = chart_tools
    args = dict(path="chart.png", csv_text="x,y\nA,1\nB,2", kind="bar", title="例", x="x", y=["y"])
    for changes in [dict(path="out.svg"), dict(input_path="also.csv"), dict(y=["x"]),
                    dict(y=["y","y"]), dict(csv_text="x,y\n"+"A,1\n"*25), dict(kind="scatter"),
                    dict(csv_text="x,y\nA,NaN"), dict(csv_text="x,y\nA,1e999")]:
        assert not manager.execute(ToolCall("plot_chart", args | changes), ctx).success
    with pytest.raises(PathViolation):
        manager.execute(ToolCall("plot_chart", args | dict(path="../out.png")), ctx)
    grants = iter([True, True, False])
    manager.workspace_preapproved = lambda *_: next(grants)
    with pytest.raises(PermissionDenied):
        manager.execute(ToolCall("plot_chart", args), ToolContext("chart", ctx.workspace_dir))
    assert not list(ctx.workspace_dir.iterdir())


def test_transform_uses_restricted_interpreter(chart_tools):
    manager, ctx = chart_tools
    args = dict(csv_text="k,v\nA,3\nB,4",
                transform="import json\nprint(json.dumps([{'v':sum(int(s[-1]) for s in input_text.splitlines()[1:])}]))")
    info = manager.execute(ToolCall("analyze_table", args), ctx)
    assert info.success, info.error
    assert info.output["columns"][0]["mean"] == 7 and info.output["transformed"]
    args["transform"] = "import subprocess"
    assert not manager.execute(ToolCall("analyze_table", args), ctx).success
