"""Knowledge document parsers for upload (PDF/DOCX/HTML/Markdown/text).

Only text is kept for indexing; the original bytes are stored separately by
the caller.  PDF extraction uses the vendored pypdf wheel; DOCX and HTML use
the standard library so the image stays small.
"""
import io
import os
import zipfile
from html.parser import HTMLParser
from xml.etree import ElementTree

MAX_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000

EXTENSIONS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".md": "markdown",
    ".markdown": "markdown",
    ".html": "html",
    ".htm": "html",
    ".txt": "text",
}
MIME_TYPES = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "text/html": "html",
    "text/markdown": "markdown",
    "text/plain": "text",
}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class ParseError(ValueError):
    pass


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4",
                     "h5", "h6", "section", "article", "pre"):
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5",
                     "h6", "section", "article", "pre"):
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _docx_text(raw):
    from . import archive_safety
    try:
        archive = archive_safety.open_zip(
            raw, max_entries=archive_safety.MAX_DOCX_ENTRIES,
            max_bytes=archive_safety.MAX_DOCX_BYTES)
        xml = archive_safety.read_entry(
            archive, "word/document.xml", archive_safety.MAX_DOCX_BYTES)
    except (archive_safety.ArchiveError, KeyError) as exc:
        raise ParseError("DOCX 文件结构无效") from exc
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError as exc:
        raise ParseError("DOCX 文档 XML 无法解析") from exc
    paragraphs = []
    for paragraph in root.iter(W + "p"):
        pieces = [node.text or "" for node in paragraph.iter(W + "t")]
        if pieces:
            paragraphs.append("".join(pieces))
    return "\n\n".join(paragraphs)


def _html_text(raw):
    parser = _HTMLText()
    try:
        parser.feed(_decode(raw))
    except Exception as exc:
        raise ParseError("HTML 解析失败") from exc
    return "".join(parser.parts)


def _pdf_text(raw):
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ParseError("PDF 解析组件未安装") from exc
    try:
        reader = PdfReader(io.BytesIO(raw))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:
                raise ParseError("PDF 已加密，无法解析") from exc
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:
                pages.append("")
    except ParseError:
        raise
    except Exception as exc:
        raise ParseError("PDF 解析失败") from exc
    return "\n\n".join(text.strip() for text in pages if text.strip())


def _decode(raw):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def normalize(text):
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = []
    for char in text:
        if char in "\n\t" or ord(char) >= 32:
            cleaned.append(char)
    text = "".join(cleaned)
    lines = [line.rstrip() for line in text.split("\n")]
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def parse_upload(name, mime, raw, max_bytes=None, max_text_chars=None):
    """Return {text, parser, source_type}; raises ParseError on bad input."""
    name = str(name or "").strip()
    if not name:
        raise ParseError("文件名不能为空")
    raw = raw or b""
    if not raw:
        raise ParseError("文件内容为空")
    byte_limit = int(max_bytes or MAX_BYTES)
    if len(raw) > byte_limit:
        raise ParseError("文件超过 %d 字节限制" % byte_limit)
    kind = EXTENSIONS.get(os.path.splitext(name)[1].lower())
    if not kind:
        kind = MIME_TYPES.get(str(mime or "").split(";")[0].strip().lower())
    if not kind:
        raise ParseError("仅支持 PDF、DOCX、Markdown、HTML、TXT")
    if kind == "pdf":
        text = _pdf_text(raw)
    elif kind == "docx":
        text = _docx_text(raw)
    elif kind == "html":
        text = _html_text(raw)
    else:
        text = _decode(raw)
    text = normalize(text)
    if not text:
        raise ParseError("未从文档中提取到文本（扫描版 PDF 暂不支持）")
    text_limit = int(max_text_chars or MAX_TEXT_CHARS)
    if len(text) > text_limit:
        raise ParseError("提取文本超过 %d 字符，请拆分后上传" % text_limit)
    return {"text": text, "parser": kind, "source_type": kind}
