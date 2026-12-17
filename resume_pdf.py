"""
resume_pdf.py - builds the Resume / CV PDF in one of 4 templates.

    build_pdf(data, template=1..4, doc_type="RESUME" | "CV") -> bytes

`data` is a dict:
    name, title, phone, email, city, summary,
    edu:      [{degree, college, years, score}]
    exp:      [{role, company, years, points: [str]}]
    projects: [{name, desc}]
    skills:   [str]      langs: [str]
    dob: str             hobbies: [str]      (dob / hobbies used for CV)
"""
import re
from io import BytesIO
from pathlib import Path

from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

PW, PH = A4
FONT_DIR = Path(__file__).parent / "fonts"
for _n, _f in {"Sans": "DejaVuSans.ttf", "SansB": "DejaVuSans-Bold.ttf", "SansI": "DejaVuSans-Oblique.ttf",
               "Ser": "DejaVuSerif.ttf", "SerB": "DejaVuSerif-Bold.ttf"}.items():
    pdfmetrics.registerFont(TTFont(_n, str(FONT_DIR / _f)))

hx = HexColor


# ----------------------------------------------------------------- helpers
def clean(s):
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", str(s or "")).strip()


def break_word(word, font, size, maxw):
    parts, cur = [], ""
    for ch in word:
        if stringWidth(cur + ch, font, size) > maxw and cur:
            parts.append(cur)
            cur = ch
        else:
            cur += ch
    parts.append(cur)
    return parts


def wrap(text, font, size, maxw):
    lines = []
    for raw in clean(text).split("\n"):
        cur = ""
        for w in raw.split():
            t = (cur + " " + w).strip()
            if stringWidth(t, font, size) <= maxw:
                cur = t
                continue
            if cur:
                lines.append(cur)
            if stringWidth(w, font, size) > maxw:
                *head, cur = break_word(w, font, size, maxw)
                lines.extend(head)
            else:
                cur = w
        lines.append(cur)
    return [l for l in lines if l is not None]


def fit_size(text, font, size, maxw, min_size=14):
    while size > min_size and stringWidth(text, font, size) > maxw:
        size -= 1
    return size


