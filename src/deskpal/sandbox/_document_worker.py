"""One document per Windows job. Receives bytes and selectors, never a file path."""
import csv
from datetime import date, time, timedelta
from io import BytesIO, StringIO
import json
import mmap
import re
import struct
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile


class Invalid(ValueError):
    """Only fixed, reader-authored errors may be shown to the caller."""


def check_archive(blob):
    filters = {}
    with ZipFile(BytesIO(blob)) as archive:
        entries = archive.infolist()
        if (len(entries) > 2048 or len(set(archive.namelist())) != len(entries)
                or sum(item.file_size for item in entries) > 32 << 20):
            raise Invalid("Office 文档解压后过大或目录异常，请拆分。")
        for item in entries:
            if item.flag_bits & 1:
                raise Invalid("请先提供未加密的文档。")
            if item.filename.lower().endswith((".xml", ".rels")):
                if item.file_size > 8 << 20:
                    raise Invalid("Office 文档内部结构过大，请拆分后读取。")
                xml = archive.read(item)
                if b"\0" in xml or b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                    raise Invalid("不支持该 Office 文档的编码或 XML 声明。")
                # The report writer sets an auto-filter around just the data table.
                # Read-only openpyxl does not surface this field.
                if item.filename.startswith("xl/worksheets/") and b"autoFilter" in xml:
                    for _, element in ET.iterparse(BytesIO(xml)):
                        if element.tag.split("}")[-1] == "autoFilter":
                            ref = element.get("ref", "").replace("$", "").upper()
                            if re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}:[A-Z]{1,3}[1-9]\d{0,6}", ref):
                                filters[item.filename] = ref
                            break
                        element.clear()
    return filters


def slices(items, args):
    """Paginate a sequence of labelled blocks without cutting off a long paragraph."""
    offset, limit = args.get("offset", 0), args.get("limit", 4000)
    text = "\n".join(items)
    if offset > len(text):
        raise Invalid("起始偏移量超过所选内容。")
    end = min(offset + limit, len(text))
    return dict(text=text[offset:end], offset=offset, total_chars=len(text),
                next_offset=end if end < len(text) else None)


def matches(rows, args):
    query = args["query"].strip().lower()
    if not query:
        raise Invalid("请提供非空关键词。")
    offset, limit = args.get("offset", 0), args.get("hits", 12)
    count, found = 0, []
    for location, text in rows:
        pos = text.lower().find(query)
        if pos < 0:
            continue
        if count >= offset:
            if len(found) == limit:
                return dict(matches=found, next_offset=count)
            found.append(dict(**location, snippet=text[max(0, pos-62):pos+len(query)+90]))
        count += 1
    return dict(matches=found, next_offset=None)


def attr(node, name):
    if node is not None:
        return next((v for k, v in node.attrib.items() if k.split("}")[-1] == name), "")
    return ""


def heading_level(value):
    match = re.fullmatch(r"(?:heading|标题)\s*([1-9])", value.strip(), re.I)
    return int(match[1]) if match else 0


def outline(node):
    val = attr(node.find("./{*}pPr/{*}outlineLvl"), "val")
    return int(val)+1 if val.isdigit() and int(val) < 9 else 0


def word_text(p):
    pieces = []
    for node in p.iter():
        tag = node.tag.split("}")[-1]
        if tag == "t":
            pieces.append(node.text or "")
        elif tag in {"tab", "br", "cr"}:
            pieces.append("\t" if tag == "tab" else "\n")
    return "".join(pieces).strip()


def word(blob, args):
    styles = {}
    with ZipFile(BytesIO(blob)) as archive:
        if "word/styles.xml" in archive.namelist():
            for style in ET.fromstring(archive.read("word/styles.xml")).findall("{*}style"):
                styles[attr(style, "styleId")] = outline(style) or heading_level(attr(style.find("{*}name"), "val"))
        root = ET.fromstring(archive.read("word/document.xml"))
    blocks, sections = [], []
    tables = 0

    def visit(body):
        nonlocal tables
        for node in body:
            tag = node.tag.split("}")[-1]
            if tag == "p":
                value = word_text(node)
                if not value:
                    continue
                style = attr(node.find("./{*}pPr/{*}pStyle"), "val")
                level = outline(node) or styles.get(style) or heading_level(style)
                if level:
                    sections.append(dict(section=len(sections)+1, level=level, title=value[:120], block=len(blocks)+1))
                blocks.append((dict(section=len(sections), block=len(blocks)+1), value))
            elif tag == "tbl":
                tables += 1
                for i, row in enumerate(node.findall("{*}tr"), 1):
                    values = [" ".join(word_text(p) for p in c.iterfind(".//{*}p")) for c in row.findall("{*}tc")]
                    blocks.append((dict(section=len(sections), table=tables, row=i, block=len(blocks)+1),
                                   f"[表{tables} 第{i}行] " + "\t".join(values)))
            elif tag in {"sdt", "sdtContent", "customXml", "ins"}:
                visit(node)

    body = root.find("{*}body")
    visit(body if body is not None else root)
    if not blocks:
        raise Invalid("Word 正文没有可提取的文字或表格。")
    if args["mode"] == "overview":
        offset = args.get("offset", 0)
        return dict(block_count=len(blocks), table_count=tables, section_count=len(sections),
                    sections=sections[offset:offset+30], preview=slices((v for _, v in blocks[:6]), {"limit": 420})["text"],
                    next_offset=offset+30 if len(sections) > offset+30 else None)
    section = args.get("section")
    if section is not None:
        if not 1 <= section <= len(sections):
            raise Invalid("章节编号不存在，请先查看目录。")
        current = sections[section-1]
        end = next((s["block"]-1 for s in sections[section:] if s["level"] <= current["level"]), len(blocks))
        blocks = blocks[current["block"]-1:end]
    if args["mode"] == "search":
        return matches(blocks, args)
    return dict(section=section, **slices((v for _, v in blocks), args))


