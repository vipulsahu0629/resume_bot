# Resume & CV Maker Bot

Telegram bot: customer picks a plan -> template -> answers questions -> pays (UPI QR + screenshot) -> you approve -> PDF is delivered.

**Plans:** Rs. 48 = 1 document in the chosen template | Rs. 88 = the same details in all 4 templates (4 PDFs).

**Extras**
- **Watermarked preview before payment:** the customer sees their own document (page 1) as a low-resolution picture with a PREVIEW
  watermark, then confirms and pays. For the Rs. 88 plan the preview shows all 4 designs side by side.
  (Needs pypdfium2, which is in requirements.txt. Without it the bot still works and shows a text summary instead.)
- **One free edit:** `/edit` within 24 hours of delivery lets the customer change any field and get the updated PDF(s). Used once per order.
- **Admin only:** `/stats` shows orders by status, today's earnings and the all-time total.

**Resume vs CV** (they are really different now):
- Resume: short, career-focused (Profile, Skills, Experience, Projects, Education).
- CV: academic-first (Career Objective, Academic Qualification, Work Experience, Projects, Skills, Achievements, Hobbies),
  plus Personal Details (father's name, DOB, gender, marital status, nationality, languages, address) and a Declaration
  with Place / Date / Signature line.

## 1. Setup (5 minutes)

1. Install Python 3.10+ and open a terminal in this folder.
2. `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill it:
   - `BOT_TOKEN` : from @BotFather (`/mybots` -> your bot -> API Token)
   - `ADMIN_ID`  : message @userinfobot on Telegram, it shows your numeric ID
   - `UPI_ID`, `UPI_NAME`, `SUPPORT_USERNAME`, `PRIVACY_URL`
4. Keep `TEST_MODE=1` for now, then run: `python bot.py`

## 2. Test it (free)

Open your bot in Telegram and send `/start` -> `/resume`. Pick a template, answer the questions,
and the PDF arrives instantly. Try `/cv` too. When everything looks good, set `TEST_MODE=0` and restart.

## 3. What the code sets up automatically

On every start the bot sets its own **command menu**, **About text** and **Description**.
You do not need to type /setcommands, /setdescription or /setabouttext in BotFather any more.

## 4. Still done by hand in @BotFather (Telegram does not allow bots to do these)

The images are in `botfather_images/`:
- `/setuserpic`          -> `resume_bot_profile.png` (send as Photo, not as file)
- `/setdescriptionpic`   -> `resume_bot_banner.png`  (640x360, shows both prices)

## 5. Going live: how payments work

1. Customer pays by UPI QR and sends a screenshot.
2. The screenshot comes to YOU with two buttons: Approve / Reject.
3. **Always check the money in your own UPI app first** (amount + transaction ID). Screenshots can be fake.
4. Tap Approve and the PDF is sent to the customer. Reject asks them to send a clear screenshot again.

`/stats` (admin only) shows orders by status and earnings.

## 6. Keeping it online 24/7

The bot only replies while `python bot.py` is running. Options:
- Your laptop/PC (only while it is on), or a phone with Termux (good for testing)
- A small VPS, or a host such as Railway / Render (a `Procfile` is included). Plans and prices change, so check current terms.
- Important: orders live in the `bot.db` file. On hosts where the disk is wiped on every redeploy, attach a persistent disk/volume
  and point `DB_PATH` to it, or orders will be lost.

## 7. Customer data and privacy

- Resume details are deleted automatically after `RETENTION_DAYS` days (default 30), matching the Privacy Policy draft.
- Customers can delete their data any time with `/deletedata`.
- Never share `.env` or your token. If it leaks: @BotFather -> `/revoke`.

## 8. Customizing

- Prices: `PRICE_SINGLE` and `PRICE_PACK` in `.env`.
- Colors / layout: edit the 4 template functions in `resume_pdf.py`.
- After changing a template, run `python make_previews.py` (needs `pip install pypdfium2 pillow numpy`) to rebuild the images in `assets/`.
- Input must be English (the bundled font does not cover Hindi/Devanagari script).

## Files

- `bot.py` - bot logic, commands, payment flow
- `resume_pdf.py` - the 4 PDF templates
- `assets/` - template preview images shown to customers
- `fonts/` - fonts used inside PDFs
- `botfather_images/` - profile photo, banner and logo

## Upgrading from an older version

Replace the files in your folder with the new ones, then run `pip install -r requirements.txt` again (a new library, pypdfium2, was added). Keep your own `.env` and `bot.db`: the database is upgraded automatically.