def initials(name):
    parts = [p for p in clean(name).split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def contact_items(d):
    return [x for x in (d.get("phone"), d.get("email"), d.get("city")) if x]


# ----------------------------------------------------------------- doc engine
class Doc:
    def __init__(self, st):
        self.st = st
        self.buf = BytesIO()
        self.c = canvas.Canvas(self.buf, pagesize=A4)
        self.page = 1
        st["decor"](self, 1)
        self.y = st["top1"]

    def new_page(self):
        self.c.showPage()
        self.page += 1
        self.st["decor"](self, self.page)
        self.y = self.st["top2"]

    def need(self, h):
        if self.y - h < self.st["bottom"]:
            self.new_page()

    def text(self, x, base, s, font, size, color, align="l"):
        c = self.c
        c.setFont(font, size)
        c.setFillColor(color)
        {"l": c.drawString, "r": c.drawRightString, "c": c.drawCentredString}[align](x, base, s)

    def para(self, s, x, w, font=None, size=None, color=None, lead=None):
        st = self.st
        font, size = font or st["bf"], size or st["bsz"]
        color, lead = color or st["bc"], lead or st["lead"]
        for ln in wrap(s, font, size, w):
            self.need(lead)
            self.text(x, self.y - size, ln, font, size, color)
            self.y -= lead

    def heading(self, title, x, w):
        st, c = self.st, self.c
        self.need(st["hsz"] + 34)
        y, sz, t = self.y, st["hsz"], title.upper()
        if st["hs"] == "bar":
            c.setFillColor(st["ac"])
            c.roundRect(x, y - sz - 1, 4, sz + 1, 2, stroke=0, fill=1)
            self.text(x + 11, y - sz, t, st["hf"], sz, st["hc"])
        else:
            self.text(x, y - sz, t, st["hf"], sz, st["hc"])
        if st["hs"] == "rule":
            c.setStrokeColor(st["rc"])
            c.setLineWidth(0.8)
            c.line(x, y - sz - 6, x + w, y - sz - 6)
        if st["hs"] == "short":
            c.setFillColor(st["ac"])
            c.roundRect(x, y - sz - 10, 34, 2.5, 1, stroke=0, fill=1)
        self.y = y - sz - 17

    def entry(self, title, org, date, bullets, x, w):
        st, c = self.st, self.c
        self.need(st["tsz"] + st["osz"] + st["lead"] + 12)
        dw = stringWidth(date, st["df"], st["dsz"]) + 10 if date else 0
        t_lines = wrap(title, st["tf"], st["tsz"], w - dw)
        for i, ln in enumerate(t_lines):
            self.need(st["tsz"] + 4)
            self.text(x, self.y - st["tsz"], ln, st["tf"], st["tsz"], st["tc"])
            if i == 0 and date:
                self.text(x + w, self.y - st["tsz"], date, st["df"], st["dsz"], st["gc"], "r")
            self.y -= st["tsz"] + 4
        self.y -= 1
        if org:
            self.para(org, x, w, st["of"], st["osz"], st["oc"], st["osz"] + 4)
            self.y -= 3
        self.bullets(bullets, x, w)
        self.y -= 9

    def bullets(self, items, x, w):
        st, c = self.st, self.c
        for b in items:
            for i, ln in enumerate(wrap(b, st["bf"], st["bsz"], w - 12)):
                self.need(st["lead"])
                if i == 0:
                    c.setFillColor(st["ac"])
                    c.circle(x + 3, self.y - st["bsz"] * 0.45, 1.7, stroke=0, fill=1)
                self.text(x + 12, self.y - st["bsz"], ln, st["bf"], st["bsz"], st["bc"])
                self.y -= st["lead"]

    def kv_rows(self, rows, x, w, label_w=122):
        st = self.st
        for k, v in rows:
            lines = wrap(v, st["bf"], st["bsz"], w - label_w)
            self.need(st["lead"] * len(lines))
            self.text(x, self.y - st["bsz"], k, "SansB", st["bsz"], st["tc"])
            for ln in lines:
                self.text(x + label_w, self.y - st["bsz"], ln, st["bf"], st["bsz"], st["bc"])
                self.y -= st["lead"]


RES_TITLES = {"profile": "Profile", "skills": "Skills", "exp": "Experience", "projects": "Projects",
              "edu": "Education", "langs": "Languages"}
CV_TITLES = {"profile": "Career Objective", "edu": "Academic Qualification", "exp": "Work Experience",
             "projects": "Projects", "skills": "Skills", "achievements": "Achievements & Certifications",
             "hobbies": "Hobbies & Interests", "personal": "Personal Details"}


def spaced(s):
    return "   ".join(" ".join(w) for w in s.split())


def main_sections(doc, d, x, w, secs, doc_type):
    """RESUME: short and career-focused, in the template's own order.
    CV: academic-first, with achievements, hobbies, personal details and a signed declaration."""
    cv = doc_type == "CV"
    if cv:
        order = [s for s in ("profile", "edu", "exp", "projects", "skills") if s in secs] + ["achievements", "hobbies", "personal"]
    else:
        order = [s for s in secs if s in RES_TITLES]
    T = CV_TITLES if cv else RES_TITLES
    for s in order:
        if s == "profile" and d.get("summary"):
            doc.heading(T[s], x, w)
            doc.para(d["summary"], x, w)
            doc.y -= 12
        elif s == "skills" and d.get("skills"):
            doc.heading(T[s], x, w)
            doc.para("  |  ".join(d["skills"]), x, w)
            doc.y -= 12
        elif s == "exp" and d.get("exp"):
            doc.heading(T[s], x, w)
            for e in d["exp"]:
                doc.entry(e["role"], e.get("company"), e.get("years"), e.get("points", []), x, w)
            doc.y -= 4
        elif s == "projects" and d.get("projects"):
            doc.heading(T[s], x, w)
            for p in d["projects"]:
                doc.entry(p["name"], "", "", [p["desc"]] if p.get("desc") else [], x, w)
            doc.y -= 4
        elif s == "edu" and d.get("edu"):
            doc.heading(T[s], x, w)
            for e in d["edu"]:
                org = e.get("college", "") + (f"  |  {e['score']}" if e.get("score") else "")
                doc.entry(e["degree"], org, e.get("years"), [], x, w)
            doc.y -= 4
        elif s == "langs" and d.get("langs"):
            doc.heading("Languages", x, w)
            doc.para("  |  ".join(d["langs"]), x, w)
            doc.y -= 8
        elif s == "achievements" and d.get("achievements"):
            doc.heading(T[s], x, w)
            doc.bullets(d["achievements"], x, w)
            doc.y -= 10
        elif s == "hobbies" and d.get("hobbies"):
            doc.heading(T[s], x, w)
            doc.para(", ".join(d["hobbies"]), x, w)
            doc.y -= 12
        elif s == "personal":
            rows = [("Father's Name", d.get("father")), ("Date of Birth", d.get("dob")), ("Gender", d.get("gender")),
                    ("Marital Status", d.get("marital")), ("Nationality", d.get("nationality") or "Indian"),
                    ("Languages Known", ", ".join(d.get("langs", []))), ("Address", d.get("address"))]
            rows = [(k, v) for k, v in rows if v]
            doc.heading(T[s], x, w)
            doc.kv_rows(rows, x, w)
            doc.y -= 12
    if cv:
        st, c = doc.st, doc.c
        doc.need(120)
        doc.heading("Declaration", x, w)
        doc.para("I hereby declare that the information given above is true and correct to the best of my knowledge and belief.", x, w)
        doc.y -= 22
        y = doc.y
        doc.text(x, y - st["bsz"], f"Place: {d.get('city', '')}", st["bf"], st["bsz"], st["bc"])
        doc.text(x, y - st["bsz"] - 20, "Date:  ____ / ____ / ________", st["bf"], st["bsz"], st["bc"])
        c.setStrokeColor(st["rc"])
        c.setLineWidth(0.8)
        c.line(x + w - 140, y - 34, x + w, y - 34)
        doc.text(x + w - 70, y - 46, clean(d.get("name", "")), st["tf"], st["bsz"], st["tc"], "c")
        doc.text(x + w - 70, y - 58, "(Signature)", st["df"], 8, st["gc"], "c")
        doc.y = y - 66


def base_style(**kw):
    st = dict(
        hf="SansB", hsz=12, hc=hx("#14285A"), hs="rule", rc=hx("#BEC6D7"), ac=hx("#14285A"),
        tf="SansB", tsz=11.5, tc=hx("#1E1E1E"), df="SansI", dsz=9.5, gc=hx("#787878"),
        of="SansI", osz=10, oc=hx("#5A5A5A"), bf="Sans", bsz=10.5, bc=hx("#373737"), lead=15,
        bottom=42,
    )
    st.update(kw)
    return st


# ----------------------------------------------------------------- template 1: classic
def tpl_classic(d, doc_type):
    navy = hx("#14285A")

    def decor(doc, page):
        if page != 1:
            return
        c = doc.c
        nm = clean(d["name"])
        if doc_type == "CV":
            doc.text(PW / 2, PH - 30, spaced("CURRICULUM VITAE"), "SansB", 7.5, hx("#8A8A8A"), "c")
        doc.text(PW / 2, PH - 58, nm, "SerB", fit_size(nm, "SerB", 28, PW - 92), navy, "c")
        doc.text(PW / 2, PH - 78, clean(d["title"]), "Ser", 12.5, hx("#646464"), "c")
        line = "   |   ".join(contact_items(d))
        doc.text(PW / 2, PH - 98, line, "Sans", fit_size(line, "Sans", 9, PW - 92, 6), hx("#505050"), "c")
        c.setStrokeColor(navy)
        c.setLineWidth(1.6)
        c.line(46, PH - 110, PW - 46, PH - 110)

    st = base_style(hf="SerB", hsz=13.5, top1=PH - 132, top2=PH - 46, decor=decor)
    doc = Doc(st)
    main_sections(doc, d, 46, PW - 92, ["profile", "exp", "projects", "edu", "skills", "langs", "personal"], doc_type)
    return doc


# ----------------------------------------------------------------- template 2: modern sidebar
def tpl_modern(d, doc_type):
    navy, gold = hx("#16285C"), hx("#FFD050")
    SBW = 190

    def decor(doc, page):
        c = doc.c
        c.setFillColor(navy)
        c.rect(0, 0, SBW, PH, stroke=0, fill=1)
        if page != 1:
            return
        cx, cy = SBW / 2, PH - 78
        c.setFillColor(gold)
        c.circle(cx, cy, 43, stroke=0, fill=1)
        c.setFillColor(hx("#325096"))
        c.circle(cx, cy, 39, stroke=0, fill=1)
        doc.text(cx, cy - 9, initials(d["name"]), "SansB", 27, white, "c")
        y = PH - 160

        def sb_head(t):
            nonlocal y
            doc.text(22, y, t, "SansB", 10, gold)
            c.setStrokeColor(hx("#46629F"))
            c.setLineWidth(0.8)
            c.line(22, y - 6, SBW - 22, y - 6)
            y -= 24

        def sb_items(items):
            nonlocal y
            for it in items:
                lines = wrap(it, "Sans", 9.5, SBW - 22 - 36)
                c.setFillColor(gold)
                c.circle(26, y + 3, 1.8, stroke=0, fill=1)
                for ln in lines:
                    doc.text(34, y, ln, "Sans", 9.5, white)
                    y -= 13.5
                y -= 4
            y -= 8

        sb_head("CONTACT")
        sb_items(contact_items(d))
        if d.get("skills"):
            sb_head("SKILLS")
            sb_items(d["skills"][:12])
        if d.get("langs") and doc_type != "CV":
            sb_head("LANGUAGES")
            sb_items(d["langs"][:5])

    X, W_ = SBW + 28, PW - SBW - 28 - 34
    st = base_style(hf="SansB", hsz=11.5, hs="bar", ac=hx("#00AAD2"), hc=navy, top1=PH - 112, top2=PH - 46, decor=decor)
    doc = Doc(st)
    nm = clean(d["name"])
    if doc_type == "CV":
        doc.text(X, PH - 38, spaced("CURRICULUM VITAE"), "SansB", 7.5, hx("#8A8A8A"))
    doc.text(X, PH - 62, nm, "SansB", fit_size(nm, "SansB", 25, W_), navy)
    doc.text(X, PH - 82, clean(d["title"]).upper(), "SansB", 10.5, hx("#0096C8"))
    doc.c.setStrokeColor(hx("#D7DEEB"))
    doc.c.setLineWidth(0.8)
    doc.c.line(X, PH - 94, PW - 34, PH - 94)
    main_sections(doc, d, X, W_, ["profile", "exp", "projects", "edu"], doc_type)
    return doc


# ----------------------------------------------------------------- template 3: creative header
def tpl_creative(d, doc_type):
    teal, teal2 = hx("#0C787D"), hx("#14AAA0")
    PANEL_W = 185
    PX = PW - PANEL_W + 18
    PWID = PANEL_W - 36

    def decor(doc, page):
        c = doc.c
        top = PH - 150 if page == 1 else PH
        c.setFillColor(hx("#EDF6F5"))
        c.rect(PW - PANEL_W, 0, PANEL_W, top, stroke=0, fill=1)
        if page != 1:
            return
        c.saveState()
        p = c.beginPath()
        p.rect(0, PH - 150, PW, 150)
        c.clipPath(p, stroke=0, fill=0)
        try:
            c.linearGradient(0, PH - 150, PW, PH, (hx("#086473"), hx("#1EBEAA")), extend=False)
        except Exception:
            c.setFillColor(teal)
            c.rect(0, PH - 150, PW, 150, stroke=0, fill=1)
        c.restoreState()
        c.setFillColor(white)
        c.circle(76, PH - 76, 40, stroke=0, fill=1)
        c.setFillColor(hx("#129696"))
        c.circle(76, PH - 76, 35, stroke=0, fill=1)
        doc.text(76, PH - 85, initials(d["name"]), "SansB", 24, white, "c")
        nm = clean(d["name"])
        if doc_type == "CV":
            doc.text(137, PH - 30, spaced("CURRICULUM VITAE"), "SansB", 7.5, hx("#BFF3EC"))
        doc.text(136, PH - 62, nm, "SansB", fit_size(nm, "SansB", 26, PW - 136 - 28), white)
        doc.text(137, PH - 84, clean(d["title"]), "Sans", 12.5, hx("#D7FAF5"))
        x, y = 137, PH - 112
        for it in contact_items(d):
            w = stringWidth(it, "Sans", 8.8) + 22
            if x + w > PW - 20:
                x, y = 137, y - 15
            c.setFillColor(hx("#FFE078"))
            c.circle(x + 2, y + 3, 2.2, stroke=0, fill=1)
            doc.text(x + 9, y, it, "Sans", 9.5, white)
            x += w + 8

        py = PH - 178

        def p_head(t):
            nonlocal py
            doc.text(PX, py, t, "SansB", 10, teal)
            c.setFillColor(teal2)
            c.roundRect(PX, py - 7, 34, 2.5, 1, stroke=0, fill=1)
            py -= 26

        def chips(items):
            nonlocal py
            cx = PX
            for it in items:
                w = stringWidth(it, "Sans", 8.5) + 20
                if cx + w > PX + PWID and cx > PX:
                    cx, py = PX, py - 25
                c.setFillColor(white)
                c.setStrokeColor(teal2)
                c.setLineWidth(1)
                c.roundRect(cx, py - 15, w, 18, 9, stroke=1, fill=1)
                doc.text(cx + 10, py - 9, it, "Sans", 8.5, hx("#1E464B"))
                cx += w + 6
            py -= 36

        if d.get("skills"):
            p_head("SKILLS")
            chips(d["skills"][:14])
        if d.get("langs") and doc_type != "CV":
            p_head("LANGUAGES")
            for it in d["langs"][:5]:
                doc.text(PX, py, it, "SansB", 9, hx("#283C41"))
                py -= 16

    st = base_style(hf="SansB", hsz=12, hs="short", ac=teal2, hc=teal, top1=PH - 178, top2=PH - 46, decor=decor)
    doc = Doc(st)
    main_sections(doc, d, 34, PW - PANEL_W - 34 - 22, ["profile", "exp", "projects", "edu"], doc_type)
    return doc


# ----------------------------------------------------------------- template 4: minimal / ATS
def tpl_minimal(d, doc_type):
    black = hx("#0F0F0F")

    def decor(doc, page):
        if page != 1:
            return
        nm = clean(d["name"])
        if doc_type == "CV":
            doc.text(46, PH - 34, spaced("CURRICULUM VITAE"), "SansB", 7.5, hx("#8A8A8A"))
        doc.text(46, PH - 62, nm, "SansB", fit_size(nm, "SansB", 26, PW - 92), black)
        doc.text(46, PH - 82, clean(d["title"]), "Sans", 12, hx("#6E6E6E"))
        line = "  •  ".join(contact_items(d))
        doc.text(46, PH - 102, line, "Sans", fit_size(line, "Sans", 9, PW - 92, 6), hx("#464646"))

    st = base_style(hf="SansB", hsz=11.5, hc=black, rc=hx("#C8C8C8"), ac=hx("#3C3C3C"), tc=black, top1=PH - 128, top2=PH - 46, decor=decor)
    doc = Doc(st)
    main_sections(doc, d, 46, PW - 92, ["profile", "skills", "exp", "projects", "edu", "langs", "personal"], doc_type)
    return doc


TEMPLATES = {1: tpl_classic, 2: tpl_modern, 3: tpl_creative, 4: tpl_minimal}
TEMPLATE_NAMES = {1: "Classic", 2: "Modern", 3: "Creative", 4: "Minimal (ATS)"}


def build_pdf(data, template=1, doc_type="RESUME"):
    doc = TEMPLATES.get(int(template), tpl_classic)(data, doc_type.upper())
    doc.c.setTitle(f"{clean(data.get('name'))} - {doc_type.title()}")
    doc.c.save()
    return doc.buf.getvalue()


SAMPLE = dict(
    name="Rahul Sharma", title="Web Developer", phone="+91 98765 43210",
    email="rahul.sharma@email.com", city="Delhi, India",
    summary="Motivated web developer with 2 years of experience building responsive websites and web apps. "
            "Skilled in Python, JavaScript and SQL, with a strong focus on clean code and great user experience.",
    exp=[dict(role="Web Developer", company="ABC Tech Pvt. Ltd.", years="2023 - Present",
              points=["Built 10+ responsive client websites using HTML, CSS and JavaScript",
                      "Improved page load speed by 40% through code optimization"]),
         dict(role="Junior Developer Intern", company="XYZ Solutions", years="2022 - 2023",
              points=["Assisted in developing REST APIs with Python and Flask",
                      "Fixed bugs and wrote test cases for core modules"])],
    projects=[dict(name="E-Commerce Website", desc="Built a full-stack online store with cart, login and payment integration."),
              dict(name="Weather Dashboard", desc="Created a live weather app using public APIs and Chart.js.")],
    edu=[dict(degree="B.Tech, Computer Science", college="University of Delhi", years="2019 - 2023", score="CGPA: 8.2"),
         dict(degree="Class XII (CBSE)", college="City Public School", years="2019", score="Score: 88%")],
    skills=["Python", "JavaScript", "HTML & CSS", "SQL", "Git & GitHub"],
    langs=["English", "Hindi"], hobbies=["Cricket", "Reading", "Coding"],
    achievements=["Python for Everybody Certification, Coursera (2022)", "Winner, Inter-College Hackathon 2022"],
    father="Suresh Sharma", dob="15/08/2001", gender="Male", marital="Single", nationality="Indian",
    address="12 Civil Lines, Prayagraj, Uttar Pradesh - 211001",
)
