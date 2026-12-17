"""
Resume & CV Maker Bot  -  python-telegram-bot v21+

Flow:  /resume or /cv  ->  choose template (image + buttons)  ->  questions
       ->  confirm  ->  UPI QR + screenshot  ->  admin approves  ->  PDF delivered
"""
import asyncio
import html
import io
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import qrcode
from dotenv import load_dotenv
from telegram import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaDocument, InputMediaPhoto, Update)
from telegram.constants import ParseMode
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler,
                          CommandHandler, ContextTypes, ConversationHandler,
                          MessageHandler, filters)

from resume_pdf import TEMPLATE_NAMES, build_pdf

try:
    from preview import make_preview
except Exception:            # preview library (pypdfium2) not installed -> bot still works, just without the preview image
    make_preview = None

load_dotenv()
logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("resume-bot")

# ----------------------------------------------------------------- config
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
UPI_ID = os.getenv("UPI_ID", "").strip()
UPI_NAME = os.getenv("UPI_NAME", "Resume Maker").strip()
PRICE_SINGLE = int(os.getenv("PRICE_SINGLE") or os.getenv("PRICE") or 48)   # 1 document, 1 template
PRICE_PACK = int(os.getenv("PRICE_PACK") or 88)                                # same details in all 4 templates
SUPPORT = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
PRIVACY_URL = os.getenv("PRIVACY_URL", "").strip()
TEST_MODE = os.getenv("TEST_MODE", "0").strip() == "1"
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30"))
DB_PATH = os.getenv("DB_PATH", "bot.db")
EDIT_HOURS = int(os.getenv("EDIT_HOURS") or 24)    # free-edit window after delivery
FREE_EDITS = int(os.getenv("FREE_EDITS") or 1)      # how many free edit sessions per order
ASSETS = Path(__file__).parent / "assets"


def price_of(plan):
    return PRICE_PACK if plan == "pack" else PRICE_SINGLE


def doc_label(doc_type):
    return "CV" if doc_type == "CV" else "Resume"


def tpl_files(doc_type):
    p = "cv_" if doc_type == "CV" else ""
    return {1: f"{p}template_1_classic.png", 2: f"{p}template_2_modern.png",
            3: f"{p}template_3_creative.png", 4: f"{p}template_4_minimal.png"}


def overview_file(doc_type):
    return "cv_overview.png" if doc_type == "CV" else "templates_overview.png"


def order_label(r):
    return "All 4 designs" if r["plan"] == "pack" else TEMPLATE_NAMES.get(r["template"], "?")


E = html.escape


