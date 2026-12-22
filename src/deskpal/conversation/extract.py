"""在后台读取用户选择的附件。只取文字和原图，不执行宏、不解析外部关系。"""

import io
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

from .uploads import Upload, UploadError, validate, MAX_ONE, MAX_TEXT, IMAGE_TYPES

TEXT_TYPES = set(
    (
        ".txt .md .markdown .rst .tex .log .csv .tsv .json .jsonl .xml .html .htm .css .yaml .yml "
        ".toml .ini .sql .py .js .jsx .ts .tsx .vue .qml .java .c .cpp .cs .h .hpp .go .rs .rb .php "
        ".kt .swift .sh .ps1 .bat .r .srt .vtt .ipynb .diff .patch"
    ).split()
)
OFFICE = {".docx", ".xlsx", ".pptx"}
FILTER = (
    "图片与文档 ("
    + " ".join("*" + t for t in sorted(TEXT_TYPES | OFFICE | set(IMAGE_TYPES) | {".pdf"}))
    + ")"
)


def _office(blob: bytes, ext: str) -> str:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        if len(z.infolist()) > 2048 or sum(i.file_size for i in z.infolist()) > 32 * 1024 * 1024:
            raise UploadError("Office 文档解压后过大，请拆分。")

        def root(key):
            xml = z.read(key)
            if b"<!DOCTYPE" in xml or b"\x00" in xml or len(xml) > 8 * 1024 * 1024:
                raise UploadError("不支持该文档的 XML 编码、大小或声明。")
            return ET.fromstring(xml)

        if ext == ".docx":
            return "\n".join(
                "".join(n.text or "" for n in p.findall(".//{*}t"))
                for p in root("word/document.xml").iterfind(".//{*}p")
            )

        def parts(pattern):
            return sorted(
                (k for k in z.namelist() if re.fullmatch(pattern, k)),
                key=lambda k: int(re.search(r"\d+", k)[0]),
            )

        if ext == ".pptx":
            return "\n".join(
                f"[幻灯片 {i}]\n" + "\n".join(n.text or "" for n in root(k).iterfind(".//{*}t"))
                for i, k in enumerate(parts(r"ppt/slides/slide\d+\.xml"), 1)
            )
        shared = (
            ["".join(s.itertext()) for s in root("xl/sharedStrings.xml")]
            if "xl/sharedStrings.xml" in z.namelist()
            else []
        )
        lines = []
        length = 0
        for i, k in enumerate(parts(r"xl/worksheets/sheet\d+\.xml"), 1):
            lines.append(f"[工作表 {i}]")
            for row in root(k).iterfind(".//{*}row"):
                cells = []
                for c in row.findall("{*}c"):
                    v = c.findtext("{*}v") or ""
                    if c.get("t") == "s":
                        v = shared[int(v)]
                    elif c.get("t") == "inlineStr":
                        v = "".join(c.itertext())
                    elif not v and c.findtext("{*}f"):
                        v = "=" + c.findtext("{*}f")
                    if v:
                        length += len(v) + len(c.get("r", "")) + 2
                        if length > MAX_TEXT:
                            raise UploadError("表格内容过长，请按工作表拆分。")
                        cells.append(c.get("r", "") + "=" + v)
                if cells:
                    lines.append("\t".join(cells))
        return "\n".join(lines) if length else ""


def _qt_content(blob: bytes, ext: str) -> str:
    from PySide6.QtCore import QBuffer, QIODevice

    device = QBuffer()
    device.setData(blob)
    device.open(QIODevice.ReadOnly)
    if ext == ".pdf":
        from PySide6.QtPdf import QPdfDocument

        doc = QPdfDocument(None)
        doc.load(device)
        if not 0 < doc.pageCount() <= 200:
            raise UploadError("PDF 加密、损坏或超过 200 页。")
        lines = []
        for i in range(doc.pageCount()):
            text = doc.getAllText(i).text().strip()
            if not text:
                raise UploadError(f"PDF 第 {i+1} 页没有可提取文字，请将该页作为图片发送。")
            lines.append(f"[第 {i+1} 页]\n{text}")
            if sum(map(len, lines)) > MAX_TEXT:
                raise UploadError("PDF 正文过长，请分段发送。")
        return "\n".join(lines)
    from PySide6.QtGui import QImageReader

    reader = QImageReader(device)
    fmt = bytes(reader.format()).decode().lower()
    if not fmt or IMAGE_TYPES.get("." + fmt) != IMAGE_TYPES[ext]:
        raise UploadError("图片格式与扩展名不一致。")
    size = reader.size()
    if size.isEmpty() or size.width() * size.height() > 24000000 or reader.read().isNull():
        raise UploadError("图片无法读取或超过 2400 万像素。")
    return ""


def _document_preview(blob: bytes, ext: str) -> str:
    from deskpal.sandbox.document import extract_document
    from deskpal.sandbox.errors import IsolationError

    try:
        summary = extract_document(blob, ext, "overview", lambda: None)
    except IsolationError as exc:
        raise UploadError(str(exc)) from None
    if ext == ".pdf":
        info = f"PDF 共 {summary['page_count']} 页。首页预览：" + summary["preview"]
    elif ext == ".docx":
        info = f"Word 有 {summary['section_count']} 个章节、{summary['table_count']} 张表。开头预览：" + summary["preview"]
    else:
        info = f"Excel 共 {summary['sheet_count']} 张工作表。前几张：" + "、".join(
            row["sheet"] for row in summary["sheets"][:8])
    return "仅为预览，完整内容需按文件名调用 read_document。\n" + info


def prepare(name: str, blob: bytes) -> Upload:
    if not isinstance(name, str) or not isinstance(blob, bytes) or not 0 < len(blob) <= MAX_ONE:
        raise UploadError("请选用非空文件，单个文件不超过 8 MiB。")
    ext = Path(name).suffix.lower()
    try:
        if sys.platform == "win32" and ext in {".docx", ".xlsx", ".pdf"}:
            text = _document_preview(blob, ext)
        elif ext in IMAGE_TYPES or ext == ".pdf":
            text = _qt_content(blob, ext)
        elif ext in OFFICE:
            text = _office(blob, ext)
        elif ext in TEXT_TYPES:
            if len(blob) > MAX_TEXT * 2:
                raise UploadError("文本过长，请拆分后发送。")
            if blob.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = blob.decode("utf-16")
            else:
                try:
                    text = blob.decode("utf-8-sig")
                except UnicodeDecodeError:
                    text = blob.decode("gb18030")
            if "\0" in text:
                raise UploadError("无法识别文本编码，请转换为 UTF-8。")
        else:
            raise UploadError("支持 PNG、JPEG、WebP、GIF、文本、代码、PDF、DOCX、XLSX 和 PPTX。")
    except UploadError:
        raise
    except Exception:
        raise UploadError("无法解析文件，请检查格式、编码及是否加密。") from None
    if ext not in IMAGE_TYPES and not text.strip():
        raise UploadError("未提取到正文，请将图片或扫描页作为图片发送。")
    result = Upload(name, blob, text, IMAGE_TYPES.get(ext, ""))
    validate((result,))
    return result
