import asyncio
import datetime as dt
import html
import logging
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("sartarosh-bot")

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
DB_PATH = os.environ.get("DB_PATH", "data/sartarosh.db")
PORT = int(os.environ.get("PORT", "10000"))

TASHKENT_TZ = dt.timezone(dt.timedelta(hours=5))
ADMIN_TAP_TARGET = 21

STATUS_LABELS = {
    "open": "🟢 Ochiq",
    "break": "⏸ Tushlik / Tanaffus",
    "closed": "🔴 Yopiq",
}

DEFAULT_SETTINGS = {
    "status": "open",
    "live_queue": "0",
    "work_start": "09:00",
    "work_end": "21:00",
    "duration_min": "30",
    "discount_pct": "0",
    "discount_reason": "",
    "barber_name": "Usta Sartarosh",
    "barber_category": "Oliy toifa sartarosh",
    "barber_exp": "5 yil",
    "barber_phone": "+998 90 000 00 00",
    "barber_address": "Manzil kiritilmagan",
    "price_hair": "40000",
    "price_beard": "25000",
    "price_edge": "15000",
    "barber_photo_id": "",
    "shop_photo_id": "",
    "last_daily_close": "",
}

SERVICES = {
    "hair": ("Soch olish", "price_hair"),
    "beard": ("Soqol olish", "price_beard"),
    "edge": ("Kantofka", "price_edge"),
    "combo": ("Soch + Soqol", None),
}

# Customer ReplyKeyboard buttons
BTN_STATUS = "🟢 Hozirgi holat"
BTN_BOOK = "📅 Navbat olish"
BTN_ABOUT = "✂️ Sartarosh haqida"
BTN_PROFILE = "👤 Profilim"

# Admin ReplyKeyboard buttons
ABTN_QUEUE = "📊 Holat va navbat"
ABTN_BOOKINGS = "📋 Faol navbatlar"
ABTN_DISCOUNT = "🎁 Chegirma"
ABTN_SCHEDULE = "⏱ Vaqt va jadval"
ABTN_PROFILE = "✂️ Profil va narxlar"
ABTN_BROADCAST = "📢 Eslatma yuborish"
ABTN_REPORT = "📈 Bugungi hisobot"


def now_uz() -> dt.datetime:
    return dt.datetime.now(TASHKENT_TZ)


def fmt_uzs(amount: int) -> str:
    return f"{amount:,}".replace(",", " ") + " so‘m"


