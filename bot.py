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
                      InputMediaPhoto, Update)
from telegram.constants import ParseMode
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler,
                          CommandHandler, ContextTypes, ConversationHandler,
                          MessageHandler, filters)

from resume_pdf import TEMPLATE_NAMES, build_pdf

load_dotenv()
logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("resume-bot")

# ----------------------------------------------------------------- config
TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
UPI_ID = os.getenv("UPI_ID", "").strip()
UPI_NAME = os.getenv("UPI_NAME", "Resume Maker").strip()
PRICE = int(os.getenv("PRICE", "48"))
SUPPORT = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
PRIVACY_URL = os.getenv("PRIVACY_URL", "").strip()
TEST_MODE = os.getenv("TEST_MODE", "0").strip() == "1"
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS", "30"))
DB_PATH = os.getenv("DB_PATH", "bot.db")
ASSETS = Path(__file__).parent / "assets"
TPL_FILES = {1: "template_1_classic.png", 2: "template_2_modern.png",
             3: "template_3_creative.png", 4: "template_4_minimal.png"}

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
            created_at TEXT, updated_at TEXT)""")
        con.commit()


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def create_order(user, doc_type, template, data, status):
    with closing(db()) as con:
        cur = con.execute(
            "INSERT INTO orders(user_id,username,doc_type,template,data,status,amount,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (user.id, user.username or "", doc_type, template, json.dumps(data), status, PRICE, now(), now()))
        con.commit()
        return cur.lastrowid


def get_order(oid):
    with closing(db()) as con:
        return con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()


def set_status(oid, status):
    with closing(db()) as con:
        con.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?", (status, now(), oid))
        con.commit()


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
    if not re.fullmatch(r"\d{1,2}[/-]\d{1,2}[/-]\d{4}", t):
        return False, "Please use this format: DD/MM/YYYY"
    return True, t.replace("-", "/")


STEPS = [
    ("name", "👤 <b>Full name?</b>\nExample: <i>Rahul Sharma</i>", p_text(50)),
    ("title", "💼 <b>Job title / role you are applying for?</b>\nExample: <i>Web Developer</i> or <i>Fresher - Data Entry</i>", p_text(60)),
    ("phone", "📞 <b>Phone number?</b>\nExample: <i>9876543210</i>", p_phone),
    ("email", "📧 <b>Email address?</b>", p_email),
    ("city", "📍 <b>City, State?</b>\nExample: <i>Prayagraj, Uttar Pradesh</i>", p_text(60)),
    ("summary", "📝 <b>Short profile / career objective</b> (2-3 lines).\nOr type <b>skip</b> and I will write a professional one for you.", p_summary),
    ("edu", "🎓 <b>Education</b> - one per line, in this format:\n<code>Degree | College | Years | Score</code>\n\nExample:\n<code>B.A | Allahabad University | 2020-2023 | 72%\nClass XII | City Public School | 2020 | 85%</code>", p_edu),
    ("exp", "🏢 <b>Work experience</b> - one per line:\n<code>Role | Company | Years | point 1; point 2</code>\n\nExample:\n<code>Sales Executive | ABC Pvt Ltd | 2022-2024 | Handled 50+ clients; Increased sales by 20%</code>\n\nNo experience? Type <b>fresher</b>.", p_exp),
    ("projects", "🛠 <b>Projects / achievements</b> - one per line:\n<code>Name | short description</code>\n\nOr type <b>skip</b>.", p_projects),
    ("skills", "⚡ <b>Your skills</b>, separated by commas.\nExample: <i>MS Excel, Communication, Typing, Python</i>", p_list(14)),
    ("langs", "🗣 <b>Languages you know</b>, separated by commas.\nExample: <i>Hindi, English</i>  (or type <b>skip</b>)", p_list(5, required=False)),
]
CV_STEPS = [
    ("dob", "🎂 <b>Date of birth?</b>\nFormat: <i>DD/MM/YYYY</i>", p_dob),
    ("hobbies", "🎯 <b>Hobbies</b>, separated by commas (or type <b>skip</b>).", p_list(6, required=False)),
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
CHOOSE, ASK, CONFIRM = range(3)


def tpl_keyboard():
    b = lambda n: InlineKeyboardButton(f"{n}️⃣ {TEMPLATE_NAMES[n]}", callback_data=f"tpl:{n}")
    return InlineKeyboardMarkup([[b(1), b(2)], [b(3), b(4)],
                                 [InlineKeyboardButton("🔍 See each template in detail", callback_data="tplview")]])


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


async def send_template_album(context, chat_id):
    media = []
    for n, fn in TPL_FILES.items():
        fid = context.bot_data.get("file_ids", {}).get(fn)
        media.append(InputMediaPhoto(fid or open(ASSETS / fn, "rb"), caption=f"{n}. {TEMPLATE_NAMES[n]}"))
    msgs = await context.bot.send_media_group(chat_id, media)
    for (n, fn), m in zip(TPL_FILES.items(), msgs):
        context.bot_data.setdefault("file_ids", {})[fn] = m.photo[-1].file_id


# ----------------------------------------------------------------- simple commands
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = E(update.effective_user.first_name or "there")
    await update.message.reply_text(
        f"Welcome {name}! 👋\n\nI make a professional <b>Resume or CV (PDF)</b> in minutes.\n"
        f"💰 Only <b>₹{PRICE}</b> per document.\n\n"
        "1️⃣ Choose a template\n2️⃣ Answer a few quick questions\n3️⃣ Pay and get your PDF\n\nTap below to begin:",
        parse_mode=ParseMode.HTML, reply_markup=start_keyboard())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>How to use this bot</b>\n\n/resume - create a Resume\n/cv - create a CV\n/price - see price & templates\n"
        "/status - check your orders\n/support - contact support\n/privacy - privacy policy\n"
        "/deletedata - delete your saved resume data\n/cancel - stop the current process",
        parse_mode=ParseMode.HTML)


async def cmd_price(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"💰 <b>Price: ₹{PRICE}</b> per Resume or CV (PDF).\n\nAll 4 templates are included:\n"
        + "\n".join(f"• {n}. {TEMPLATE_NAMES[n]}" for n in TEMPLATE_NAMES) + "\n\nSend /resume or /cv to start.",
        parse_mode=ParseMode.HTML)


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
        await update.message.reply_text("You have no orders yet. Send /resume to create one.")
        return
    lines = [f"#{r['id']}  {r['doc_type'].title()} - {TEMPLATE_NAMES.get(r['template'], '?')}\n    {STATUS_TEXT.get(r['status'], r['status'])}"
             for r in rows]
    await update.message.reply_text("<b>Your recent orders</b>\n\n" + "\n\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_deletedata(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🗑 Yes, delete", callback_data="del:yes"),
                                InlineKeyboardButton("Cancel", callback_data="del:no")]])
    await update.message.reply_text(
        "This will delete the resume details saved for your orders. Payment records may be kept as required by law.\n\nContinue?",
        reply_markup=kb)


async def cb_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if q.data == "del:yes":
        wipe_user_data(q.from_user.id)
        await q.edit_message_text("✅ Your saved resume data has been deleted.")
    else:
        await q.edit_message_text("Okay, nothing was deleted.")


async def cmd_cancel_idle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Nothing to cancel. Send /resume or /cv to start.")


async def cb_viewtemplates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await send_template_album(context, q.message.chat_id)
    if context.user_data.get("doc_type") and "template" not in context.user_data:
        await context.bot.send_message(q.message.chat_id, "Now choose your template 👇", reply_markup=tpl_keyboard())
        return CHOOSE
    await context.bot.send_message(q.message.chat_id, "Like one? Tap below to start 👇", reply_markup=start_keyboard())


# ----------------------------------------------------------------- conversation
async def begin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q:
        await q.answer()
        doc_type = "CV" if q.data == "new:cv" else "RESUME"
    else:
        doc_type = "CV" if update.message.text.startswith("/cv") else "RESUME"
    context.user_data.clear()
    context.user_data.update(doc_type=doc_type, form={}, step=0)
    chat_id = update.effective_chat.id
    await send_photo_file(context, chat_id, "templates_overview.png",
                          caption=f"🎨 <b>Choose your {doc_type.title()} template</b>\nTap a button below. (Tap 🔍 to see each one in full.)",
                          parse_mode=ParseMode.HTML, reply_markup=tpl_keyboard())
    return CHOOSE


async def cb_template(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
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
    await context.bot.send_message(chat_id, f"<b>Question {i + 1}/{len(steps)}</b>\n\n{steps[i][1]}", parse_mode=ParseMode.HTML)


async def got_answer(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud = context.user_data
    if "form" not in ud:
        await update.message.reply_text("Session expired. Send /resume to start again.")
        return ConversationHandler.END
    steps = steps_for(ud["doc_type"])
    key, _, parser = steps[ud["step"]]
    text = (update.message.text or "").strip()[:2000]
    ok, val = parser(text, ud)
    if not ok:
        await update.message.reply_text(val, parse_mode=ParseMode.HTML)
        return ASK
    ud["form"][key] = val
    ud["step"] += 1
    if ud["step"] >= len(steps):
        return await show_confirm(update, context)
    await ask_next(context, update.effective_chat.id)
    return ASK


async def not_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Please send your answer as a text message.")
    return ASK


async def show_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ud, f = context.user_data, context.user_data["form"]
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Confirm & Pay ₹{PRICE}" if not TEST_MODE else "✅ Confirm (test mode: free)", callback_data="confirm")],
        [InlineKeyboardButton("🔄 Start over", callback_data="restart"), InlineKeyboardButton("❌ Cancel", callback_data="cancelc")]])
    await update.message.reply_text(
        "📋 <b>Please check your details</b>\n\n"
        f"Type: <b>{ud['doc_type'].title()}</b>  |  Template: <b>{TEMPLATE_NAMES[ud['template']]}</b>\n"
        f"Name: {E(f['name'])}\nRole: {E(f['title'])}\nPhone: {E(f['phone'])}\nEmail: {E(f['email'])}\nCity: {E(f['city'])}\n"
        f"Education entries: {len(f['edu'])}  |  Experience entries: {len(f['exp'])}\nSkills: {E(', '.join(f['skills']))}\n\n"
        f"💰 Amount: <b>₹{PRICE}</b>", parse_mode=ParseMode.HTML, reply_markup=kb)
    return CONFIRM


def make_qr(oid):
    uri = f"upi://pay?pa={UPI_ID}&pn={quote(UPI_NAME)}&am={PRICE}&cu=INR&tn={quote(f'Resume order {oid}')}"
    img = qrcode.make(uri)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


async def deliver(context, order, caption="🎉 <b>Your document is ready!</b>\nThank you for choosing us."):
    data = json.loads(order["data"] or "{}")
    if not data:
        raise ValueError("Order data is empty (deleted or expired).")
    pdf = await asyncio.to_thread(build_pdf, finalize(data), order["template"], order["doc_type"])
    safe = re.sub(r"[^A-Za-z0-9]+", "_", data.get("name", "document")).strip("_") or "document"
    await context.bot.send_document(order["user_id"], io.BytesIO(pdf), filename=f"{safe}_{order['doc_type'].title()}.pdf",
                                    caption=caption + "\n\nNeed a change? Use /support.", parse_mode=ParseMode.HTML)


async def cb_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    ud = context.user_data
    if "form" not in ud or "template" not in ud:
        await q.edit_message_text("Session expired. Send /resume to start again.")
        return ConversationHandler.END
    await q.edit_message_reply_markup(None)
    chat_id = q.message.chat_id
    if TEST_MODE:
        oid = create_order(q.from_user, ud["doc_type"], ud["template"], ud["form"], "test_delivered")
        await context.bot.send_message(chat_id, "🧪 Test mode: generating your PDF...")
        await deliver(context, get_order(oid))
        ud.clear()
        return ConversationHandler.END
    oid = create_order(q.from_user, ud["doc_type"], ud["template"], ud["form"], "awaiting_payment")
    await context.bot.send_photo(
        chat_id, make_qr(oid),
        caption=(f"💳 <b>Order #{oid}</b>\n\nPay <b>₹{PRICE}</b> using this QR code, or send to UPI ID:\n<code>{E(UPI_ID)}</code>\n\n"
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
    doc_type = context.user_data.get("doc_type", "RESUME")
    context.user_data.clear()
    context.user_data.update(doc_type=doc_type, form={}, step=0)
    await send_photo_file(context, q.message.chat_id, "templates_overview.png",
                          caption="🎨 <b>Choose your template</b>", parse_mode=ParseMode.HTML, reply_markup=tpl_keyboard())
    return CHOOSE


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
    await update.callback_query.answer("This session expired. Send /resume to start again.", show_alert=True)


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
           f"Type: {order['doc_type'].title()} | Template: {TEMPLATE_NAMES.get(order['template'], '?')}\n"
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
            set_status(order["id"], "delivered")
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


async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    with closing(db()) as con:
        rows = con.execute("SELECT status, COUNT(*) c FROM orders GROUP BY status").fetchall()
    await update.message.reply_text("📊 Orders by status:\n" + ("\n".join(f"{r['status']}: {r['c']}" for r in rows) or "No orders yet."))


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
        BotCommand("start", "Start the bot"), BotCommand("resume", f"Create your Resume (Rs. {PRICE})"),
        BotCommand("cv", f"Create your CV (Rs. {PRICE})"), BotCommand("price", "Check pricing and templates"),
        BotCommand("status", "Check your order status"), BotCommand("support", "Contact support for help"),
        BotCommand("privacy", "Read our Privacy Policy"), BotCommand("deletedata", "Delete your saved data"),
        BotCommand("cancel", "Cancel the current process"), BotCommand("help", "How to use this bot")])
    await app.bot.set_my_short_description(f"Get your professional Resume & CV in minutes 📄 Just ₹{PRICE}, fast and easy!")
    await app.bot.set_my_description(
        "Welcome! 👋 I'm the Resume & CV Maker Bot.\n\n"
        "Share your basic details (name, education, skills, experience) and get a professional, ATS-friendly Resume or CV "
        "in PDF within minutes. 📄✨\n\n✅ 4 clean, modern templates\n✅ Perfect for freshers and experienced\n"
        f"✅ Fast delivery\n💰 Only ₹{PRICE} per resume\n\nTap \"Start\" to build yours now!")
    app.bot_data["cleanup_task"] = asyncio.create_task(cleanup_loop())
    log.info("Bot ready. TEST_MODE=%s", TEST_MODE)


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
            CHOOSE: [CallbackQueryHandler(cb_template, pattern=r"^tpl:[1-4]$"),
                     CallbackQueryHandler(cb_viewtemplates, pattern=r"^tplview$")],
            ASK: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_answer),
                  MessageHandler(~filters.TEXT & ~filters.COMMAND, not_text)],
            CONFIRM: [CallbackQueryHandler(cb_confirm, pattern=r"^confirm$"),
                      CallbackQueryHandler(cb_restart, pattern=r"^restart$"),
                      CallbackQueryHandler(cb_cancel, pattern=r"^cancelc$")],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        allow_reentry=True, name="resume_flow")
    app.add_handler(conv)
    for name, fn in (("start", cmd_start), ("help", cmd_help), ("price", cmd_price), ("support", cmd_support),
                     ("privacy", cmd_privacy), ("status", cmd_status), ("deletedata", cmd_deletedata),
                     ("cancel", cmd_cancel_idle), ("pending", cmd_pending)):
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(cb_viewtemplates, pattern=r"^tplview$"))
    app.add_handler(CallbackQueryHandler(cb_delete, pattern=r"^del:(yes|no)$"))
    app.add_handler(CallbackQueryHandler(cb_admin, pattern=r"^(ap|rj):\d+$"))
    app.add_handler(CallbackQueryHandler(stale_callback, pattern=r"^(tpl:|confirm|restart|cancelc)"))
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
