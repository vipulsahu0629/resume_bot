"""
preview.py - watermarked PREVIEW image shown to the customer BEFORE payment.

The preview is a low-resolution picture (not a PDF), with a tiled diagonal watermark,
so it cannot be used as the final document. Needs pypdfium2 (pip install pypdfium2).
"""
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import pypdfium2 as pdfium      # ready-made wheels for every Python version, no compiler needed

from resume_pdf import TEMPLATE_NAMES, build_pdf

FONT = str(Path(__file__).parent / "fonts" / "DejaVuSans-Bold.ttf")


def _render_first_page(pdf_bytes, dpi):
    pdf = pdfium.PdfDocument(pdf_bytes)
    pages = len(pdf)
    img = pdf[0].render(scale=dpi / 72).to_pil().convert("RGB")
    pdf.close()
    return img, pages


def watermark(img, text="PREVIEW", scale=8, alpha=78):
    """Tile a semi-transparent diagonal text across the whole image."""
    w, h = img.size
    big = max(w, h) * 2
    layer = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = ImageFont.truetype(FONT, max(22, w // scale))
    step_y = int(font.size * 2.4)
    step_x = int(d.textlength(text, font=font) * 1.45)
    for row, y in enumerate(range(0, big, step_y)):
        shift = step_x // 2 if row % 2 else 0
        for x in range(-step_x + shift, big, step_x):
            d.text((x, y), text, font=font, fill=(205, 35, 35, alpha))
    layer = layer.rotate(30, resample=Image.BICUBIC)
    left, top = (big - w) // 2, (big - h) // 2
    layer = layer.crop((left, top, left + w, top + h))
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


def _collage(pages_imgs, title):
    cw, ch = pages_imgs[0].size
    pad, label_h, title_h = 30, 54, 80
    W = 2 * cw + 3 * pad
    H = title_h + 2 * (ch + label_h) + 3 * pad
    canvas = Image.new("RGB", (W, H), (20, 36, 96))
    d = ImageDraw.Draw(canvas)
    d.text((W / 2, 26), title, font=ImageFont.truetype(FONT, 30), fill="white", anchor="mt")
    for i, im in enumerate(pages_imgs):
        x = pad + (i % 2) * (cw + pad)
        y = title_h + pad + (i // 2) * (ch + label_h + pad)
        canvas.paste(im, (x, y))
        d.text((x + cw / 2, y + ch + 12), f"{i + 1}. {TEMPLATE_NAMES[i + 1]}", font=ImageFont.truetype(FONT, 24),
               fill=(255, 215, 90), anchor="mt")
    return canvas


def make_preview(data, template, doc_type, plan="single"):
    """Returns (jpeg_bytes, number_of_pages_in_final_pdf)."""
    if plan == "pack":
        imgs, pages = [], 1
        for n in (1, 2, 3, 4):
            im, pg = _render_first_page(build_pdf(data, n, doc_type), dpi=62)
            pages = max(pages, pg)
            imgs.append(watermark(im, scale=11, alpha=56))
        out = _collage(imgs, "Your document in all 4 designs (preview)")
    else:
        im, pages = _render_first_page(build_pdf(data, template, doc_type), dpi=100)
        out = watermark(im)
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=72)
    return buf.getvalue(), pages