def pdf(blob, args):
    import os
    # PySide prepends its own runtime to PATH. The job inherits no user PATH.
    os.environ["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")
    from PySide6.QtCore import QCoreApplication, QBuffer, QIODevice
    from PySide6.QtPdf import QPdfBookmarkModel, QPdfDocument
    app = QCoreApplication([])
    buf = QBuffer()
    buf.setData(blob)
    buf.open(QIODevice.OpenModeFlag.ReadOnly)
    doc = QPdfDocument(app)
    doc.load(buf)
    count = doc.pageCount()
    if not 0 < count <= 500:
        raise Invalid("PDF 加密、损坏或超过 500 页。")
    if args["mode"] == "overview":
        bookmarks = QPdfBookmarkModel(doc)
        bookmarks.setDocument(doc)
        role = QPdfBookmarkModel.Role
        pending = [(bookmarks.index(i, 0), 1) for i in reversed(range(bookmarks.rowCount()))]
        offset = args.get("offset", 0)
        index, outline_rows = 0, []
        while pending and len(outline_rows) < 30:
            item, level = pending.pop()
            if index >= offset:
                outline_rows.append(dict(title=str(item.data(role.Title))[:120],
                                         page=int(item.data(role.Page))+1, level=level))
            index += 1
            for i in reversed(range(bookmarks.rowCount(item))):
                pending.append((bookmarks.index(i, 0, item), level+1))
        return dict(page_count=count, bookmarks=outline_rows, next_offset=index if pending else None,
                    preview=doc.getAllText(0).text().strip()[:420],
                    note="仅提取文字。空白页或扫描页无文本时，请单独提供图片。")
    start = args.get("page", 1)
    end = args.get("end_page", count if args["mode"] == "search" else start)
    if not 1 <= start <= end <= count:
        raise Invalid("页码超出范围，请核对总页数。")
    if args["mode"] == "read" and end-start >= 10:
        raise Invalid("一次最多读取连续 10 页。")
    skipped = []

    def pages():
        for page in range(start, end+1):
            value = doc.getAllText(page-1).text().strip()
            if not value:
                skipped.append(page)
            yield page, value

    if args["mode"] == "search":
        result = matches(((dict(page=page, line=i), line) for page, value in pages()
                          for i, line in enumerate(value.splitlines(), 1)), args)
    else:
        result = slices((f"[第 {page} 页]\n" + (value or "（无可提取文字）") for page, value in pages()), args)
    return dict(page_count=count, page=start, end_page=end, pages_without_text=skipped, **result)


def cell_value(cell):
    value = cell.value
    if value is None:
        return "", "empty"
    if cell.data_type == "f":
        return str(getattr(value, "text", value) or "（公式）"), "formula"
    if cell.data_type == "e":
        return str(value), "error"
    if isinstance(value, (date, time, timedelta)):
        return str(value), "date"
    if isinstance(value, bool):
        return str(value), "boolean"
    return str(value), "number" if cell.data_type == "n" else "text"


