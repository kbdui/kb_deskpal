"""Paginated PDF with embedded local Chinese fonts. No input markup is interpreted."""
from io import BytesIO
import os
from pathlib import Path
from threading import Lock
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import Image, LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from deskpal.sandbox.errors import IsolationError
from .chart_png import render as chart_png

# ReportLab shares a process-wide font registry. Serialize registration and embedding.
_LOCK = Lock()
_BODY, _BOLD = "DeskpalBody", "DeskpalBold"


def _fonts():
    root = Path(os.environ["SystemRoot"]) / "Fonts"
    for name, files in ((_BODY, ("msyh.ttc", "Deng.ttf")), (_BOLD, ("msyhbd.ttc", "Dengb.ttf"))):
        if name in pdfmetrics.getRegisteredFontNames():
            continue
        for filename in files:
            try:
                pdfmetrics.registerFont(TTFont(name, str(root / filename)))
                break
            except (TTFError, OSError):
                continue
        else:
            raise IsolationError("未找到可嵌入的中文字体，请安装微软雅黑或等线。")


def _para(text, size, *, bold=False, color="#18233B", right=False, **kw):
    style = ParagraphStyle("local", fontName=_BOLD if bold else _BODY,
                           fontSize=size, leading=size*1.5, textColor=colors.HexColor(color),
                           wordWrap="CJK", alignment=TA_RIGHT if right else 0, **kw)
    return Paragraph(escape(text.expandtabs(4)).replace("\n", "<br/>"), style)


def _grid(section, check):
    columns = list(section.table.columns)
    rows = []
    for i, values in enumerate([columns, *section.rows()]):
        if i % 25 == 0:
            check()
        rows.append([_para(v, 9, right=name in section.numeric, bold=i == 0,
                           color="#FFFFFF" if not i else "#192940")
                     for name, v in zip(columns, values)])
    return LongTable(rows, colWidths=section.widths(456), repeatRows=1, splitInRow=1, style=TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#24395B")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F3F6FA")]),
        ("LINEBELOW", (0, 1), (-1, -1), .4, colors.HexColor("#D7DFEA")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))


def render(title, sections, check):
    def footer(canvas, doc):
        check()
        canvas.setFont(_BODY, 9)
        canvas.setFillColor(colors.HexColor("#53627A"))
        canvas.drawCentredString(306, 39, str(doc.page))

    with _LOCK:
        _fonts()
        output = BytesIO()
        doc = SimpleDocTemplate(output, pagesize=letter, leftMargin=72, rightMargin=72,
                                topMargin=62, bottomMargin=58, title=title, author="Deskpal",
                                pageCompression=1, allowSplitting=True)
        story = [_para(title, 19, bold=True, spaceAfter=10, keepWithNext=True)]
        for section in sections:
            check()
            if section.heading:
                story.append(_para(section.heading, 14, bold=True, spaceBefore=10,
                                   spaceAfter=6, keepWithNext=True))
            for line in section.text.splitlines():
                if line.strip():
                    story.append(_para(line, 11, spaceAfter=6))
            if section.chart:
                story.append(Image(BytesIO(chart_png(section.chart)), width=456, height=266))
                story.append(Spacer(1, 8))
            if section.table:
                story.append(_grid(section, check))
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        return output.getvalue()
