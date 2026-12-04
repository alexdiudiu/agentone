"""Knowledge upload parsers: TXT/Markdown/HTML/DOCX/PDF text extraction."""

import io
import zipfile

import pytest

from agentone import knowledge_parse


def minimal_pdf(text):
    stream = ("BT /F1 12 Tf 72 720 Td (%s) Tj ET" % text).encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % index + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objects) + 1)
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += b"%010d 00000 n \n" % offset
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, xref))
    return bytes(out)


def docx_bytes(paragraphs):
    W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join("<w:p><w:r><w:t>%s</w:t></w:r></w:p>" % text
                   for text in paragraphs)
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="%s"><w:body>%s</w:body></w:document>'
                % (W, body))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
    return buffer.getvalue()


def test_markdown_and_text_pass_through():
    result = knowledge_parse.parse_upload(
        "notes.md", "text/markdown", "# 标题\n\n第一段\n\n第二段".encode())
    assert result["parser"] == "markdown"
    assert "第一段" in result["text"]


def test_html_drops_script_and_keeps_blocks():
    raw = (b"<html><head><style>p{color:red}</style></head><body>"
           b"<script>alert(1)</script><h1>Title</h1><p>Hello <b>world</b></p>"
           b"</body></html>")
    result = knowledge_parse.parse_upload("page.html", "text/html", raw)
    assert "alert" not in result["text"]
    assert "color:red" not in result["text"]
    assert "Title" in result["text"] and "Hello world" in result["text"]


def test_docx_paragraphs_are_extracted():
    result = knowledge_parse.parse_upload(
        "spec.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        docx_bytes(["第一段", "第二段"]))
    assert result["parser"] == "docx"
    assert "第一段\n\n第二段" in result["text"]


def test_pdf_text_layer_is_extracted():
    result = knowledge_parse.parse_upload(
        "brief.pdf", "application/pdf", minimal_pdf("Hello PDF"))
    assert result["parser"] == "pdf"
    assert "Hello PDF" in result["text"]


def test_unsupported_and_empty_inputs_are_rejected():
    with pytest.raises(knowledge_parse.ParseError):
        knowledge_parse.parse_upload("a.exe", "application/octet-stream", b"x")
    with pytest.raises(knowledge_parse.ParseError):
        knowledge_parse.parse_upload("a.txt", "text/plain", b"")
    with pytest.raises(knowledge_parse.ParseError):
        knowledge_parse.parse_upload("a.pdf", "application/pdf", b"not a pdf")


def test_gb18030_text_is_decoded():
    result = knowledge_parse.parse_upload(
        "gbk.txt", "text/plain", "中文内容".encode("gb18030"))
    assert "中文内容" in result["text"]