# ----------------------------------------------------------------- database
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with closing(db()) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT,
            doc_type TEXT, template INTEGER, data TEXT, status TEXT, amount INTEGER,
            created_at TEXT, updated_at TEXT, plan TEXT DEFAULT 'single',
            edits_used INTEGER DEFAULT 0, delivered_at TEXT)""")
        cols = [r["name"] for r in con.execute("PRAGMA table_info(orders)")]
        for col, ddl in (("plan", "TEXT DEFAULT 'single'"), ("edits_used", "INTEGER DEFAULT 0"), ("delivered_at", "TEXT")):
            if col not in cols:          # upgrade an older bot.db
                con.execute(f"ALTER TABLE orders ADD COLUMN {col} {ddl}")
        con.commit()


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def create_order(user, doc_type, template, data, status, plan="single"):
    with closing(db()) as con:
        cur = con.execute(
            "INSERT INTO orders(user_id,username,doc_type,template,data,status,amount,created_at,updated_at,plan) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (user.id, user.username or "", doc_type, template, json.dumps(data), status, price_of(plan), now(), now(), plan))
        con.commit()
        return cur.lastrowid


def get_order(oid):
    with closing(db()) as con:
        return con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()


def set_status(oid, status):
    with closing(db()) as con:
        con.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?", (status, now(), oid))
        con.commit()


def mark_delivered(oid, status):
    with closing(db()) as con:
        con.execute("UPDATE orders SET status=?, delivered_at=?, updated_at=? WHERE id=?", (status, now(), now(), oid))
        con.commit()


def update_order_data(oid, data, used_edit=False):
    with closing(db()) as con:
        con.execute("UPDATE orders SET data=?, edits_used=COALESCE(edits_used,0)+?, updated_at=? WHERE id=?",
                    (json.dumps(data), 1 if used_edit else 0, now(), oid))
        con.commit()


def latest_delivered(uid):
    with closing(db()) as con:
        return con.execute("SELECT * FROM orders WHERE user_id=? AND status IN ('delivered','test_delivered') ORDER BY id DESC LIMIT 1",
                           (uid,)).fetchone()


def latest_order(uid, statuses):
    q = ",".join("?" * len(statuses))
    with closing(db()) as con:
        return con.execute(f"SELECT * FROM orders WHERE user_id=? AND status IN ({q}) ORDER BY id DESC LIMIT 1",
                           (uid, *statuses)).fetchone()


def user_orders(uid, limit=5):
    with closing(db()) as con:
        return con.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall()


def wipe_user_data(uid):
    with closing(db()) as con:
        con.execute("UPDATE orders SET data='{}', updated_at=? WHERE user_id=?", (now(), uid))
        con.commit()


def purge_old():
    cutoff = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
    stale = (datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)).isoformat(timespec="seconds")
    with closing(db()) as con:
        con.execute("UPDATE orders SET data='{}' WHERE created_at < ? AND data != '{}'", (cutoff, ))
        con.execute("UPDATE orders SET status='expired' WHERE status='awaiting_payment' AND created_at < ?", (stale,))
        con.commit()


# ----------------------------------------------------------------- input parsers
SKIP = {"skip", "no", "none", "na", "n/a", "-", "nil"}
FRESHER = SKIP | {"fresher", "fresh", "no experience"}


def lines_of(text):
    return [l.strip() for l in text.replace("\r", "").split("\n") if l.strip()]


def parts_of(line, n):
    p = [x.strip() for x in line.split("|")]
    return (p + [""] * n)[:n]


def p_text(maxlen=80, minlen=2):
    def f(t, ud):
        if len(t) < minlen:
            return False, "Please send a valid answer."
        if len(t) > maxlen:
            return False, f"Too long. Please keep it under {maxlen} characters."
        return True, t
    return f


def p_phone(t, ud):
    d = re.sub(r"\D", "", t)
    if not 10 <= len(d) <= 13:
        return False, "Please send a valid phone number (10 digits)."
    if len(d) == 10:
        return True, f"+91 {d[:5]} {d[5:]}"
    return True, "+" + d


def p_email(t, ud):
    if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", t):
        return False, "That email looks wrong. Example: rahul@gmail.com"
    return True, t


def p_summary(t, ud):
    if t.lower() in SKIP:
        return True, ""
    if len(t) > 600:
        return False, "Too long. Please keep it under 600 characters."
    return True, t


def p_edu(t, ud):
    out = []
    for l in lines_of(t)[:5]:
        deg, col, yrs, score = parts_of(l, 4)
        if not deg:
            continue
        out.append(dict(degree=deg[:80], college=col[:80], years=yrs[:20], score=score[:30]))
    if not out:
        return False, "Please send at least one education line.\nExample: B.A | Allahabad University | 2020-2023 | 72%"
    return True, out


def p_exp(t, ud):
    if t.lower() in FRESHER:
        return True, []
    out = []
    for l in lines_of(t)[:5]:
        role, comp, yrs, pts = parts_of(l, 4)
        if not role:
            continue
        points = [x.strip()[:160] for x in pts.split(";") if x.strip()][:4]
        out.append(dict(role=role[:80], company=comp[:80], years=yrs[:20], points=points))
    if not out:
        return False, "Send experience lines like the example, or type <b>fresher</b>."
    return True, out


def p_projects(t, ud):
    if t.lower() in SKIP:
        return True, []
    out = []
    for l in lines_of(t)[:4]:
        name, desc = parts_of(l, 2)
        if name:
            out.append(dict(name=name[:80], desc=desc[:200]))
    return (True, out) if out else (False, "Send lines like: Project Name | short description, or type <b>skip</b>.")


def p_list(maxitems, required=True):
    def f(t, ud):
        if not required and t.lower() in SKIP:
            return True, []
        items, seen = [], set()
        for x in re.split(r"[,\n;]", t):
            x = x.strip()
            if x and x.lower() not in seen and len(x) <= 40:
                seen.add(x.lower())
                items.append(x)
        if required and not items:
            return False, "Please send at least one item, separated by commas."
        return True, items[:maxitems]
    return f


def p_dob(t, ud):
    if t.lower() in SKIP:
        return True, ""
    if not re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}", t):
        return False, "Please use this format: DD/MM/YYYY (or type <b>skip</b>)"
    return True, t.replace("-", "/")


def opt_text(maxlen):
    def f(t, ud):
        if t.lower() in SKIP:
            return True, ""
        if len(t) > maxlen:
            return False, f"Too long. Please keep it under {maxlen} characters."
        return True, t
    return f


def p_lines(maxitems):
    def f(t, ud):
        if t.lower() in SKIP:
            return True, []
        return True, [l[:120] for l in lines_of(t)][:maxitems]
    return f


def p_choice(choices):
    def f(t, ud):
        if t.lower() in SKIP:
            return True, ""
        for c in choices:
            if t.lower() == c.lower():
                return True, c
        return False, "Please tap a button or type one of: " + ", ".join(choices)
    return f


def p_nat(t, ud):
    return True, ("Indian" if t.lower() in SKIP else t[:30])


STEPS = [
    ("name", "👤 <b>Full name?</b>\nExample: <i>Rahul Sharma</i>", p_text(50), None),
    ("title", "💼 <b>Job title / role you are applying for?</b>\nExample: <i>Web Developer</i> or <i>Fresher - Data Entry</i>", p_text(60), None),
    ("phone", "📞 <b>Phone number?</b>\nExample: <i>9876543210</i>", p_phone, None),
    ("email", "📧 <b>Email address?</b>", p_email, None),
    ("city", "📍 <b>City, State?</b>\nExample: <i>Prayagraj, Uttar Pradesh</i>", p_text(60), None),
    ("summary", "📝 <b>Short profile / career objective</b> (2-3 lines).\nOr type <b>skip</b> and I will write a professional one for you.", p_summary, None),
    ("edu", "🎓 <b>Education</b> - one per line, in this format:\n<code>Degree | College | Years | Score</code>\n\nExample:\n<code>B.A | Allahabad University | 2020-2023 | 72%\nClass XII | City Public School | 2020 | 85%</code>", p_edu, None),
    ("exp", "🏢 <b>Work experience</b> - one per line:\n<code>Role | Company | Years | point 1; point 2</code>\n\nExample:\n<code>Sales Executive | ABC Pvt Ltd | 2022-2024 | Handled 50+ clients; Increased sales by 20%</code>\n\nNo experience? Type <b>fresher</b>.", p_exp, None),
    ("projects", "🛠 <b>Projects / achievements</b> - one per line:\n<code>Name | short description</code>\n\nOr type <b>skip</b>.", p_projects, None),
    ("skills", "⚡ <b>Your skills</b>, separated by commas.\nExample: <i>MS Excel, Communication, Typing, Python</i>", p_list(14), None),
    ("langs", "🗣 <b>Languages you know</b>, separated by commas.\nExample: <i>Hindi, English</i>  (or type <b>skip</b>)", p_list(5, required=False), None),
]
CV_STEPS = [
    ("achievements", "🏆 <b>Achievements / certifications</b> - one per line (or type <b>skip</b>).\nExample:\n<code>Python Certification - Coursera (2023)\nWon 1st prize in college quiz</code>", p_lines(6), None),
    ("hobbies", "🎯 <b>Hobbies</b>, separated by commas (or type <b>skip</b>).", p_list(6, required=False), None),
    ("father", "👨 <b>Father's name?</b> (or type <b>skip</b>)", opt_text(50), None),
    ("dob", "🎂 <b>Date of birth?</b>\nFormat: <i>DD/MM/YYYY</i> (or type <b>skip</b>)", p_dob, None),
    ("gender", "⚧ <b>Gender?</b>", p_choice(["Male", "Female", "Other"]), ["Male", "Female", "Other", "Skip"]),
    ("marital", "💍 <b>Marital status?</b>", p_choice(["Single", "Married"]), ["Single", "Married", "Skip"]),
    ("nationality", "🌍 <b>Nationality?</b>\nType it, or send <b>skip</b> for Indian.", p_nat, None),
    ("address", "🏠 <b>Full postal address</b> (shown in Personal Details), or type <b>skip</b>.", opt_text(150), None),
]


def steps_for(doc_type):
    return STEPS + (CV_STEPS if doc_type == "CV" else [])


def finalize(form):
    d = dict(form)
    if not d.get("summary"):
        sk = ", ".join(d.get("skills", [])[:3])
        d["summary"] = (f"Dedicated and hardworking {d['title']} with skills in {sk}. "
                        "Eager to learn, contribute and grow in a professional environment.")
    return d


# ----------------------------------------------------------------- keyboards / texts
PLAN, CHOOSE, ASK, CONFIRM = range(4)


def tpl_keyboard():
    b = lambda n: InlineKeyboardButton(f"{n}️⃣ {TEMPLATE_NAMES[n]}", callback_data=f"tpl:{n}")
    return InlineKeyboardMarkup([[b(1), b(2)], [b(3), b(4)],
                                 [InlineKeyboardButton("🔍 See each template in detail", callback_data="tplview")]])


def plan_keyboard(doc_type):
    lab = doc_label(doc_type)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"₹{PRICE_SINGLE} • 1 {lab}", callback_data="plan:single")],
        [InlineKeyboardButton(f"₹{PRICE_PACK} • All 4 designs ⭐ Best value", callback_data="plan:pack")],
        [InlineKeyboardButton("🎨 See all designs", callback_data="tplview")]])


def plan_text(doc_type):
    lab = doc_label(doc_type)
    save = PRICE_SINGLE * 4 - PRICE_PACK
    return (f"💰 <b>Choose your plan</b>\n\n"
            f"1️⃣ <b>₹{PRICE_SINGLE}</b> - 1 {lab} in the template you choose\n\n"
            f"2️⃣ <b>₹{PRICE_PACK}</b> - your {lab} in <b>all 4 templates</b> ⭐\n"
            f"Pick the design you like best" + (f" - you save ₹{save}!" if save > 0 else "!"))


def start_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📄 Create Resume", callback_data="new:resume"),
         InlineKeyboardButton("📋 Create CV", callback_data="new:cv")],
        [InlineKeyboardButton("🎨 View Templates", callback_data="tplview")]])


async def send_photo_file(context, chat_id, filename, **kw):
    """Send an asset; cache Telegram file_id after the first upload."""
    cache = context.bot_data.setdefault("file_ids", {})
    if filename in cache:
        return await context.bot.send_photo(chat_id, cache[filename], **kw)
    with open(ASSETS / filename, "rb") as f:
        msg = await context.bot.send_photo(chat_id, f, **kw)
    cache[filename] = msg.photo[-1].file_id
    return msg


async def send_template_album(context, chat_id, doc_type):
    files = tpl_files(doc_type)
    cache = context.bot_data.setdefault("file_ids", {})
    media = [InputMediaPhoto(cache.get(fn) or open(ASSETS / fn, "rb"), caption=f"{n}. {TEMPLATE_NAMES[n]}")
             for n, fn in files.items()]
    msgs = await context.bot.send_media_group(chat_id, media)
    for (n, fn), m in zip(files.items(), msgs):
        cache[fn] = m.photo[-1].file_id


# ----------------------------------------------------------------- simple commands
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = E(update.effective_user.first_name or "there")
    await update.message.reply_text(
        f"Welcome {name}! 👋\n\nI make a professional <b>Resume or CV (PDF)</b> in minutes.\n\n"
        f"💰 <b>₹{PRICE_SINGLE}</b> - 1 document\n⭐ <b>₹{PRICE_PACK}</b> - all 4 designs of your document\n\n"
        "1️⃣ Choose a plan and template\n2️⃣ Answer a few quick questions\n3️⃣ Pay and get your PDF\n\nTap below to begin:",
        parse_mode=ParseMode.HTML, reply_markup=start_keyboard())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>How to use this bot</b>\n\n/resume - create a Resume (short, career-focused)\n"
        "/cv - create a CV (detailed, with personal details)\n/price - see plans & templates\n"
        "/status - check your orders\n/edit - one free edit after delivery\n/support - contact support\n/privacy - privacy policy\n"
        "/deletedata - delete your saved data\n/cancel - stop the current process",
        parse_mode=ParseMode.HTML)


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"💰 <b>Our plans</b>\n\n1️⃣ <b>₹{PRICE_SINGLE}</b> - 1 Resume or CV in the template you choose\n"
        f"2️⃣ <b>₹{PRICE_PACK}</b> - your Resume or CV in <b>all 4 templates</b> ⭐ (best value)\n\n"
        "Templates: " + ", ".join(TEMPLATE_NAMES.values()) + "\n\n"
        "📄 <b>Resume</b> = short, career-focused (best for jobs)\n📋 <b>CV</b> = detailed with personal details & declaration\n\n"
        "Send /resume or /cv to start.", parse_mode=ParseMode.HTML)


async def cmd_support(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = f"Need help? Contact @{E(SUPPORT)}" if SUPPORT else "Support contact is not set yet."
    await update.message.reply_text(msg, parse_mode=ParseMode.HTML)


async def cmd_privacy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if PRIVACY_URL:
        await update.message.reply_text(f"🔒 Read our Privacy Policy:\n{PRIVACY_URL}", disable_web_page_preview=True)
    else:
        await update.message.reply_text("Privacy Policy link is not set yet.")


STATUS_TEXT = {"awaiting_payment": "⏳ Waiting for payment screenshot", "pending_review": "🔎 Payment under review",
               "delivered": "✅ Delivered", "rejected": "❌ Payment not verified - send screenshot again",
               "expired": "⌛ Expired", "test_delivered": "✅ Delivered (test)"}


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = user_orders(update.effective_user.id)
    if not rows:
        await update.message.reply_text("You have no orders yet. Send /resume or /cv to create one.")
        return
    lines = [f"#{r['id']}  {doc_label(r['doc_type'])} - {order_label(r)} (₹{r['amount']})\n    {STATUS_TEXT.get(r['status'], r['status'])}"
             for r in rows]
    await update.message.reply_text("<b>Your recent orders</b>\n\n" + "\n\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_deletedata(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🗑 Yes, delete", callback_data="del:yes"),
                                InlineKeyboardButton("Cancel", callback_data="del:no")]])
    await update.message.reply_text(
        "This will delete the details saved for your orders. Payment records may be kept as required by law.\n\nContinue?",
        reply_markup=kb)


async def cb_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "del:yes":
        wipe_user_data(q.from_user.id)
        await q.edit_message_text("✅ Your saved data has been deleted.")
    else:
        await q.edit_message_text("Okay, nothing was deleted.")


async def cmd_cancel_idle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Nothing to cancel. Send /resume or /cv to start.")


async def cb_viewtemplates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ud = context.user_data
    doc_type = ud.get("doc_type", "RESUME")
    await send_template_album(context, q.message.chat_id, doc_type)
    if ud.get("doc_type") and "plan" not in ud:
        await context.bot.send_message(q.message.chat_id, "Now choose your plan 👇", reply_markup=plan_keyboard(doc_type))
        return PLAN
    if ud.get("doc_type") and "template" not in ud:
        await context.bot.send_message(q.message.chat_id, "Now choose your template 👇", reply_markup=tpl_keyboard())
        return CHOOSE
    await context.bot.send_message(q.message.chat_id, "Like one? Tap below to start 👇", reply_markup=start_keyboard())


# ----------------------------------------------------------------- conversation
async def show_plans(context, chat_id, doc_type):
    context.user_data.clear()
    context.user_data.update(doc_type=doc_type, form={}, step=0)
    await context.bot.send_message(chat_id, plan_text(doc_type), parse_mode=ParseMode.HTML, reply_markup=plan_keyboard(doc_type))


async def begin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
        doc_type = "CV" if q.data == "new:cv" else "RESUME"
    else:
        doc_type = "CV" if update.message.text.startswith("/cv") else "RESUME"
    await show_plans(context, update.effective_chat.id, doc_type)
    return PLAN


async def cb_plan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    ud, chat_id = context.user_data, q.message.chat_id
    plan = q.data.split(":")[1]
    ud["plan"], ud["step"] = plan, 0
    lab = doc_label(ud["doc_type"])
    if plan == "single":
        await send_photo_file(context, chat_id, overview_file(ud["doc_type"]),
                              caption=f"🎨 <b>Choose your {lab} template</b>\nTap a button below. (Tap 🔍 to see each one in full.)",
                              parse_mode=ParseMode.HTML, reply_markup=tpl_keyboard())
        return CHOOSE
    ud["template"] = 0   # 0 = all 4 templates
    await context.bot.send_message(
        chat_id, f"⭐ <b>All 4 designs</b> selected (₹{PRICE_PACK}).\nYou will get your {lab} in Classic, Modern, Creative and Minimal.\n\n"
                 "I will ask a few quick questions. Please type in <b>English</b>. Send /cancel anytime to stop.", parse_mode=ParseMode.HTML)
    await ask_next(context, chat_id)
    return ASK


async def cb_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    n = int(q.data.split(":")[1])
    context.user_data["template"] = n
    context.user_data["step"] = 0
    await context.bot.send_message(
        q.message.chat_id,
        f"✅ <b>{TEMPLATE_NAMES[n]}</b> template selected.\n\nI will ask a few quick questions. Please type in <b>English</b>. "
        "Send /cancel anytime to stop.", parse_mode=ParseMode.HTML)
    await ask_next(context, q.message.chat_id)
    return ASK


async def ask_next(context, chat_id):
    ud = context.user_data
    steps = steps_for(ud["doc_type"])
    i = ud["step"]
    opts = steps[i][3]
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(o, callback_data=f"opt:{o}") for o in opts]]) if opts else None
    await context.bot.send_message(chat_id, f"<b>Question {i + 1}/{len(steps)}</b>\n\n{steps[i][1]}",
                                   parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_value(context, chat_id, text):
    ud = context.user_data
    if "form" not in ud or "template" not in ud:
        await context.bot.send_message(chat_id, "Session expired. Send /resume or /cv to start again.")
        return ConversationHandler.END
    steps = steps_for(ud["doc_type"])
    key, _, parser, _ = steps[ud["step"]]
    ok, val = parser(text, ud)
    if not ok:
        await context.bot.send_message(chat_id, val, parse_mode=ParseMode.HTML)
        return ASK
    ud["form"][key] = val
    ud["step"] += 1
    if ud["step"] >= len(steps):
        return await show_confirm(context, chat_id)
    await ask_next(context, chat_id)
    return ASK


async def got_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return await handle_value(context, update.effective_chat.id, (update.message.text or "").strip()[:2000])


async def cb_option(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q, ud = update.callback_query, context.user_data
    steps = steps_for(ud.get("doc_type", "RESUME")) if "form" in ud else []
    i = ud.get("step", 10 ** 6)
    if i >= len(steps) or not steps[i][3]:
        await q.answer("This button has expired.", show_alert=True)
        return ASK
    val = q.data.split(":", 1)[1]
    if val not in steps[i][3]:
        await q.answer()
        return ASK
    await q.answer()
    await q.edit_message_reply_markup(None)
    return await handle_value(context, q.message.chat_id, "skip" if val == "Skip" else val)


async def not_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Please send your answer as a text message.")
    return ASK


async def show_confirm(context, chat_id):
    ud, f = context.user_data, context.user_data["form"]
    price = price_of(ud["plan"])
    what = "All 4 designs" if ud["plan"] == "pack" else TEMPLATE_NAMES[ud["template"]]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Confirm & Pay ₹{price}" if not TEST_MODE else "✅ Confirm (test mode: free)", callback_data="confirm")],
        [InlineKeyboardButton("🔄 Start over", callback_data="restart"), InlineKeyboardButton("❌ Cancel", callback_data="cancelc")]])
    text = ("📋 <b>Please check your details</b>\n\n"
            f"Type: <b>{doc_label(ud['doc_type'])}</b>  |  Template: <b>{what}</b>\n"
            f"Name: {E(f['name'])}\nRole: {E(f['title'])}\nPhone: {E(f['phone'])}\nEmail: {E(f['email'])}\nCity: {E(f['city'])}\n"
            f"Skills: {E(', '.join(f['skills']))}\n\n💰 Amount: <b>₹{price}</b>")
    if make_preview:
        try:
            img, pages = await asyncio.to_thread(make_preview, finalize(f), ud["template"], ud["doc_type"], ud["plan"])
            extra = f"\n📄 The final PDF has {pages} pages; the preview shows page 1." if pages > 1 else ""
            await context.bot.send_photo(
                chat_id, io.BytesIO(img),
                caption=(text + "\n\n👆 This is a <b>watermarked preview</b>. Your final PDF will not have the watermark." + extra)[:1000],
                parse_mode=ParseMode.HTML, reply_markup=kb)
            return CONFIRM
        except Exception:
            log.exception("preview failed, falling back to text")
    await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
    return CONFIRM


def make_qr(oid, amount):
    uri = f"upi://pay?pa={UPI_ID}&pn={quote(UPI_NAME)}&am={amount}&cu=INR&tn={quote(f'Resume order {oid}')}"
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def deliver(context, order, caption=None, edited=False):
    data = json.loads(order["data"] or "{}")
    if not data:
        raise ValueError("Order data is empty (deleted or expired).")
    d = finalize(data)
    doc_type, lab = order["doc_type"], doc_label(order["doc_type"])
    tail = ("\n\nNeed more help? Use /support." if edited
            else f"\n\n✏️ Need a change? Send /edit (free edit within {EDIT_HOURS} hours). Other help: /support.")
    safe = re.sub(r"[^A-Za-z0-9]+", "_", data.get("name", "document")).strip("_") or "document"
    if order["plan"] == "pack":
        caption = caption or f"🎉 <b>Your {lab} is ready in all 4 designs!</b>\nPick the one you like best."
        pdfs = await asyncio.to_thread(lambda: [(n, build_pdf(d, n, doc_type)) for n in TEMPLATE_NAMES])
        media = [InputMediaDocument(io.BytesIO(p), filename=f"{safe}_{lab}_{TEMPLATE_NAMES[n].split()[0]}.pdf",
                                    caption=(caption + tail) if i == 0 else None,
                                    parse_mode=ParseMode.HTML) for i, (n, p) in enumerate(pdfs)]
        await context.bot.send_media_group(order["user_id"], media)
    else:
        caption = caption or f"🎉 <b>Your {lab} is ready!</b>\nThank you for choosing us."
        pdf = await asyncio.to_thread(build_pdf, d, order["template"], doc_type)
        await context.bot.send_document(order["user_id"], io.BytesIO(pdf), filename=f"{safe}_{lab}.pdf",
                                        caption=caption + tail, parse_mode=ParseMode.HTML)


async def cb_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ud = context.user_data
    if "form" not in ud or "template" not in ud or "plan" not in ud:
        await q.edit_message_text("Session expired. Send /resume or /cv to start again.")
        return ConversationHandler.END
    await q.edit_message_reply_markup(None)
    chat_id, plan = q.message.chat_id, ud["plan"]
    price = price_of(plan)
    if TEST_MODE:
        oid = create_order(q.from_user, ud["doc_type"], ud["template"], ud["form"], "test_delivered", plan)
        await context.bot.send_message(chat_id, "🧪 Test mode: generating your PDF...")
        await deliver(context, get_order(oid))
        mark_delivered(oid, "test_delivered")
        ud.clear()
        return ConversationHandler.END
    oid = create_order(q.from_user, ud["doc_type"], ud["template"], ud["form"], "awaiting_payment", plan)
    what = "all 4 designs" if plan == "pack" else "1 document"
    await context.bot.send_photo(
        chat_id, make_qr(oid, price),
        caption=(f"💳 <b>Order #{oid}</b> ({what})\n\nPay <b>₹{price}</b> using this QR code, or send to UPI ID:\n<code>{E(UPI_ID)}</code>\n\n"
                 "After paying, send the <b>payment screenshot</b> here as a photo. "
                 "Your PDF will be sent after the payment is verified.\n\n"
                 "💡 Paying from the same phone? Take a screenshot of this QR and use <i>Scan from gallery</i> in your UPI app, or just copy the UPI ID."),
        parse_mode=ParseMode.HTML)
    ud.clear()
    return ConversationHandler.END


async def cb_restart(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    await show_plans(context, q.message.chat_id, context.user_data.get("doc_type", "RESUME"))
    return PLAN


async def cb_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    context.user_data.clear()
    await context.bot.send_message(q.message.chat_id, "Cancelled. Send /resume or /cv whenever you are ready.")
    return ConversationHandler.END


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text("Cancelled. Send /resume or /cv whenever you are ready.")
    return ConversationHandler.END


async def stale_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer("This session expired. Send /resume or /cv to start again.", show_alert=True)


# ----------------------------------------------------------------- payment screenshot + admin review
async def got_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg, uid = update.message, update.effective_user.id
    order = latest_order(uid, ("awaiting_payment", "rejected"))
    if not order:
        await msg.reply_text("I don't see a pending order for you. Send /resume or /cv to create one.")
        return
    set_status(order["id"], "pending_review")
    data = json.loads(order["data"] or "{}")
    u = update.effective_user
    cap = (f"💳 <b>Payment check - Order #{order['id']}</b>\nUser: {E(u.full_name)} (@{E(u.username or '-')}) <code>{uid}</code>\n"
           f"Type: {doc_label(order['doc_type'])} | Plan: {order_label(order)}\n"
           f"Name on resume: {E(data.get('name', '-'))}\nExpected amount: ₹{order['amount']}")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Approve & send PDF", callback_data=f"ap:{order['id']}"),
                                InlineKeyboardButton("❌ Reject", callback_data=f"rj:{order['id']}")]])
    if msg.photo:
        await context.bot.send_photo(ADMIN_ID, msg.photo[-1].file_id, caption=cap, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await context.bot.send_document(ADMIN_ID, msg.document.file_id, caption=cap, parse_mode=ParseMode.HTML, reply_markup=kb)
    await msg.reply_text("✅ Screenshot received. We are verifying your payment - you will get your PDF here shortly.")


async def cb_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q.from_user.id != ADMIN_ID:
        await q.answer("Not allowed.", show_alert=True)
        return
    action, oid = q.data.split(":")
    order = get_order(int(oid))
    if not order or order["status"] != "pending_review":
        await q.answer("This order was already handled.", show_alert=True)
        return
    await q.answer()
    base = q.message.caption_html or ""
    if action == "ap":
        try:
            await deliver(context, order)
            mark_delivered(order["id"], "delivered")
            await q.edit_message_caption(base + "\n\n✅ <b>Approved & delivered</b>", parse_mode=ParseMode.HTML, reply_markup=None)
        except Exception as ex:
            log.exception("delivery failed")
            await q.edit_message_caption(base + f"\n\n⚠️ <b>Delivery failed:</b> {E(str(ex))}", parse_mode=ParseMode.HTML,
                                         reply_markup=q.message.reply_markup)
    else:
        set_status(order["id"], "rejected")
        await q.edit_message_caption(base + "\n\n❌ <b>Rejected</b>", parse_mode=ParseMode.HTML, reply_markup=None)
        await context.bot.send_message(
            order["user_id"],
            f"❌ We could not verify the payment for order #{order['id']}.\nPlease send a clear screenshot showing the successful "
            f"payment of ₹{order['amount']} (with the transaction ID), or use /support.")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    with closing(db()) as con:
        rows = con.execute("SELECT status, COUNT(*) c, COALESCE(SUM(amount),0) s FROM orders GROUP BY status").fetchall()
        today = con.execute("SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM orders WHERE status='delivered' AND delivered_at >= ?",
                            (now()[:10],)).fetchone()
        total = con.execute("SELECT COUNT(*) c, COALESCE(SUM(amount),0) s FROM orders WHERE status='delivered'").fetchone()
    lines = [f"{r['status']}: {r['c']}" for r in rows] or ["No orders yet."]
    await update.message.reply_text(
        "📊 <b>Orders by status</b>\n" + "\n".join(lines) +
        f"\n\n💰 <b>Today (UTC date)</b>: {today['c']} orders, ₹{today['s']}\n💰 <b>All time</b>: {total['c']} orders, ₹{total['s']}",
        parse_mode=ParseMode.HTML)


# ----------------------------------------------------------------- free edit
EPICK, EVALUE = 4, 5
FIELD_LABELS = {"name": "Name", "title": "Job title", "phone": "Phone", "email": "Email", "city": "City", "summary": "Summary",
                "edu": "Education", "exp": "Experience", "projects": "Projects", "skills": "Skills", "langs": "Languages",
                "achievements": "Achievements", "hobbies": "Hobbies", "father": "Father's name", "dob": "Date of birth",
                "gender": "Gender", "marital": "Marital status", "nationality": "Nationality", "address": "Address"}


def edit_keyboard(doc_type, changed):
    btns = [InlineKeyboardButton(("✔ " if st[0] in changed else "") + FIELD_LABELS.get(st[0], st[0]), callback_data=f"ef:{st[0]}")
            for st in steps_for(doc_type)]
    rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
    rows.append([InlineKeyboardButton("✅ Done - send updated PDF", callback_data="efdone"),
                 InlineKeyboardButton("✖ Cancel", callback_data="efcancel")])
    return InlineKeyboardMarkup(rows)


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    o = latest_delivered(update.effective_user.id)
    if not o:
        await update.message.reply_text("You have no delivered document to edit yet. Send /resume or /cv to create one.")
        return ConversationHandler.END
    data = json.loads(o["data"] or "{}")
    if not data:
        await update.message.reply_text("Your saved details were deleted, so I cannot edit this order. Please create a new one with /resume or /cv.")
        return ConversationHandler.END
    if (o["edits_used"] or 0) >= FREE_EDITS:
        await update.message.reply_text("Your free edit for this order is already used. For more changes, create a new order or contact /support.")
        return ConversationHandler.END
    t0 = datetime.fromisoformat(o["delivered_at"] or o["updated_at"])
    if datetime.now(timezone.utc).replace(tzinfo=None) - t0 > timedelta(hours=EDIT_HOURS):
        await update.message.reply_text(f"The free edit window ({EDIT_HOURS} hours after delivery) is over. Please create a new order or contact /support.")
        return ConversationHandler.END
    context.user_data.clear()
    context.user_data.update(edit_order=o["id"], edit_data=data, edit_changed=[], doc_type=o["doc_type"])
    await update.message.reply_text(
        f"✏️ <b>Free edit</b> for order #{o['id']}\n\nTap what you want to change. You can change several things, then tap <b>Done</b> "
        "to receive the updated PDF. (You get one free edit session.)",
        parse_mode=ParseMode.HTML, reply_markup=edit_keyboard(o["doc_type"], []))
    return EPICK


async def cb_edit_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q, ud = update.callback_query, context.user_data
    if "edit_order" not in ud:
        await q.answer("Session expired. Send /edit again.", show_alert=True)
        return ConversationHandler.END
    key = q.data.split(":", 1)[1]
    step = {s[0]: s for s in steps_for(ud["doc_type"])}.get(key)
    if not step:
        await q.answer()
        return EPICK
    await q.answer()
    ud["edit_key"] = key
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(o, callback_data=f"eopt:{o}") for o in step[3]]]) if step[3] else None
    await context.bot.send_message(q.message.chat_id, f"✏️ <b>{FIELD_LABELS.get(key, key)}</b>\n\n{step[1]}",
                                   parse_mode=ParseMode.HTML, reply_markup=kb)
    return EVALUE


async def apply_edit(context, chat_id, text):
    ud = context.user_data
    if "edit_order" not in ud or "edit_key" not in ud:
        await context.bot.send_message(chat_id, "Session expired. Send /edit again.")
        return ConversationHandler.END
    key = ud["edit_key"]
    parser = {s[0]: s[2] for s in steps_for(ud["doc_type"])}[key]
    ok, val = parser(text, ud)
    if not ok:
        await context.bot.send_message(chat_id, val, parse_mode=ParseMode.HTML)
        return EVALUE
    ud["edit_data"][key] = val
    if key not in ud["edit_changed"]:
        ud["edit_changed"].append(key)
    await context.bot.send_message(chat_id, "✔ Updated. Change something else, or tap <b>Done</b> to get your PDF.",
                                   parse_mode=ParseMode.HTML, reply_markup=edit_keyboard(ud["doc_type"], ud["edit_changed"]))
    return EPICK


async def edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    return await apply_edit(context, update.effective_chat.id, (update.message.text or "").strip()[:2000])


async def cb_edit_option(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    val = q.data.split(":", 1)[1]
    return await apply_edit(context, q.message.chat_id, "skip" if val == "Skip" else val)


async def cb_edit_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q, ud = update.callback_query, context.user_data
    await q.answer()
    chat_id = q.message.chat_id
    if "edit_order" not in ud:
        await context.bot.send_message(chat_id, "Session expired. Send /edit again.")
        return ConversationHandler.END
    if not ud.get("edit_changed"):
        ud.clear()
        await context.bot.send_message(chat_id, "Nothing was changed, so no edit was used.")
        return ConversationHandler.END
    oid = ud["edit_order"]
    o = get_order(oid)
    if (o["edits_used"] or 0) >= FREE_EDITS:
        ud.clear()
        await context.bot.send_message(chat_id, "Your free edit for this order is already used.")
        return ConversationHandler.END
    await q.edit_message_reply_markup(None)
    await context.bot.send_message(chat_id, "⏳ Creating your updated PDF...")
    new_order = dict(o)
    new_order["data"] = json.dumps(ud["edit_data"])
    try:
        await deliver(context, new_order, caption=f"✏️ <b>Your updated {doc_label(o['doc_type'])} is ready!</b>", edited=True)
        update_order_data(oid, ud["edit_data"], used_edit=True)      # only count the edit after it was delivered
    except Exception:
        log.exception("edit delivery failed")
        await context.bot.send_message(chat_id, "Sorry, something went wrong. Your free edit was not used, please try /edit again or use /support.")
    ud.clear()
    return ConversationHandler.END


async def cb_edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.edit_message_reply_markup(None)
    context.user_data.clear()
    await context.bot.send_message(q.message.chat_id, "Edit cancelled. Nothing was changed.")
    return ConversationHandler.END


# ----------------------------------------------------------------- setup
async def cleanup_loop():
    while True:
        try:
            purge_old()
        except Exception:
            log.exception("cleanup failed")
        await asyncio.sleep(24 * 3600)


async def post_init(app: Application):
    await app.bot.set_my_commands([
        BotCommand("start", "Start the bot"), BotCommand("resume", f"Create your Resume (from Rs. {PRICE_SINGLE})"),
        BotCommand("cv", f"Create your CV (from Rs. {PRICE_SINGLE})"), BotCommand("price", "Check plans and templates"),
        BotCommand("status", "Check your order status"), BotCommand("edit", "Edit your last document (1 free edit)"), BotCommand("support", "Contact support for help"),
        BotCommand("privacy", "Read our Privacy Policy"), BotCommand("deletedata", "Delete your saved data"),
        BotCommand("cancel", "Cancel the current process"), BotCommand("help", "How to use this bot")])
    await app.bot.set_my_short_description(f"Professional Resume & CV in minutes 📄 From ₹{PRICE_SINGLE}. All 4 designs just ₹{PRICE_PACK}!")
    await app.bot.set_my_description(
        "Welcome! 👋 I'm the Resume & CV Maker Bot.\n\n"
        "Share your basic details (name, education, skills, experience) and get a professional, ATS-friendly Resume or CV "
        "in PDF within minutes. 📄✨\n\n✅ 4 clean, modern templates\n✅ Perfect for freshers and experienced\n"
        f"✅ Fast delivery\n💰 ₹{PRICE_SINGLE} for 1 document\n⭐ ₹{PRICE_PACK} for all 4 designs\n\nTap \"Start\" to build yours now!")
    app.bot_data["cleanup_task"] = asyncio.create_task(cleanup_loop())
    log.info("Bot ready. TEST_MODE=%s | single=Rs.%s pack=Rs.%s", TEST_MODE, PRICE_SINGLE, PRICE_PACK)


async def on_error(update, context: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(update.effective_chat.id, "Something went wrong. Please try again or use /support.")
        except Exception:
            pass


def build_app() -> Application:
    app = ApplicationBuilder().token(TOKEN).post_init(post_init).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler(["resume", "cv"], begin), CallbackQueryHandler(begin, pattern=r"^new:(resume|cv)$")],
        states={
            PLAN: [CallbackQueryHandler(cb_plan, pattern=r"^plan:(single|pack)$"),
                   CallbackQueryHandler(cb_viewtemplates, pattern=r"^tplview$")],
            CHOOSE: [CallbackQueryHandler(cb_template, pattern=r"^tpl:[1-4]$"),
                     CallbackQueryHandler(cb_viewtemplates, pattern=r"^tplview$")],
            ASK: [CallbackQueryHandler(cb_option, pattern=r"^opt:"),
                  MessageHandler(filters.TEXT & ~filters.COMMAND, got_answer),
                  MessageHandler(~filters.TEXT & ~filters.COMMAND, not_text)],
            CONFIRM: [CallbackQueryHandler(cb_confirm, pattern=r"^confirm$"),
                      CallbackQueryHandler(cb_restart, pattern=r"^restart$"),
                      CallbackQueryHandler(cb_cancel, pattern=r"^cancelc$")],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        allow_reentry=True, name="resume_flow")
    app.add_handler(conv)
    edit_conv = ConversationHandler(
        entry_points=[CommandHandler("edit", cmd_edit)],
        states={
            EPICK: [CallbackQueryHandler(cb_edit_pick, pattern=r"^ef:"),
                    CallbackQueryHandler(cb_edit_done, pattern=r"^efdone$"),
                    CallbackQueryHandler(cb_edit_cancel, pattern=r"^efcancel$")],
            EVALUE: [CallbackQueryHandler(cb_edit_option, pattern=r"^eopt:"),
                     CallbackQueryHandler(cb_edit_pick, pattern=r"^ef:"),
                     CallbackQueryHandler(cb_edit_done, pattern=r"^efdone$"),
                     CallbackQueryHandler(cb_edit_cancel, pattern=r"^efcancel$"),
                     MessageHandler(filters.TEXT & ~filters.COMMAND, edit_text)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)], allow_reentry=True, name="edit_flow")
    app.add_handler(edit_conv)
    for name, fn in (("start", cmd_start), ("help", cmd_help), ("price", cmd_price), ("support", cmd_support),
                     ("privacy", cmd_privacy), ("status", cmd_status), ("deletedata", cmd_deletedata),
                     ("cancel", cmd_cancel_idle), ("stats", cmd_stats), ("pending", cmd_stats)):
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(cb_viewtemplates, pattern=r"^tplview$"))
    app.add_handler(CallbackQueryHandler(cb_delete, pattern=r"^del:(yes|no)$"))
    app.add_handler(CallbackQueryHandler(cb_admin, pattern=r"^(ap|rj):\d+$"))
    app.add_handler(CallbackQueryHandler(stale_callback, pattern=r"^(tpl:|plan:|opt:|confirm|restart|cancelc|ef:|eopt:|efdone|efcancel)"))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, got_screenshot))
    app.add_error_handler(on_error)
    return app


def main():
    problems = []
    if not TOKEN:
        problems.append("BOT_TOKEN is missing")
    if not TEST_MODE and not (ADMIN_ID and UPI_ID):
        problems.append("ADMIN_ID and UPI_ID are required (or set TEST_MODE=1 to try the bot without payment)")
    if problems:
        raise SystemExit("Setup error: " + "; ".join(problems) + "\nCopy .env.example to .env and fill it in.")
    init_db()
    build_app().run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
