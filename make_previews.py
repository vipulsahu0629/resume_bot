"""Dev tool: renders sample PDFs for every template -> PNG previews in assets/ (needs: pip install pypdfium2 pillow numpy)."""
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from resume_pdf import build_pdf, SAMPLE, TEMPLATE_NAMES
from preview import _render_first_page

import numpy as np
NAMES = {1: "classic", 2: "modern", 3: "creative", 4: "minimal"}
F = lambda s: ImageFont.truetype("fonts/DejaVuSans-Bold.ttf", s)


def overview(ims, title, out):
    tw = 450; th = int(tw * ims[0].height / ims[0].width)
    CW, CH = 2 * tw + 150, 2 * (th + 60) + 3 * 40 + 90
    x = np.linspace(0, 1, CW)[None, :]; y = np.linspace(0, 1, CH)[:, None]; tt = x * .5 + y * .5
    a = np.array((14, 24, 70), float); b = np.array((38, 84, 200), float)
    ov = Image.fromarray((a + (b - a) * tt[..., None]).astype("uint8"), "RGB"); od = ImageDraw.Draw(ov)
    od.text((CW / 2, 36), title, font=F(34), fill="white", anchor="mt")
    labels = ["1. Classic", "2. Modern", "3. Creative", "4. Minimal (ATS)"]
    for i, (im, lb) in enumerate(zip(ims, labels)):
        cx, cy = 50 + (i % 2) * (tw + 50), 110 + (i // 2) * (th + 100)
        sh = Image.new("L", (CW, CH), 0); ImageDraw.Draw(sh).rectangle((cx + 6, cy + 10, cx + tw + 6, cy + th + 10), fill=140)
        sh = sh.filter(ImageFilter.GaussianBlur(10)); ov.paste(Image.new("RGB", (CW, CH), (0, 0, 20)), (0, 0), sh)
        ov.paste(im.resize((tw, th), Image.LANCZOS), (cx, cy)); od = ImageDraw.Draw(ov)
        od.text((cx + tw / 2, cy + th + 14), lb, font=F(24), fill=(255, 215, 90), anchor="mt")
    ov.save(out)


for doc_type, prefix, title, out in (("RESUME", "", "Choose Your Resume Template", "assets/templates_overview.png"),
                                    ("CV", "cv_", "Choose Your CV Template", "assets/cv_overview.png")):
    ims = []
    for t in (1, 2, 3, 4):
        img, _ = _render_first_page(build_pdf(SAMPLE, t, doc_type), dpi=120)
        path = f"assets/{prefix}template_{t}_{NAMES[t]}.png"
        img.save(path)
        ims.append(img)
    overview(ims, title, out)
print("previews done")
raise SystemExit

F = lambda s: ImageFont.truetype("fonts/DejaVuSans-Bold.ttf", s)
tw = 450; th = int(tw * ims[0].height / ims[0].width)
CW, CH = 2 * tw + 150, 2 * (th + 60) + 3 * 40 + 90
import numpy as np
x = np.linspace(0, 1, CW)[None, :]; y = np.linspace(0, 1, CH)[:, None]; tt = x * .5 + y * .5
a = np.array((14, 24, 70), float); b = np.array((38, 84, 200), float)
ov = Image.fromarray((a + (b - a) * tt[..., None]).astype("uint8"), "RGB"); od = ImageDraw.Draw(ov)
od.text((CW / 2, 36), "Choose Your Resume Template", font=F(34), fill="white", anchor="mt")
labels = ["1. Classic", "2. Modern", "3. Creative", "4. Minimal (ATS)"]
for i, (im, lb) in enumerate(zip(ims, labels)):
    cx, cy = 50 + (i % 2) * (tw + 50), 110 + (i // 2) * (th + 100)
    sh = Image.new("L", (CW, CH), 0); ImageDraw.Draw(sh).rectangle((cx + 6, cy + 10, cx + tw + 6, cy + th + 10), fill=140)
    sh = sh.filter(ImageFilter.GaussianBlur(10)); ov.paste(Image.new("RGB", (CW, CH), (0, 0, 20)), (0, 0), sh)
    ov.paste(im.resize((tw, th), Image.LANCZOS), (cx, cy)); od = ImageDraw.Draw(ov)
    od.text((cx + tw / 2, cy + th + 14), lb, font=F(24), fill=(255, 215, 90), anchor="mt")
ov.save("assets/templates_overview.png")
print("previews done", ov.size)