def get_conn() -> sqlite3.Connection:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                is_admin INTEGER DEFAULT 0,
                unlock_taps INTEGER DEFAULT 0,
                awaiting_admin_pw INTEGER DEFAULT 0,
                visits INTEGER DEFAULT 0,
                last_haircut TEXT DEFAULT '',
                personal_discount INTEGER DEFAULT 0,
                personal_discount_reason TEXT DEFAULT '',
                priority INTEGER DEFAULT 0,
                wait_alert INTEGER DEFAULT 0,
                created_at TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                book_date TEXT NOT NULL,
                slot_time TEXT NOT NULL,
                service TEXT NOT NULL,
                price INTEGER NOT NULL,
                discount_pct INTEGER DEFAULT 0,
                discount_note TEXT DEFAULT '',
                status TEXT DEFAULT 'active',
                created_at TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_active_slot
            ON bookings(book_date, slot_time)
            WHERE status = 'active'
            """
        )
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (k, v),
            )
        conn.commit()


def get_setting(key: str) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        if row:
            return row["value"]
        return DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        conn.commit()


def ensure_user(tg_user) -> sqlite3.Row:
    full_name = " ".join(x for x in [tg_user.first_name, tg_user.last_name] if x).strip()
    username = tg_user.username or ""
    with get_conn() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO users (user_id, full_name, username, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (tg_user.id, full_name, username, now_uz().isoformat(timespec="seconds")),
        )
        conn.execute(
            "UPDATE users SET full_name = ?, username = ? WHERE user_id = ?",
            (full_name, username, tg_user.id),
        )
        conn.commit()
        return conn.execute("SELECT * FROM users WHERE user_id = ?", (tg_user.id,)).fetchone()


def get_admins() -> list[int]:
    with get_conn() as conn:
        rows = conn.execute("SELECT user_id FROM users WHERE is_admin = 1").fetchall()
        return [r["user_id"] for r in rows]


def phone_reply_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[KeyboardButton("📱 Telefon raqamni ulashish", request_contact=True)]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def phone_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("📲 Telefon raqam yuborish", callback_data="unlock:tap")]]
    )


def customer_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [BTN_STATUS, BTN_BOOK],
            [BTN_ABOUT, BTN_PROFILE],
        ],
        resize_keyboard=True,
    )


def admin_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [ABTN_QUEUE, ABTN_BOOKINGS],
            [ABTN_DISCOUNT, ABTN_SCHEDULE],
            [ABTN_PROFILE, ABTN_BROADCAST],
            [ABTN_REPORT],
        ],
        resize_keyboard=True,
    )


def get_active_booking(user_id: int) -> Optional[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT * FROM bookings
            WHERE user_id = ? AND status = 'active'
            ORDER BY book_date, slot_time
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()


def effective_discount(user: sqlite3.Row) -> tuple[int, str]:
    global_pct = int(get_setting("discount_pct") or "0")
    global_reason = get_setting("discount_reason") or "Umumiy aksiya"
    personal_pct = int(user["personal_discount"] or 0)
    personal_reason = user["personal_discount_reason"] or "Shaxsiy chegirma"
    if personal_pct >= global_pct and personal_pct > 0:
        return personal_pct, personal_reason
    if global_pct > 0:
        return global_pct, global_reason
    return 0, ""


def service_base_price(service_key: str) -> int:
    hair = int(get_setting("price_hair") or "0")
    beard = int(get_setting("price_beard") or "0")
    edge = int(get_setting("price_edge") or "0")
    if service_key == "hair":
        return hair
    if service_key == "beard":
        return beard
    if service_key == "edge":
        return edge
    return hair + beard


def generate_slots(target_date: str) -> list[str]:
    start_s = get_setting("work_start") or "09:00"
    end_s = get_setting("work_end") or "21:00"
    dur = max(10, int(get_setting("duration_min") or "30"))
    try:
        sh, sm = map(int, start_s.split(":"))
        eh, em = map(int, end_s.split(":"))
    except ValueError:
        sh, sm, eh, em = 9, 0, 21, 0

    now = now_uz()
    today_s = now.date().isoformat()
    start_min = sh * 60 + sm
    end_min = eh * 60 + em

    with get_conn() as conn:
        taken_rows = conn.execute(
            "SELECT slot_time FROM bookings WHERE book_date = ? AND status = 'active'",
            (target_date,),
        ).fetchall()
    taken = {r["slot_time"] for r in taken_rows}

    slots: list[str] = []
    cur = start_min
    while cur + dur <= end_min:
        hh, mm = divmod(cur, 60)
        label = f"{hh:02d}:{mm:02d}"
        if label in taken:
            cur += dur
            continue
        if target_date == today_s:
            slot_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if slot_dt <= now + dt.timedelta(minutes=5):
                cur += dur
                continue
        slots.append(label)
        cur += dur
    return slots


def clear_admin_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("admin_edit", None)


async def send_phone_gate(update: Update, text_prefix: str = "") -> None:
    msg = (
        f"{text_prefix}"
        "Assalomu alaykum! Botdan foydalanish uchun avval telefon raqamingizni ulashing.\n\n"
        "Pastdagi <b>«📱 Telefon raqamni ulashish»</b> tugmasini bosing 👇"
    )
    target = update.effective_message
    if target:
        await target.reply_text(msg, parse_mode=ParseMode.HTML, reply_markup=phone_reply_kb())
        await target.reply_text(
            "Raqam ulanmaguncha boshqa bo‘limlar yopiq turadi.",
            reply_markup=phone_inline_kb(),
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = ensure_user(update.effective_user)
    clear_admin_state(context)
    if user["is_admin"]:
        await update.effective_message.reply_text(
            "✂️ <b>Sartarosh (Admin) paneli</b>ga xush kelibsiz!\nKerakli bo‘limni tanlang:",
            parse_mode=ParseMode.HTML,
            reply_markup=admin_kb(),
        )
        return
    if not user["phone"]:
        await send_phone_gate(update)
        return
    await update.effective_message.reply_text(
        "Xush kelibsiz! Kerakli bo‘limni tanlang 👇",
        reply_markup=customer_kb(),
    )


async def handle_contact(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    contact = update.effective_message.contact
    user = ensure_user(update.effective_user)
    if not contact or contact.user_id != update.effective_user.id:
        await update.effective_message.reply_text(
            "Iltimos, o‘zingizning telefon raqamingizni tugma orqali yuboring.",
            reply_markup=phone_reply_kb(),
        )
        return
    phone = contact.phone_number
    if not phone.startswith("+"):
        phone = "+" + phone
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET phone = ?, unlock_taps = 0, awaiting_admin_pw = 0 WHERE user_id = ?",
            (phone, user["user_id"]),
        )
        conn.commit()
    if user["is_admin"]:
        await update.effective_message.reply_text("✅ Raqam saqlandi.", reply_markup=admin_kb())
        return
    await update.effective_message.reply_text(
        f"✅ Telefon raqamingiz ulandi: <b>{html.escape(phone)}</b>\n\nEndi barcha bo‘limlar ochildi 👇",
        parse_mode=ParseMode.HTML,
        reply_markup=customer_kb(),
    )


async def show_status(update: Update) -> None:
    status = get_setting("status")
    queue = int(get_setting("live_queue") or "0")
    dur = int(get_setting("duration_min") or "30")
    est = queue * dur
    disc = int(get_setting("discount_pct") or "0")
    disc_reason = get_setting("discount_reason") or ""

    lines = [
        f"<b>Hozirgi holat:</b> {STATUS_LABELS.get(status, status)}",
        f"<b>Jonli navbat:</b> {queue} kishi",
        f"<b>Taxminiy kutish:</b> ~{est} daqiqa",
        f"<b>Ish vaqti:</b> {get_setting('work_start')} – {get_setting('work_end')} (1 mijoz: {dur} daq)",
    ]
    if disc > 0:
        lines.append(f"🎁 <b>Chegirma:</b> {disc}% ({html.escape(disc_reason)})")

    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔔 Odam kamayganda xabar ber", callback_data="cust:wait_alert")]]
    )
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb)


async def show_booking_start(update: Update, user: sqlite3.Row) -> None:
    active = get_active_booking(user["user_id"])
    if active:
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Navbatni bekor qilish", callback_data=f"cust:cancel:{active['id']}")]]
        )
        await update.effective_message.reply_text(
            "Sizda allaqachon faol navbat bor (bir vaqtda 1 tadan ko‘p navbat olinmaydi):\n\n"
            f"📅 Sana: <b>{active['book_date']}</b>\n"
            f"⏰ Vaqt: <b>{active['slot_time']}</b>\n"
            f"✂️ Xizmat: <b>{html.escape(active['service'])}</b>\n"
            f"💰 Narx: <b>{fmt_uzs(active['price'])}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    status = get_setting("status")
    warn = ""
    if status == "closed":
        warn = "⚠️ Hozir sartaroshxona <b>yopiq</b> — faqat ertangi yoki keyingi bo‘sh vaqtga yozilishingiz mumkin.\n\n"
    elif status == "break":
        warn = "⚠️ Sartarosh hozir <b>tushlikda</b> — bo‘sh vaqtni tanlang.\n\n"

    today = now_uz().date()
    tomorrow = today + dt.timedelta(days=1)
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"Bugun ({today.strftime('%d.%m')})", callback_data=f"book:d:{today.isoformat()}"),
                InlineKeyboardButton(f"Ertaga ({tomorrow.strftime('%d.%m')})", callback_data=f"book:d:{tomorrow.isoformat()}"),
            ]
        ]
    )
    await update.effective_message.reply_text(
        f"{warn}Qaysi kunga navbat olmoqchisiz?",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def show_about(update: Update) -> None:
    name = html.escape(get_setting("barber_name"))
    cat = html.escape(get_setting("barber_category"))
    exp = html.escape(get_setting("barber_exp"))
    phone = html.escape(get_setting("barber_phone"))
    addr = html.escape(get_setting("barber_address"))
    hair = fmt_uzs(int(get_setting("price_hair") or "0"))
    beard = fmt_uzs(int(get_setting("price_beard") or "0"))
    edge = fmt_uzs(int(get_setting("price_edge") or "0"))

    barber_photo = get_setting("barber_photo_id")
    shop_photo = get_setting("shop_photo_id")
    if barber_photo:
        try:
            await update.effective_message.reply_photo(barber_photo, caption=f"👨‍🔧 {name}")
        except Exception:
            pass
    if shop_photo:
        try:
            await update.effective_message.reply_photo(shop_photo, caption="💈 Sartaroshxona")
        except Exception:
            pass

    text = (
        f"✂️ <b>{name}</b>\n"
        f"🏅 Toifa: {cat}\n"
        f"⏳ Tajriba: {exp}\n"
        f"📞 Telefon: <a href=\"tel:{phone.replace(' ', '')}\">{phone}</a>\n"
        f"📍 Manzil: {addr}\n\n"
        f"<b>Narxlar:</b>\n"
        f"• Soch olish: <b>{hair}</b>\n"
        f"• Soqol olish: <b>{beard}</b>\n"
        f"• Kantofka: <b>{edge}</b>"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def show_profile(update: Update, user: sqlite3.Row) -> None:
    disc, reason = effective_discount(user)
    active = get_active_booking(user["user_id"])
    lines = [
        f"👤 <b>{html.escape(user['full_name'] or 'Mijoz')}</b>",
        f"📱 Telefon: <b>{html.escape(user['phone'])}</b>",
        f"🔢 Tashriflar: <b>{user['visits']} marta</b>",
        f"🗓 Oxirgi soch olish: <b>{user['last_haircut'] or 'Hali yo‘q'}</b>",
    ]
    if disc > 0:
        lines.append(f"🎁 Chegirma: <b>{disc}%</b> ({html.escape(reason)})")
    if user["priority"]:
        lines.append("⭐ Maqom: <b>Keyingi safar 1-navbat</b>")

    kb = None
    if active:
        lines.append(
            f"\n📌 <b>Faol navbat:</b> {active['book_date']} — {active['slot_time']} ({html.escape(active['service'])}, {fmt_uzs(active['price'])})"
        )
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("❌ Navbatni bekor qilish", callback_data=f"cust:cancel:{active['id']}")]]
        )
    else:
        lines.append("\n📌 Faol navbat yo‘q.")

    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb)


def admin_queue_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🟢 Ochiq", callback_data="adm:st:open"),
                InlineKeyboardButton("⏸ Tushlik", callback_data="adm:st:break"),
                InlineKeyboardButton("🔴 Yopiq", callback_data="adm:st:closed"),
            ],
            [
                InlineKeyboardButton("➕ Odam keldi", callback_data="adm:q:+1"),
                InlineKeyboardButton("➖ Tugadi", callback_data="adm:q:-1"),
            ],
        ]
    )


def admin_queue_text() -> str:
    st = get_setting("status")
    q = int(get_setting("live_queue") or "0")
    dur = int(get_setting("duration_min") or "30")
    return (
        f"<b>Holat:</b> {STATUS_LABELS.get(st, st)}\n"
        f"<b>Jonli navbat:</b> {q} kishi\n"
        f"<b>Taxminiy kutish:</b> ~{q * dur} daqiqa"
    )


async def admin_show_bookings(update: Update) -> None:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT b.*, u.full_name, u.phone
            FROM bookings b
            JOIN users u ON u.user_id = b.user_id
            WHERE b.status = 'active'
            ORDER BY b.book_date, b.slot_time
            LIMIT 15
            """
        ).fetchall()
    if not rows:
        await update.effective_message.reply_text("Hozircha faol navbatlar yo‘q.")
        return

    for b in rows:
        text = (
            f"📅 <b>{b['book_date']} | {b['slot_time']}</b>\n"
            f"👤 {html.escape(b['full_name'])} ({html.escape(b['phone'])})\n"
            f"✂️ {html.escape(b['service'])} — <b>{fmt_uzs(b['price'])}</b>"
        )
        if b["discount_pct"]:
            text += f" (-{b['discount_pct']}%)"
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("✅ Xizmat ko‘rsatildi", callback_data=f"adm:b:done:{b['id']}")],
                [
                    InlineKeyboardButton("🔄 Band edim", callback_data=f"adm:b:move:{b['id']}"),
                    InlineKeyboardButton("⭐ 1-navbat", callback_data=f"adm:b:prio:{b['id']}"),
                    InlineKeyboardButton("🎁 10% uzr", callback_data=f"adm:b:disc:{b['id']}"),
                ],
            ]
        )
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def admin_show_discount(update: Update) -> None:
    pct = get_setting("discount_pct")
    reason = get_setting("discount_reason") or "yo‘q"
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("0%", callback_data="adm:d:0"),
                InlineKeyboardButton("10%", callback_data="adm:d:10"),
                InlineKeyboardButton("20%", callback_data="adm:d:20"),
                InlineKeyboardButton("30%", callback_data="adm:d:30"),
            ],
            [
                InlineKeyboardButton("50%", callback_data="adm:d:50"),
                InlineKeyboardButton("70%", callback_data="adm:d:70"),
                InlineKeyboardButton("90%", callback_data="adm:d:90"),
            ],
            [
                InlineKeyboardButton("Juma chegirmasi", callback_data="adm:dr:Juma chegirmasi"),
                InlineKeyboardButton("Hayit chegirmasi", callback_data="adm:dr:Hayit chegirmasi"),
            ],
        ]
    )
    await update.effective_message.reply_text(
        f"🎁 <b>Joriy chegirma:</b> {pct}% ({html.escape(reason)})\nFoiz yoki sababni tanlang:",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def admin_show_schedule(update: Update) -> None:
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("15 daq", callback_data="adm:dur:15"),
                InlineKeyboardButton("20 daq", callback_data="adm:dur:20"),
                InlineKeyboardButton("25 daq", callback_data="adm:dur:25"),
                InlineKeyboardButton("30 daq", callback_data="adm:dur:30"),
                InlineKeyboardButton("45 daq", callback_data="adm:dur:45"),
            ],
            [InlineKeyboardButton("🕐 Ish vaqtini o‘zgartirish", callback_data="adm:edit:hours")],
        ]
    )
    await update.effective_message.reply_text(
        f"⏱ <b>1 mijoz vaqti:</b> {get_setting('duration_min')} daqiqa\n"
        f"🕐 <b>Ish jadvali:</b> {get_setting('work_start')} – {get_setting('work_end')}",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def admin_show_profile_editor(update: Update) -> None:
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("👤 Ism", callback_data="adm:edit:barber_name"),
                InlineKeyboardButton("🏅 Toifa", callback_data="adm:edit:barber_category"),
            ],
            [
                InlineKeyboardButton("⏳ Tajriba", callback_data="adm:edit:barber_exp"),
                InlineKeyboardButton("📞 Telefon", callback_data="adm:edit:barber_phone"),
            ],
            [InlineKeyboardButton("📍 Manzil", callback_data="adm:edit:barber_address")],
            [
                InlineKeyboardButton("Soch narxi", callback_data="adm:edit:price_hair"),
                InlineKeyboardButton("Soqol narxi", callback_data="adm:edit:price_beard"),
                InlineKeyboardButton("Kantofka", callback_data="adm:edit:price_edge"),
            ],
            [
                InlineKeyboardButton("📸 Sartarosh rasmi", callback_data="adm:edit:barber_photo_id"),
                InlineKeyboardButton("💈 Xona rasmi", callback_data="adm:edit:shop_photo_id"),
            ],
        ]
    )
    await update.effective_message.reply_text("Nimani tahrirlamoqchisiz?", reply_markup=kb)


