"""Offline document export with synthetic data and independent file readers."""
import re
import sys
from zipfile import ZipFile

import pytest

from deskpal.plugins.manifest import FILES
from deskpal.sandbox.errors import PermissionDenied
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.models import ToolCall, ToolContext
from deskpal.tools.report import ReportTool
from deskpal.tools.tables import TableTool


@pytest.fixture
def reports(tmp_path):
    if sys.platform != "win32":
        pytest.skip("Windows document tools")
    policy = WorkspaceSandbox(tmp_path)
    broker = TextBroker(policy, lambda _: False)
    manager = BuiltinToolManager(policy, text_broker=broker)
    reads = []

    def upload(task, name):
        reads.append((task, name))
        return ("编号,收入,备注,标识\n001,12,=2+2,12345678901234567890\n"
                "002,16.5,https://example.com,23456789012345678901")

    manager.register_plugin_tool(FILES, ReportTool(TableTool(broker, upload), manager.check_permission))
    return manager, ToolContext("report", tmp_path, frozenset({"create_document"})), reads


def report(ext, *sections):
    return ToolCall("create_document", dict(title="销售分析", path="销售."+ext, sections=list(sections)))


DATA = dict(heading="明细", text="第一段\n第二段 <标签> & 原文", upload_name="销售.csv",
            chart=dict(kind="bar", x="编号", y=["收入"], title="收入对比"))


@pytest.mark.parametrize("ext", ["docx", "xlsx", "pdf"])
def test_readback(reports, ext):
    manager, ctx, reads = reports
    call = report(ext, DATA, dict(heading="附表", upload_name="销售.csv"))
    result = manager.execute(call, ctx)
    assert result.success, result.error
    assert reads == [("report", "销售.csv")]
    assert result.output["chart_count"] == 1 and result.output["table_count"] == 2
    path = ctx.workspace_dir / ("销售."+ext)
    before = path.read_bytes()
    assert len(before) == result.output["bytes_written"]
    assert not manager.execute(call, ctx).success and path.read_bytes() == before
    if ext == "pdf":
        assert before.startswith(b"%PDF-") and b"/FontFile2" in before and b"/Subtype /Image" in before
        return
    with ZipFile(path) as package:
        assert package.testzip() is None
        for name in package.namelist():
            if name.endswith(".rels"):
                assert b'TargetMode="External"' not in package.read(name)
    if ext == "docx":
        from docx import Document
        doc = Document(path)
        assert doc.paragraphs[1].style.name == "Heading 1"
        assert doc.paragraphs[3].text == "第二段 <标签> & 原文"
        assert len(doc.inline_shapes) == 1 and len(doc.tables) == 2
        assert doc.tables[0].cell(1, 2).text == "=2+2"
        assert "w:tblHeader" in doc.tables[0].rows[0]._tr.xml
    else:
        from openpyxl import load_workbook
        book = load_workbook(path)
        assert len(book.worksheets) == 2
        sheet = book.worksheets[0]
        assert len(sheet._charts) == 1 and len(sheet._charts[0].series) == 1
        row = sheet.max_row - 1
        assert [c.value for c in sheet[row][:4]] == ["001", 12, "=2+2", "12345678901234567890"]
        assert sheet[f"C{row}"].data_type == "s" and sheet[f"B{row+1}"].value == 16.5
        assert sheet._charts[0].series[0].val.numRef.f.endswith(f"$B${row}:$B${row+1}")
        book.close()


def test_original_and_transformed_tables_stay_separate(reports):
    from docx import Document
    manager, ctx, reads = reports
    source = dict(upload_name="销售.csv")
    transformed = dict(source, transform="import json\nprint(json.dumps([{'rows':len(input_text.splitlines())-1}]))")
    result = manager.execute(report("docx", source, transformed), ctx)
    assert result.success, result.error
    assert reads == [("report", "销售.csv")]
    original, counts = Document(ctx.workspace_dir / "销售.docx").tables
    assert len(original.rows) == 3 and counts.cell(1, 0).text == "2"


def test_document_byte_limit_and_publication(reports, monkeypatch):
    from deskpal.tools import report_pdf
    manager, ctx, _ = reports
    # Inject exact output lengths, independent of fonts and compression.
    limit = 10 * 1024 * 1024
    call = report("pdf", dict(text="边界测试"))
    path = ctx.workspace_dir / "销售.pdf"
    monkeypatch.setattr(report_pdf, "render", lambda *_: b"x" * (limit + 1))
    rejected = manager.execute(call, ctx)
    assert not rejected.success and "10 MiB" in rejected.error
    assert not path.exists()
    monkeypatch.setattr(report_pdf, "render", lambda *_: b"x" * limit)
    result = manager.execute(call, ctx)
    assert result.success and result.output["bytes_written"] == path.stat().st_size == limit


def test_pdf_pagination(reports):
    manager, ctx, _ = reports
    result = manager.execute(report("pdf", dict(csv_text="名称,数量\n"+"样本,12\n"*90)), ctx)
    assert result.success, result.error
    assert len(re.findall(rb"/Type\s*/Page\b", (ctx.workspace_dir / "销售.pdf").read_bytes())) >= 3


def test_unpublished_on_failure_or_revocation(reports):
    manager, ctx, _ = reports
    for call in (report("docm", DATA), report("pdf", DATA, dict(heading="空节")),
                 report("pdf", dict(text="a\n"*401)),
                 report("docx", DATA | dict(input_path="也有.csv")), report("xlsx", DATA, dict(text="x", url="file")),
                 report("xlsx", dict(csv_text="a,b\n1,2", chart=DATA["chart"]))):
        assert not manager.execute(call, ctx).success
    grants = iter([True, True, False])
    manager.workspace_preapproved = lambda *_: next(grants)
    with pytest.raises(PermissionDenied):
        manager.execute(report("docx", DATA), ToolContext("report", ctx.workspace_dir))
    assert not list(ctx.workspace_dir.iterdir())
