"""Editable Word headings, prose and tables. Pictures only come from the local renderer."""
from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from .chart_png import render as chart_png


def _element(name, **attrs):
    node = OxmlElement("w:" + name)
    for key, val in attrs.items():
        node.set(qn("w:" + key), str(val))
    return node


def _styles(doc):
    page = doc.sections[0]
    page.page_width, page.page_height = Inches(8.5), Inches(11)
    page.left_margin = page.right_margin = page.top_margin = page.bottom_margin = Inches(1)
    for key, size in (("Normal", 12), ("Title", 19), ("Heading 1", 15)):
        style = doc.styles[key]
        # Some previewers only use the primary face, even for East Asian runs.
        style.font.name, style.font.size = "Microsoft YaHei", Pt(size)
        style.font.color.rgb = RGBColor.from_string("161A27")
        style.font.bold = key != "Normal"
        fonts = style.element.get_or_add_rPr().rFonts
        for attr in list(fonts.attrib):
            if "theme" in attr.lower():
                del fonts.attrib[attr]
        fonts.set(qn("w:eastAsia"), "Microsoft YaHei")
        for border in style.element.xpath("./w:pPr/w:pBdr"):
            border.getparent().remove(border)
        fmt = style.paragraph_format
        fmt.line_spacing = 1.1
        fmt.space_before, fmt.space_after = Pt(12 if key == "Heading 1" else 0), Pt(6)
        fmt.keep_with_next = key != "Normal"
    footer = page.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer._p.append(_element("fldSimple", instr="PAGE"))


def _table(doc, section, check):
    columns = list(section.table.columns)
    widths = section.widths(6.5)
    grid = doc.add_table(rows=0, cols=len(columns))
    grid.autofit = False
    for col, width in zip(grid.columns, widths):
        col.width = Inches(width)
    borders = _element("tblBorders")
    for edge in ("top", "bottom", "insideH"):
        borders.append(_element(edge, val="single", sz=4, color="D7DFEA"))
    grid._tbl.tblPr.insert_element_before(borders, "w:tblLayout", "w:tblLook")
    for index, values in enumerate([columns, *section.rows()]):
        if index % 20 == 0:
            check()
        row = grid.add_row()
        props = row._tr.get_or_add_trPr()
        props.append(_element("cantSplit"))
        if index == 0:
            props.append(_element("tblHeader"))
        for cell, name, width, value in zip(row.cells, columns, widths, values):
            cell.width = Inches(width)
            if not index or index % 2 == 0:
                cell._tc.get_or_add_tcPr().append(_element("shd", fill="24395B" if not index else "F3F6FA"))
            p = cell.paragraphs[0]
            fmt = p.paragraph_format
            fmt.space_before = fmt.space_after = Pt(4)
            fmt.keep_with_next = not index
            if name in section.numeric:
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            run = p.add_run(value)
            run.font.size = Pt(10)
            if not index:
                run.bold = True
                run.font.color.rgb = RGBColor.from_string("FFFFFF")


def render(title, sections, check):
    doc = Document()
    _styles(doc)
    doc.core_properties.title = title
    doc.core_properties.author = "Deskpal"
    doc.core_properties.comments = ""
    doc.add_paragraph(title, "Title")
    for i, section in enumerate(sections):
        check()
        if (i and sections[i-1].table and section.table and not
                (section.heading or section.text or section.chart)):
            # A paragraph boundary prevents Word merging adjacent tables.
            doc.add_paragraph().paragraph_format.line_spacing = Pt(6)
        if section.heading:
            doc.add_heading(section.heading, level=1)
        for line in section.text.splitlines():
            if line.strip():
                doc.add_paragraph(line)
        if section.chart:
            pic = doc.add_picture(BytesIO(chart_png(section.chart)), width=Inches(6.45))
            pic._inline.docPr.set("descr", section.chart.title)
        if section.table:
            _table(doc, section, check)
    target = BytesIO()
    doc.save(target)
    return target.getvalue()