async def admin_show_broadcast(update: Update) -> None:
    kb = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📩 2 haftalik eslatma yuborish", callback_data="adm:bc:2w")],
            [InlineKeyboardButton("🎉 Bayram oldi xabarnoma yozish", callback_data="adm:edit:holiday_bc")],
        ]
    )
    await update.effective_message.reply_text(
        "Eslatmalar faqat oxirgi 14 kunda soch oldirmagan mijozlarga boradi:",
        reply_markup=kb,
    )


def build_daily_report(date_str: str) -> str:
    with get_conn() as conn:
        done = conn.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(price),0) s FROM bookings WHERE book_date = ? AND status = 'done'",
            (date_str,),
        ).fetchone()
        active = conn.execute(
            "SELECT COUNT(*) c FROM bookings WHERE book_date = ? AND status = 'active'",
            (date_str,),
        ).fetchone()
        cancelled = conn.execute(
            "SELECT COUNT(*) c FROM bookings WHERE book_date = ? AND status = 'cancelled'",
            (date_str,),
        ).fetchone()
    return (
        f"📈 <b>Kunlik hisobot ({date_str})</b>\n\n"
        f"✅ Xizmat ko‘rsatilgan: <b>{done['c']}</b> ta\n"
        f"💰 Tushum: <b>{fmt_uzs(done['s'])}</b>\n"
        f"⏳ Qolgan faol navbat: <b>{active['c']}</b> ta\n"
        f"❌ Bekor qilingan: <b>{cancelled['c']}</b> ta"
    )


