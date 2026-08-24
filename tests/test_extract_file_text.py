"""Tests for _extract_file_text — the pure (no-network) file parsing dispatcher."""
import io

from main import _extract_file_text


def test_docx_extracts_paragraphs_and_tables():
    from docx import Document

    doc = Document()
    doc.add_paragraph("Hello from a paragraph")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "CellA"
    table.rows[0].cells[1].text = "CellB"
    buf = io.BytesIO()
    doc.save(buf)

    out = _extract_file_text(
        buf.getvalue(),
        "notes.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )

    assert "Hello from a paragraph" in out
    assert "CellA" in out
    assert "CellB" in out


def test_pptx_extracts_text_from_all_slides():
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    blank = prs.slide_layouts[6]
    for word in ("SlideOneWord", "SlideTwoWord"):
        slide = prs.slides.add_slide(blank)
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
        box.text_frame.text = word
    buf = io.BytesIO()
    prs.save(buf)

    out = _extract_file_text(
        buf.getvalue(),
        "lecture.pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )

    assert "SlideOneWord" in out
    assert "SlideTwoWord" in out


def test_xlsx_extracts_cell_values_per_sheet():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Grades"
    ws["A1"] = "Name"
    ws["B1"] = "Score"
    ws["A2"] = "Ada"
    ws["B2"] = 95
    buf = io.BytesIO()
    wb.save(buf)

    out = _extract_file_text(
        buf.getvalue(),
        "grades.xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    assert "Grades" in out  # sheet name
    assert "Name" in out
    assert "Ada" in out
    assert "95" in out


def test_text_file_returned_as_is():
    out = _extract_file_text(b"plain text body", "readme.txt", "text/plain")
    assert "plain text body" in out


def test_html_is_stripped():
    out = _extract_file_text(b"<p>Hello <b>World</b></p>", "page.html", "text/html")
    assert "Hello" in out
    assert "World" in out
    assert "<p>" not in out


def test_pdf_with_text_layer_is_extracted():
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Syllabus week one", fontsize=18)
    pdf_bytes = doc.tobytes()

    out = _extract_file_text(pdf_bytes, "syllabus.pdf", "application/pdf")
    assert "Syllabus week one" in out


def test_unknown_binary_reports_unsupported():
    out = _extract_file_text(b"\x00\x01\x02\x03", "archive.zip", "application/zip")
    assert "archive.zip" in out
    assert "binary" in out.lower()
