"""Read real, synthetic Office and PDF files through the Windows document job."""
from io import BytesIO
import sys
from zipfile import ZipFile

import pytest

from deskpal.conversation.extract import prepare
from deskpal.conversation.uploads import UploadError
from deskpal.sandbox.errors import PathViolation
from deskpal.sandbox.text import TextBroker
from deskpal.sandbox.workspace import WorkspaceSandbox
from deskpal.tools.document_reader import DocumentContentSearch, DocumentReader
from deskpal.tools.manager import BuiltinToolManager
from deskpal.tools.models import ToolCall, ToolContext
from deskpal.tools.tables import TableTool

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows document job")


@pytest.fixture
def run(tmp_path):
    workspace = WorkspaceSandbox(tmp_path)
    broker = TextBroker(workspace, lambda _: False)
    manager = BuiltinToolManager(workspace, text_broker=broker)
    reader = DocumentReader(broker, None)
    manager.register(reader)
    manager.register(DocumentContentSearch(reader))
    manager.register(TableTool(broker, None, reader=reader))
    manager.register(TableTool(broker, None, reader=reader, publish_check=manager.check_permission))
    ctx = ToolContext("synthetic", tmp_path, frozenset({"plot_chart"}))

    def call(tool="read_document", *, fail=False, **args):
        result = manager.execute(ToolCall(tool, args), ctx)
        assert result.success != fail, result.error
        return result.error if fail else result.output

    return call


def test_long_word_sections_and_continuation(run, tmp_path):
    from docx import Document
    doc = Document()
    doc.add_paragraph("说明" * 16000)
    doc.add_heading("第一章", level=1)
    doc.add_paragraph("第一段")
    doc.add_heading("章节细节", level=2)
    doc.add_table(rows=1, cols=2).cell(0, 1).text = "北极星"
    doc.add_heading("第二章", level=1)
    doc.add_paragraph("不可串入")
    path = tmp_path / "文档.docx"
    doc.save(path)
    upload = prepare(path.name, path.read_bytes())
    assert len(upload.text.encode()) < 2048 and "北极星" not in upload.text
    args = dict(input_path=path.name)
    overview = run(**args)
    assert [s["level"] for s in overview["sections"]] == [1, 2, 1]
    hit, = run(**args, query="北极星")["matches"]
    assert (hit["section"], hit["table"], hit["row"]) == (2, 1, 1)
    part = run(**args, section=1, limit=7)
    rest = run(**args, section=1, offset=part["next_offset"])
    text = part["text"] + rest["text"]
    assert text.startswith("第一章\n第一段") and "北极星" in text and "不可串入" not in text
    assert rest["next_offset"] is None
    assert "章节" in run(**args, section=4, fail=True)


def test_pdf_bookmarks_blank_pages_and_search(run, tmp_path):
    from reportlab.pdfgen.canvas import Canvas
    path = tmp_path / "study.pdf"
    canvas = Canvas(str(path))
    canvas.drawString(40, 700, "Page One")
    canvas.showPage()
    canvas.showPage()
    canvas.bookmarkPage("result")
    canvas.addOutlineEntry("Results", "result")
    canvas.drawString(40, 700, "Unique observation")
    canvas.save()
    assert "Page One" in prepare(path.name, path.read_bytes()).text
    args = dict(input_path=path.name)
    info = run(**args)
    assert info["page_count"] == 3 and info["bookmarks"][0]["page"] == 3
    result = run(**args, page=2, end_page=3)
    assert result["pages_without_text"] == [2] and "Unique" in result["text"]
    assert run(**args, query="unique")["matches"][0]["page"] == 3
    assert "页码" in run(**args, page=4, fail=True)


def test_spreadsheet_types_range_and_analysis(run, tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    sheet = book.active
    sheet.title = "月度"
    sheet.append(["月份", "成本", "标记", "备注"])
    sheet.append(["一月", 0, True, "=1+1"])
    sheet.append(["二月", 18, None, "零"])
    book.create_sheet("第二张").append(["数据"])
    book.save(tmp_path / "收入.xlsx")
    source = dict(input_path="收入.xlsx")
    assert [s["sheet"] for s in run(**source)["sheets"]] == ["月度", "第二张"]
    assert "工作表" in run(**source, mode="read", fail=True)
    hit, = run(**source, query="数据")["matches"]
    assert hit["sheet"] == "第二张" and hit["cell"] == "A1"
    source.update(sheet="月度")
    cells = run(**source, cell_range="A2:D3")["rows"]
    assert cells[0]["types"] == ["text", "number", "boolean", "formula"]
    assert cells[1]["types"][2] == "empty" and cells[0]["values"][1] == "0"
    assert "公式" in run("analyze_table", **source, fail=True)
    assert "区域" in run(**source, cell_range="C5:A1", fail=True)
    source.update(cell_range="A1:B3")
    stats = run("analyze_table", **source)
    assert stats["columns"][1]["mean"] == 9
    chart = run("plot_chart", **source, title="测试", kind="bar", x="月份", y=["成本"], path="成本.png")
    assert chart["rows"] == 2 and (tmp_path / "成本.png").read_bytes().startswith(b"\x89PNG")


def test_generated_workbook_locates_table_below_chart(run, tmp_path):
    from deskpal.tools.report import ReportTool
    path = "销售.xlsx"
    policy = WorkspaceSandbox(tmp_path)
    report = ReportTool(TableTool(TextBroker(policy, lambda _: False), None), lambda *_: None)
    part = dict(heading="按月汇总", text="不属于表格的说明", csv_text="月份,销量\n一月,12\n二月,18",
                chart=dict(title="销量对比", x="月份", y=["销量"], kind="bar"))
    report.execute(dict(title="销售报告", path=path, sections=[part]), ToolContext("test", tmp_path))
    sheet, = run(input_path=path)["sheets"]
    assert sheet["header_preview"] == ["月份", "销量"]
    stats = run("analyze_table", input_path=path, sheet=sheet["sheet"], cell_range=sheet["filter_range"])
    assert stats["columns"][1]["mean"] == 15


def test_cross_document_results_errors_and_boundary(run, tmp_path):
    from docx import Document
    from openpyxl import Workbook
    folder = tmp_path / "资料"
    folder.mkdir()
    doc = Document()
    for _ in range(13):
        doc.add_paragraph("北极星")
    doc.save(folder / "a.docx")
    book = Workbook()
    book.active.append(["北极星"])
    book.save(folder / "b.xlsx")
    (folder / "c.pdf").write_bytes(b"invalid")
    (folder / "d.txt").write_text("北极星", encoding="utf8")
    (tmp_path / "outside.docx").write_bytes((folder / "a.docx").read_bytes())
    result = run("search_documents", path="资料", query="北极星")
    a, b, c = result["files"]
    assert a["more"] and len(a["matches"]) == 3 and b["matches"][0]["cell"] == "A1"
    assert c["error"] and result["next_offset"] is None
    page = run(input_path="资料/a.docx", query="北极星", offset=12)
    assert len(page["matches"]) == 1 and page["next_offset"] is None
    with pytest.raises(PathViolation):
        run(input_path="../else.docx")
    run(input_path="资料/a.docx", upload_name="a.docx", fail=True)
    with pytest.raises(PathViolation):
        run("search_documents", path="..", query="北极星")


def test_reject_untrusted_archive_metadata():
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", "<!DOCTYPE d><d><p><t>no</t></p></d>")
    with pytest.raises(UploadError, match="XML"):
        prepare("metadata.docx", buffer.getvalue())