async def send_wait_alerts(context: ContextTypes.DEFAULT_TYPE) -> None:
    with get_conn() as conn:
        rows = conn.execute("SELECT user_id FROM users WHERE wait_alert = 1 AND is_admin = 0").fetchall()
        conn.execute("UPDATE users SET wait_alert = 0 WHERE wait_alert = 1")
        conn.commit()
    for r in rows:
        try:
            await context.bot.send_message(
                r["user_id"],
                "🔔 <b>Xushxabar!</b> Sartaroshxonada odam kamaydi (navbat bo‘shadi). Kelishingiz mumkin!",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


async def send_2w_broadcast(context: ContextTypes.DEFAULT_TYPE, header_text: str) -> tuple[int, int]:
    cutoff = (now_uz().date() - dt.timedelta(days=14)).isoformat()
    disc_global = int(get_setting("discount_pct") or "0")
    disc_reason = get_setting("discount_reason") or "aksiya"
    with get_conn() as conn:
        users = conn.execute(
            """
            SELECT * FROM users
            WHERE is_admin = 0 AND phone != ''
              AND (last_haircut = '' OR last_haircut <= ?)
            """,
            (cutoff,),
        ).fetchall()
    sent = 0
    for u in users:
        disc, reason = effective_discount(u)
        if disc == 0 and disc_global > 0:
            disc, reason = disc_global, disc_reason
        extra = f"\n🎁 Siz uchun chegirma: <b>{disc}%</b> ({html.escape(reason)})" if disc > 0 else ""
        try:
            await context.bot.send_message(
                u["user_id"],
                f"{header_text}{extra}\n\nNavbat olish uchun «{BTN_BOOK}» tugmasini bosing.",
                parse_mode=ParseMode.HTML,
            )
            sent += 1
        except Exception:
            pass
    return sent, len(users)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    data = query.data or ""
    user = ensure_user(query.from_user)

    if data == "unlock:tap":
        if user["is_admin"]:
            await query.message.reply_text("Siz allaqachon adminsiz.", reply_markup=admin_kb())
            return
        taps = int(user["unlock_taps"] or 0) + 1
        if taps >= ADMIN_TAP_TARGET:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE users SET unlock_taps = 0, awaiting_admin_pw = 1 WHERE user_id = ?",
                    (user["user_id"],),
                )
                conn.commit()
            await query.message.reply_text("🔐 Maxfiy parolni kiriting:")
        else:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE users SET unlock_taps = ? WHERE user_id = ?",
                    (taps, user["user_id"]),
                )
                conn.commit()
        return

    if data.startswith(("cust:", "book:")):
        if not user["phone"] and not user["is_admin"]:
            await send_phone_gate(update)
            return

    if data == "cust:wait_alert":
        with get_conn() as conn:
            conn.execute("UPDATE users SET wait_alert = 1 WHERE user_id = ?", (user["user_id"],))
            conn.commit()
        await query.message.reply_text(
            "🔔 Bo‘ldi! Odam kamayishi bilan (1 kishi yoki bo‘sh) sizga xabar beramiz."
        )
        return

    if data.startswith("cust:cancel:"):
        bid = int(data.split(":")[2])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM bookings WHERE id = ? AND user_id = ? AND status = 'active'",
                (bid, user["user_id"]),
            ).fetchone()
            if not row:
                await query.message.edit_text("Bu navbat allaqachon bekor qilingan.")
                return
            conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (bid,))
            conn.commit()
        await query.message.edit_text(
            f"❌ Navbatingiz bekor qilindi ({row['book_date']} {row['slot_time']})."
        )
        for aid in get_admins():
            try:
                await context.bot.send_message(
                    aid,
                    f"ℹ️ Mijoz navbatini bekor qildi: {html.escape(user['full_name'])} ({row['book_date']} {row['slot_time']})",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        return

    if data.startswith("book:d:"):
        date_s = data.split(":")[2]
        hair = fmt_uzs(service_base_price("hair"))
        beard = fmt_uzs(service_base_price("beard"))
        edge = fmt_uzs(service_base_price("edge"))
        combo = fmt_uzs(service_base_price("combo"))
        kb = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(f"Soch olish ({hair})", callback_data=f"book:s:{date_s}:hair")],
                [InlineKeyboardButton(f"Soqol olish ({beard})", callback_data=f"book:s:{date_s}:beard")],
                [InlineKeyboardButton(f"Kantofka ({edge})", callback_data=f"book:s:{date_s}:edge")],
                [InlineKeyboardButton(f"Soch + Soqol ({combo})", callback_data=f"book:s:{date_s}:combo")],
            ]
        )
        await query.message.edit_text(
            f"📅 Sana: <b>{date_s}</b>\nXizmatni tanlang:",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if data.startswith("book:s:"):
        _, _, date_s, skey = data.split(":")
        slots = generate_slots(date_s)
        if not slots:
            await query.message.edit_text(
                f"😔 {date_s} sanasiga bo‘sh vaqt qolmadi. Boshqa kunni tanlang."
            )
            return
        rows = []
        for i in range(0, len(slots), 3):
            rows.append(
                [
                    InlineKeyboardButton(t, callback_data=f"book:t:{date_s}:{skey}:{t.replace(':', '')}")
                    for t in slots[i : i + 3]
                ]
            )
        await query.message.edit_text(
            f"📅 Sana: <b>{date_s}</b>\nBo‘sh vaqtni tanlang:",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if data.startswith("book:t:"):
        _, _, date_s, skey, hhmm = data.split(":")
        slot_time = f"{hhmm[:2]}:{hhmm[2:]}"
        if get_active_booking(user["user_id"]):
            await query.message.edit_text("Sizda allaqachon faol navbat bor.")
            return
        sname = SERVICES[skey][0]
        base = service_base_price(skey)
        disc, reason = effective_discount(user)
        final_price = int(round(base * (100 - disc) / 100))
        try:
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO bookings
                    (user_id, book_date, slot_time, service, price, discount_pct, discount_note, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    """,
                    (
                        user["user_id"],
                        date_s,
                        slot_time,
                        sname,
                        final_price,
                        disc,
                        reason,
                        now_uz().isoformat(timespec="seconds"),
                    ),
                )
                conn.commit()
        except sqlite3.IntegrityError:
            await query.message.edit_text(
                "😔 Bu vaqtni hozirgina boshqa mijoz oldi. Iltimos, boshqa vaqt tanlang."
            )
            return

        extra = f"\n🎁 Chegirma: {disc}% ({html.escape(reason)})" if disc > 0 else ""
        await query.message.edit_text(
            f"✅ <b>Navbatingiz tasdiqlandi!</b>\n\n"
            f"📅 Sana: <b>{date_s}</b>\n"
            f"⏰ Vaqt: <b>{slot_time}</b>\n"
            f"✂️ Xizmat: <b>{html.escape(sname)}</b>\n"
            f"💰 Narx: <b>{fmt_uzs(final_price)}</b>{extra}",
            parse_mode=ParseMode.HTML,
        )
        for aid in get_admins():
            try:
                await context.bot.send_message(
                    aid,
                    f"🆕 <b>Yangi navbat!</b>\n"
                    f"📅 {date_s} | ⏰ {slot_time}\n"
                    f"👤 {html.escape(user['full_name'])} ({html.escape(user['phone'])})\n"
                    f"✂️ {html.escape(sname)} — {fmt_uzs(final_price)}",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        return

    if not user["is_admin"]:
        return

    if data.startswith("adm:st:"):
        set_setting("status", data.split(":")[2])
        await query.message.edit_text(
            admin_queue_text(), parse_mode=ParseMode.HTML, reply_markup=admin_queue_markup()
        )
        return

    if data.startswith("adm:q:"):
        delta = int(data.split(":")[2])
        old_q = int(get_setting("live_queue") or "0")
        new_q = max(0, old_q + delta)
        set_setting("live_queue", str(new_q))
        await query.message.edit_text(
            admin_queue_text(), parse_mode=ParseMode.HTML, reply_markup=admin_queue_markup()
        )
        if old_q > 1 and new_q <= 1:
            await send_wait_alerts(context)
        return

    if data.startswith("adm:d:"):
        pct = data.split(":")[2]
        set_setting("discount_pct", pct)
        if pct == "0":
            set_setting("discount_reason", "")
        await query.message.edit_text(
            f"✅ Umumiy chegirma o‘rnatildi: <b>{pct}%</b>", parse_mode=ParseMode.HTML
        )
        return

    if data.startswith("adm:dr:"):
        reason = data.split(":", 2)[2]
        set_setting("discount_reason", reason)
        await query.message.edit_text(
            f"✅ Chegirma sababi: <b>{html.escape(reason)}</b> ({get_setting('discount_pct')}%)",
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("adm:dur:"):
        dur = data.split(":")[2]
        set_setting("duration_min", dur)
        await query.message.edit_text(
            f"✅ 1 mijoz vaqti: <b>{dur} daqiqa</b>", parse_mode=ParseMode.HTML
        )
        return

    if data.startswith("adm:edit:"):
        field = data.split(":")[2]
        context.user_data["admin_edit"] = field
        prompts = {
            "hours": "Ish vaqtini kiriting (masalan: <code>09:00-21:00</code>):",
            "barber_name": "Sartarosh ism-familiyasini yozing:",
            "barber_category": "Toifasini yozing (masalan: Oliy toifa sartarosh):",
            "barber_exp": "Tajribasini yozing (masalan: 7 yil):",
            "barber_phone": "Telefon raqamini yozing (masalan: +998 90 123 45 67):",
            "barber_address": "Manzilni yozing:",
            "price_hair": "Soch olish narxini faqat raqam bilan yozing (masalan: 40000):",
            "price_beard": "Soqol olish narxini faqat raqam bilan yozing (masalan: 25000):",
            "price_edge": "Kantofka narxini faqat raqam bilan yozing (masalan: 15000):",
            "barber_photo_id": "Sartarosh rasmini yuboring (foto sifatida):",
            "shop_photo_id": "Sartaroshxona rasmini yuboring (foto sifatida):",
            "holiday_bc": "Bayram oldi xabarnoma matnini yozing (oxirgi 14 kunda kelmagan mijozlarga ketadi):",
        }
        await query.message.reply_text(
            prompts.get(field, "Yangi qiymatni yuboring:"), parse_mode=ParseMode.HTML
        )
        return

    if data == "adm:bc:2w":
        sent, total = await send_2w_broadcast(
            context,
            "✂️ Salom! Oxirgi soch oldirganingizga 2 haftadan oshdi. Sartaroshxonamizda bo‘sh vaqtlar bor!",
        )
        await query.message.edit_text(
            f"📩 2 haftalik eslatma yuborildi: <b>{sent}/{total}</b> mijozga.",
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("adm:b:"):
        _, _, action, bid_s = data.split(":")
        bid = int(bid_s)
        with get_conn() as conn:
            b = conn.execute("SELECT * FROM bookings WHERE id = ? AND status = 'active'", (bid,)).fetchone()
            if not b:
                await query.message.edit_text("Bu navbat allaqachon yakunlangan yoki bekor qilingan.")
                return
            if action == "done":
                conn.execute("UPDATE bookings SET status = 'done' WHERE id = ?", (bid,))
                conn.execute(
                    """
                    UPDATE users
                    SET visits = visits + 1,
                        last_haircut = ?,
                        priority = 0,
                        personal_discount = 0,
                        personal_discount_reason = ''
                    WHERE user_id = ?
                    """,
                    (now_uz().date().isoformat(), b["user_id"]),
                )
                conn.commit()
                await query.message.edit_text(f"✅ Yakunlandi: {b['book_date']} {b['slot_time']}")
                try:
                    await context.bot.send_message(
                        b["user_id"],
                        "✅ Tashrifingiz uchun rahmat! 2 haftadan keyin bo‘sh vaqtlar haqida eslatib turamiz.",
                    )
                except Exception:
                    pass
                return

            conn.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (bid,))
            if action == "move":
                client_msg = (
                    f"🙏 Uzr! {b['book_date']} {b['slot_time']} dagi navbat paytida sartaroshning zarur ishi chiqib qoldi.\n"
                    f"Iltimos, «{BTN_BOOK}» tugmasidan boshqa bo‘sh vaqtni tanlang."
                )
                adm_msg = "🔄 Uzr xabari yuborildi (ko‘chirish)."
            elif action == "prio":
                conn.execute("UPDATE users SET priority = 1 WHERE user_id = ?", (b["user_id"],))
                client_msg = (
                    f"🙏 Uzr! {b['book_date']} {b['slot_time']} dagi navbat qoldirildi.\n"
                    "⭐ Keyingi safar sizni <b>1-navbat</b> qilib qabul qilamiz!"
                )
                adm_msg = "⭐ Mijozga keyingi safar 1-navbat berildi."
            else:
                conn.execute(
                    """
                    UPDATE users
                    SET personal_discount = CASE WHEN personal_discount < 10 THEN 10 ELSE personal_discount END,
                        personal_discount_reason = 'Sartarosh uzri'
                    WHERE user_id = ?
                    """,
                    (b["user_id"],),
                )
                client_msg = (
                    f"🙏 Uzr! {b['book_date']} {b['slot_time']} dagi navbat qoldirildi.\n"
                    "🎁 Keyingi safar sizga <b>10% chegirma</b> qilib beramiz!"
                )
                adm_msg = "🎁 Mijozga 10% uzr chegirmasi berildi."
            conn.commit()
        await query.message.edit_text(adm_msg)
        try:
            await context.bot.send_message(b["user_id"], client_msg, parse_mode=ParseMode.HTML)
        except Exception:
            pass


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = ensure_user(update.effective_user)
    if not user["is_admin"]:
        return
    field = context.user_data.get("admin_edit")
    if field not in ("barber_photo_id", "shop_photo_id"):
        return
    file_id = update.effective_message.photo[-1].file_id
    set_setting(field, file_id)
    clear_admin_state(context)
    await update.effective_message.reply_text("✅ Rasm saqlandi!", reply_markup=admin_kb())


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = ensure_user(update.effective_user)
    text = (update.effective_message.text or "").strip()

    if user["awaiting_admin_pw"]:
        if not ADMIN_PASSWORD:
            with get_conn() as conn:
                conn.execute("UPDATE users SET awaiting_admin_pw = 0 WHERE user_id = ?", (user["user_id"],))
                conn.commit()
            await update.effective_message.reply_text(
                "⚠️ Serverda ADMIN_PASSWORD o‘rnatilmagan. Render sozlamasiga qo‘shing."
            )
            return
        if text == ADMIN_PASSWORD:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE users SET is_admin = 1, awaiting_admin_pw = 0, unlock_taps = 0 WHERE user_id = ?",
                    (user["user_id"],),
                )
                conn.commit()
            await update.effective_message.reply_text(
                "✅ <b>Admin paneli butunlay ochildi!</b>\nBundan keyin sizga faqat Sartarosh paneli chiqadi.",
                parse_mode=ParseMode.HTML,
                reply_markup=admin_kb(),
            )
        else:
            with get_conn() as conn:
                conn.execute("UPDATE users SET awaiting_admin_pw = 0 WHERE user_id = ?", (user["user_id"],))
                conn.commit()
            await update.effective_message.reply_text("❌ Parol noto‘g‘ri.")
        return

    if user["is_admin"]:
        edit_field = context.user_data.get("admin_edit")
        if edit_field and text not in (
            ABTN_QUEUE, ABTN_BOOKINGS, ABTN_DISCOUNT, ABTN_SCHEDULE,
            ABTN_PROFILE, ABTN_BROADCAST, ABTN_REPORT,
        ):
            if edit_field == "hours":
                parts = text.replace(" ", "").split("-")
                if len(parts) != 2 or ":" not in parts[0] or ":" not in parts[1]:
                    await update.effective_message.reply_text("Format: <code>09:00-21:00</code>", parse_mode=ParseMode.HTML)
                    return
                set_setting("work_start", parts[0])
                set_setting("work_end", parts[1])
                clear_admin_state(context)
                await update.effective_message.reply_text(
                    f"✅ Ish vaqti saqlandi: {parts[0]} – {parts[1]}", reply_markup=admin_kb()
                )
                return
            if edit_field == "holiday_bc":
                clear_admin_state(context)
                sent, total = await send_2w_broadcast(context, f"🎉 {html.escape(text)}")
                await update.effective_message.reply_text(
                    f"📢 Bayram xabarnomasi yuborildi: <b>{sent}/{total}</b> mijozga.",
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_kb(),
                )
                return
            if edit_field in ("price_hair", "price_beard", "price_edge"):
                digits = "".join(ch for ch in text if ch.isdigit())
                if not digits:
                    await update.effective_message.reply_text("Faqat raqam kiriting (masalan: 40000).")
                    return
                set_setting(edit_field, digits)
                clear_admin_state(context)
                await update.effective_message.reply_text(
                    f"✅ Narx saqlandi: {fmt_uzs(int(digits))}", reply_markup=admin_kb()
                )
                return
            if edit_field in ("barber_photo_id", "shop_photo_id"):
                await update.effective_message.reply_text("Iltimos, matn emas, rasm yuboring.")
                return
            set_setting(edit_field, text)
            clear_admin_state(context)
            await update.effective_message.reply_text("✅ Saqlandi!", reply_markup=admin_kb())
            return

        clear_admin_state(context)
        if text == ABTN_QUEUE:
            await update.effective_message.reply_text(
                admin_queue_text(), parse_mode=ParseMode.HTML, reply_markup=admin_queue_markup()
            )
        elif text == ABTN_BOOKINGS:
            await admin_show_bookings(update)
        elif text == ABTN_DISCOUNT:
            await admin_show_discount(update)
        elif text == ABTN_SCHEDULE:
            await admin_show_schedule(update)
        elif text == ABTN_PROFILE:
            await admin_show_profile_editor(update)
        elif text == ABTN_BROADCAST:
            await admin_show_broadcast(update)
        elif text == ABTN_REPORT:
            await update.effective_message.reply_text(
                build_daily_report(now_uz().date().isoformat()), parse_mode=ParseMode.HTML
            )
        else:
            await update.effective_message.reply_text("Kerakli bo‘limni tanlang:", reply_markup=admin_kb())
        return

    if not user["phone"]:
        await send_phone_gate(update)
        return

    if text == BTN_STATUS:
        await show_status(update)
    elif text == BTN_BOOK:
        await show_booking_start(update, user)
    elif text == BTN_ABOUT:
        await show_about(update)
    elif text == BTN_PROFILE:
        await show_profile(update, user)
    else:
        await update.effective_message.reply_text("Kerakli tugmani tanlang 👇", reply_markup=customer_kb())


async def auto_close_loop(app: Application) -> None:
    while True:
        try:
            now = now_uz()
            today_s = now.date().isoformat()
            if now.hour == 22 and now.minute == 0 and get_setting("last_daily_close") != today_s:
                set_setting("last_daily_close", today_s)
                set_setting("status", "closed")
                set_setting("live_queue", "0")
                report = build_daily_report(today_s)
                for aid in get_admins():
                    try:
                        await app.bot.send_message(
                            aid,
                            f"🌙 <b>Soat 22:00 — Sartaroshxona avtomatik yopildi.</b>\n\n{report}",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass
        except Exception as exc:
            logger.exception("auto_close_loop error: %s", exc)
        await asyncio.sleep(30)


async def post_init(app: Application) -> None:
    asyncio.create_task(auto_close_loop(app))


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - sartarosh-bot is running")

    def log_message(self, format, *args):
        return


def start_health_server() -> None:
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    logger.info("Health server listening on port %s", PORT)


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set!")
    init_db()
    start_health_server()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(MessageHandler(filters.CONTACT, handle_contact))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    logger.info("Starting sartarosh-bot polling...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
