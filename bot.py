"""Telegram polling entry point. Run with: python bot.py"""
import logging
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

from db import add_product_from_channel, init_db, log_message, search_products
from llm import chat, make_caption

load_dotenv(Path(__file__).with_name(".env"))
logging.basicConfig(level=logging.INFO)
ERROR_TEXT = "مشکلی پیش آمد، لطفاً بعداً تلاش کنید."
_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
ADMIN_USER_IDS = {
    value.strip() for value in os.getenv("ADMIN_USER_IDS", "").split(",") if value.strip()
}
CHANNEL_ID = os.getenv("CHANNEL_ID", "").strip()
PENDING = {}
EDIT_MODE = {}


def _fa_price(price: int) -> str:
    return f"{price:,}".replace(",", "٬").translate(_DIGITS) + " تومان"


def _is_admin(user_id) -> bool:
    return str(user_id) in ADMIN_USER_IDS


def _parse_product(short_desc: str) -> tuple[int, int, str]:
    price_match = re.search(r"قیمت:\s*(\d+)", short_desc)
    stock_match = re.search(r"موجودی:\s*(\d+)", short_desc)
    name_lines = [
        line.strip() for line in short_desc.splitlines()
        if line.strip() and not re.match(r"\s*(قیمت|موجودی)\s*:\s*\d+\s*$", line)
    ]
    price = int(price_match.group(1)) if price_match else 0
    stock = int(stock_match.group(1)) if stock_match else 0
    return price, stock, name_lines[0] if name_lines else "محصول جدید"


async def _show_preview(user_id: int, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    pending = PENDING[user_id]
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("تأیید", callback_data=f"publish:{chat_id}:0"),
        InlineKeyboardButton("ویرایش کپشن", callback_data=f"edit:{chat_id}:0"),
        InlineKeyboardButton("لغو", callback_data=f"cancel:{chat_id}:0"),
    ]])
    message = await context.bot.send_photo(
        chat_id=chat_id, photo=pending["file_id"], caption=pending["caption"], reply_markup=keyboard
    )
    pending["preview_chat_id"] = chat_id
    pending["preview_msg_id"] = message.message_id
    # Replace placeholder message IDs with the preview's actual ID.
    await message.edit_reply_markup(reply_markup=InlineKeyboardMarkup([[
        InlineKeyboardButton("تأیید", callback_data=f"publish:{chat_id}:{message.message_id}"),
        InlineKeyboardButton("ویرایش کپشن", callback_data=f"edit:{chat_id}:{message.message_id}"),
        InlineKeyboardButton("لغو", callback_data=f"cancel:{chat_id}:{message.message_id}"),
    ]]))


async def _publish_product(pending, context: ContextTypes.DEFAULT_TYPE):
    if not CHANNEL_ID:
        raise RuntimeError("CHANNEL_ID تنظیم نشده است.")
    photo_file = await context.bot.get_file(pending["file_id"])
    photo_bytes = await photo_file.download_as_bytearray()
    posted = await context.bot.send_photo(
        chat_id=CHANNEL_ID, photo=bytes(photo_bytes), caption=pending["caption"]
    )
    return add_product_from_channel(
        pending["name"], pending["price"], pending["stock"],
        pending["description"], posted.link or "",
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    text = "سلام! به فروشگاه ما خوش آمدید. چطور می‌توانم کمکتان کنم؟ برای دیدن محصولات /products را بزنید."
    log_message(user_id, "user", "/start")
    log_message(user_id, "assistant", text)
    await update.message.reply_text(text)


async def products(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    log_message(user_id, "user", "/products")
    try:
        items = search_products("")
        if items:
            text = "محصولات فروشگاه:\n" + "\n".join(
                f"• {item['name']} — {_fa_price(item['price'])}" for item in items
            )
        else:
            text = "فعلاً محصولی برای نمایش نداریم."
        log_message(user_id, "assistant", text)
    except Exception:
        logging.exception("Failed to list products")
        text = ERROR_TEXT
        log_message(user_id, "assistant", text)
    await update.message.reply_text(text)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    try:
        text = await chat(user_id, update.message.text)
    except Exception:
        logging.exception("Message handling failed")
        text = ERROR_TEXT
        log_message(user_id, "assistant", text)
    await update.message.reply_text(text)


async def handle_admin_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if not _is_admin(user_id):
        await update.message.reply_text("این قابلیت فقط برای ادمین است.")
        return
    short_desc = update.message.caption or ""
    price, stock, name = _parse_product(short_desc)
    try:
        caption = await make_caption(short_desc, os.getenv("SHOP_NAME") or "فروشگاه ما")
        PENDING[user_id] = {"file_id": update.message.photo[-1].file_id, "caption": caption,
                            "price": price, "stock": stock, "name": name, "description": short_desc}
        await _show_preview(user_id, update.effective_chat.id, context)
    except Exception:
        logging.exception("Could not prepare channel product preview")
        await update.message.reply_text(ERROR_TEXT)


async def handle_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    if EDIT_MODE.pop(user_id, False):
        if user_id in PENDING:
            PENDING[user_id]["caption"] = update.message.text
            await _show_preview(user_id, update.effective_chat.id, context)
            return
    await on_text(update, context)


async def handle_publish_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    if not _is_admin(user_id):
        await query.answer("این قابلیت فقط برای ادمین است.", show_alert=True)
        return
    parts = (query.data or "").split(":")
    if len(parts) != 3:
        await query.answer("درخواست معتبر نیست.", show_alert=True)
        return
    action, callback_chat, callback_message = parts
    pending = PENDING.get(user_id)
    if not pending or (str(pending.get("preview_chat_id")), str(pending.get("preview_msg_id"))) != (callback_chat, callback_message):
        await query.answer("این پیش‌نمایش دیگر فعال نیست.", show_alert=True)
        return
    await query.answer()
    if action == "cancel":
        PENDING.pop(user_id, None)
        EDIT_MODE.pop(user_id, None)
        await query.message.reply_text("لغو شد.")
        return
    if action == "edit":
        EDIT_MODE[user_id] = True
        await query.message.edit_reply_markup(reply_markup=None)
        await query.message.reply_text("کپشن جدید را به‌صورت یک پیام متنی بفرستید.")
        return
    if action != "publish":
        return
    try:
        await _publish_product(pending, context)
        PENDING.pop(user_id, None)
        await query.message.reply_text("منتشر شد ✅")
    except Exception:
        logging.exception("Could not publish channel product")
        await query.message.reply_text("انتشار انجام نشد. تنظیمات را بررسی کنید و دوباره تلاش کنید.")


def main():
    init_db()
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("لطفاً TELEGRAM_BOT_TOKEN را در فایل .env تنظیم کنید.")

    WORKER_URL = "https://steep-sky-091c.fnnzktlf2nvq4mtay7jad.workers.dev".rstrip("/")

    app = (
        Application.builder()
        .token(token)
        .base_url(f"{WORKER_URL}/bot")
        .base_file_url(f"{WORKER_URL}/file/bot")
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("products", products))
    app.add_handler(MessageHandler(filters.PHOTO & filters.Caption(), handle_admin_photo))
    app.add_handler(CallbackQueryHandler(handle_publish_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_edit_text))
    app.run_polling()


if __name__ == "__main__":
    main()