def excel(blob, args, filters):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter as col, range_boundaries
    book = load_workbook(BytesIO(blob), read_only=True, keep_links=False, data_only=False)
    try:
        sheets = book.worksheets
        if not 1 <= len(sheets) <= 100:
            raise Invalid("工作簿需包含 1 至 100 张工作表。")
        if args["mode"] == "overview":
            labels = []
            offset = args.get("offset", 0)
            for sheet in sheets[offset:offset+16]:
                info = dict(sheet=sheet.title, rows=sheet.max_row, columns=sheet.max_column, state=sheet.sheet_state)
                area = filters.get(getattr(sheet, "_worksheet_path", None))
                left, top, right = 1, 1, min(8, sheet.max_column or 8)
                if area:
                    start, row, end, last = range_boundaries(area)
                    if (1 <= start <= end <= min(16384, sheet.max_column or 16384)
                            and 1 <= row <= last <= min(1048576, sheet.max_row or 1048576)):
                        info["filter_range"] = area
                        left, top, right = start, row, min(start+11, end)
                sample = next(sheet.iter_rows(min_row=top, max_row=top, min_col=left, max_col=right), ())
                info["header_preview" if "filter_range" in info else "first_row"] = [cell_value(c)[0][:36] for c in sample]
                labels.append(info)
            return dict(sheet_count=len(sheets), sheets=labels,
                        next_offset=offset+16 if len(sheets) > offset+16 else None)
        if "sheet" in args:
            sheets = [s for s in sheets if s.title == args["sheet"]]
            if not sheets:
                raise Invalid("工作表不存在，请先查看工作簿概览。")
        elif len(sheets) > 1 and args["mode"] != "search":
            raise Invalid("工作簿有多张表，请指定 sheet 工作表名。")

        def bounds(sheet):
            if sheet.max_row is None or sheet.max_column is None:
                sheet.calculate_dimension(force=True)
            if "cell_range" in args:
                ref = args["cell_range"].upper()
                if not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}(:[A-Z]{1,3}[1-9]\d{0,6})?", ref):
                    raise Invalid("请使用 A1 或 A1:D20 格式的区域。")
                left, top, right, bottom = range_boundaries(ref)
            else:
                left, top, right, bottom = 1, 1, sheet.max_column, sheet.max_row
            if not (1 <= left <= right <= min(16384, sheet.max_column)
                    and 1 <= top <= bottom <= min(1048576, sheet.max_row)):
                raise Invalid("区域超出工作表范围，请核对起止单元格。")
            if (right-left+1)*(bottom-top+1) > 100000 or right-left >= 256:
                raise Invalid("区域过大，请指定不超过 10 万格、256 列的 cell_range。")
            return left, top, right, bottom

        def cells():
            for sheet in sheets:
                left, top, right, bottom = bounds(sheet)
                for row in sheet.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right):
                    for cell in row:
                        if cell.value is not None:
                            yield dict(sheet=sheet.title, cell=cell.coordinate), cell_value(cell)[0]

        if args["mode"] == "search":
            return matches(cells(), args)
        sheet = sheets[0]
        left, top, right, bottom = bounds(sheet)
        area = f"{col(left)}{top}:{col(right)}{bottom}"
        table = args["mode"] == "table"
        if table and (right-left >= 24 or bottom-top > 10000):
            raise Invalid("参与分析的 Excel 区域最多 24 列、10000 行数据，首行为表头。")
        if not table and right-left >= 32:
            raise Invalid("一次阅读最多 32 列，请缩小区域。")
        offset = args.get("offset", 0)
        if top+offset > bottom:
            raise Invalid("起始行偏移量超出所选范围。")
        target = StringIO(newline="")
        writer = csv.writer(target)
        data, used = [], 0
        for i, row in enumerate(sheet.iter_rows(min_row=top+offset, max_row=bottom,
                                                min_col=left, max_col=right), top+offset):
            values, types = zip(*(cell_value(c) for c in row))
            if table:
                if "formula" in types or "error" in types:
                    raise Invalid("区域中有公式或错误值，请先转为确定的值或选择其他区域。")
                writer.writerow(values)
                if target.tell() > 1 << 20:
                    raise Invalid("区域转为 CSV 后过大，请缩小范围。")
            else:
                cost = sum(len(v) for v in values)
                if data and (used+cost > args.get("limit", 4000) or len(data) >= 40):
                    break
                if cost > 8000:
                    raise Invalid("单行内容过长，请缩小列范围。")
                data.append(dict(row=i, values=values, types=types))
                used += cost
        if table:
            return dict(csv=target.getvalue())
        end = offset + len(data)
        return dict(sheet=sheet.title, cell_range=area, columns=[col(i) for i in range(left, right+1)],
                    rows=data, next_offset=end if top+end <= bottom else None)
    finally:
        book.close()


def extract(blob, args):
    ext = args["ext"]
    if ext == ".pdf":
        return pdf(blob, args)
    filters = check_archive(blob)
    return word(blob, args) if ext == ".docx" else excel(blob, args, filters)


def main():
    site, tag, size = sys.argv[1:]
    sys.path.append(site)
    with mmap.mmap(-1, int(size), tagname=tag) as channel:
        if channel.read(4) != b"REQ1":
            return 3
        meta_len, data_len = struct.unpack("<II", channel.read(8))
        args = json.loads(channel.read(meta_len))
        try:
            result = extract(channel.read(data_len), args)
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
            if len(payload) > min(len(channel)-8, (2 << 20) if args["mode"] == "table" else 65536):
                raise Invalid("结果过大，请缩小阅读范围。")
        except Invalid as exc:
            payload = json.dumps(dict(error=str(exc))).encode()
        except ImportError:
            payload = json.dumps(dict(error="缺少对应文档解析依赖，请更新实验环境。")).encode()
        except Exception:
            payload = json.dumps(dict(error="无法读取文档，请检查文件格式、大小或加密状态。")).encode()
        channel.seek(4)
        channel.write(struct.pack("<I", len(payload)) + payload)
        channel.seek(0)
        channel.write(b"RES1")
    return 0


if __name__ == "__main__":
    sys.exit(main())
