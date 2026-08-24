"""Integration test for the OCR fallback on image-only (scanned) PDFs.

Slow: loads the OCR model. Builds a PDF whose only content is a rasterized
image of text, so there is no text layer for pypdf to read.
"""
import io

from main import _extract_file_text


def _make_scanned_pdf(text: str) -> bytes:
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (700, 200), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 60)
    except OSError:
        font = ImageFont.load_default(size=60)
    draw.text((30, 60), text, fill="black", font=font)
    png = io.BytesIO()
    img.save(png, format="PNG")

    doc = pymupdf.open()
    page = doc.new_page(width=700, height=200)
    page.insert_image(page.rect, stream=png.getvalue())
    return doc.tobytes()


def test_scanned_pdf_is_read_via_ocr():
    pdf_bytes = _make_scanned_pdf("CANVAS")

    out = _extract_file_text(pdf_bytes, "scanned.pdf", "application/pdf")

    assert "OCR" in out
    assert "CANVAS" in out.upper()
