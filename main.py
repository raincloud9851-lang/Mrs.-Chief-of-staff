"""
Secretary Bot -- Bot API version (no userbot, no ToS risk to your personal account)

Architecture:
  - A dedicated Telegram bot (via BotFather) that people message directly.
  - Messages are classified into: FAQ match / hot lead / needs-human / spam.
  - FAQ matches auto-send a VERBATIM answer from knowledge_base.json (never
    freely generated -- this is what makes auto-send safe).
  - Everything else is drafted and sent to YOU for one-tap approve/edit/reject
    before it goes to the person who messaged.
  - Financial/refund/payment topics ALWAYS go to the approval queue, never
    auto-send, regardless of FAQ match.
  - All conversations logged to a Google Sheet for visibility.

Run: python main.py
"""

import os
import json
import logging
import re
import asyncio
from pathlib import Path
from datetime import datetime, time as dtime

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters
)
from openai import OpenAI
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from sheets import SheetLogger

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("secretary-bot")

load_dotenv()
BASE_DIR = Path(__file__).resolve().parent


def resolve_project_file(filename: str) -> Path:
    """Find a project file across case-sensitive and case-insensitive filesystems."""
    path = BASE_DIR / filename
    if path.exists():
        return path

    for candidate in BASE_DIR.iterdir():
        if candidate.is_file() and candidate.name.lower() == filename.lower():
            return candidate

    return path


BOT_TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID"))
DEFAULT_LANG = os.getenv("DEFAULT_LANGUAGE", "en")
QUIET_START = int(os.getenv("QUIET_HOURS_START", 23))
QUIET_END = int(os.getenv("QUIET_HOURS_END", 8))

client_ai = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
sheet = SheetLogger()

with resolve_project_file("knowledge_base.json").open("r", encoding="utf-8") as f:
    KB = json.load(f)
with resolve_project_file("Personalities.JSON").open("r", encoding="utf-8") as f:
    PERSONALITIES = json.load(f)

STATE = {
    "personality": "professional",
    "auto_reply_enabled": True,
    "pending_approvals": {},   # approval_id -> {user_id, user_name, text, draft, kind}
}

# Topics that must NEVER auto-send, even on an FAQ keyword match.
SENSITIVE_ALWAYS_ESCALATE = ["refund", "payment", "invoice", "wire", "crypto address", "bank"]


# ---------- Classification & drafting ----------

def match_faq(text: str):
    """Exact keyword match against knowledge_base.json. Returns (key, entry) or None."""
    text_l = text.lower()
    for key, entry in KB.items():
        if key.startswith("_"):
            continue
        if any(kw in text_l for kw in entry["keywords"]):
            return key, entry
    return None


def is_sensitive(text: str) -> bool:
    text_l = text.lower()
    return any(term in text_l for term in SENSITIVE_ALWAYS_ESCALATE)


async def classify_and_draft(text: str, sender_name: str):
    """
    Single LLM call: classify intent AND draft a reply if it's not a clean FAQ hit.
    Returns dict: {intent: 'faq'|'lead'|'spam'|'general', draft: str|None, reason: str}
    """
    personality_prompt = PERSONALITIES[STATE["personality"]]["prompt"]
    system = f"""{personality_prompt}

You are triaging an incoming message for your owner. Classify it and draft a short reply.
Return ONLY valid JSON, no markdown fences, in this exact shape:
{{"intent": "lead" | "spam" | "general", "confidence": "high"|"low", "draft": "your drafted reply", "reason": "one line why"}}

Rules:
- intent="spam": unsolicited crypto/investment pitches, adult content, "quick money" schemes directed AT the owner.
- intent="lead": asks about pricing, services, booking, or shows clear buying interest.
- intent="general": anything else that needs a human-quality reply.
- Never invent specific facts (prices, dates, policies) you don't know -- if unsure, draft a reply that says you'll check and get back to them.
- Keep drafts short and natural, matching the sender's tone reasonably.
"""
    resp = client_ai.chat.completions.create(
        model="gpt-4o",
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": f"Message from {sender_name}: {text}"}
        ],
        response_format={"type": "json_object"}
    )
    try:
        return json.loads(resp.choices[0].message.content)
    except Exception:
        return {"intent": "general", "confidence": "low", "draft": None, "reason": "parse_error"}


def in_quiet_hours() -> bool:
    now_h = datetime.now().hour
    if QUIET_START > QUIET_END:  # wraps midnight
        return now_h >= QUIET_START or now_h < QUIET_END
    return QUIET_START <= now_h < QUIET_END


# ---------- Telegram: incoming messages from the public ----------

async def handle_incoming(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id == OWNER_ID:
        return  # owner uses commands, not free-text triage

    if not STATE["auto_reply_enabled"]:
        return

    text = update.message.text
    if not text:
        return
    sender = update.effective_user
    sender_name = sender.first_name or sender.username or "there"

    sheet.log_message(sender.id, sender_name, text)

    # 1. Clean FAQ match, not sensitive -> auto-send verbatim answer
    faq_hit = match_faq(text)
    if faq_hit and not is_sensitive(text):
        key, entry = faq_hit
        await update.message.reply_text(entry["answer"])
        sheet.log_reply(sender.id, entry["answer"], mode="auto-faq")
        if entry.get("always_notify_owner"):
            await context.bot.send_message(
                OWNER_ID, f"ℹ️ Auto-answered a {key} question for {sender_name}, FYI: {text}"
            )
        return

    # 2. Otherwise classify + draft, route to owner approval queue
    result = await classify_and_draft(text, sender_name)
    intent = result.get("intent", "general")

    if intent == "spam":
        sheet.log_spam(sender.id, sender_name, text)
        return  # silently ignore, no reply, no owner interruption

    draft = result.get("draft") or "Thanks for your message -- I'll get back to you shortly."
    approval_id = f"{sender.id}_{int(datetime.now().timestamp())}"
    STATE["pending_approvals"][approval_id] = {
        "user_id": sender.id,
        "user_name": sender_name,
        "original": text,
        "draft": draft,
        "intent": intent,
    }

    if is_sensitive(text):
        # Let sender know a human will follow up, don't leave them hanging
        await update.message.reply_text(
            "Thanks -- this needs a personal look, I've flagged it and you'll hear back shortly."
        )

    tag = "🔥 HOT LEAD" if intent == "lead" else "💬"
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Send as-is", callback_data=f"approve:{approval_id}"),
        InlineKeyboardButton("✏️ Edit", callback_data=f"edit:{approval_id}"),
        InlineKeyboardButton("🚫 Skip", callback_data=f"skip:{approval_id}"),
    ]])
    await context.bot.send_message(
        OWNER_ID,
        f"{tag} from {sender_name}:\n\"{text}\"\n\nDraft reply:\n\"{draft}\"\n\n"
        f"({result.get('reason', '')})",
        reply_markup=keyboard
    )


async def handle_approval_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    action, approval_id = query.data.split(":", 1)
    pending = STATE["pending_approvals"].get(approval_id)
    if not pending:
        await query.edit_message_text("This request is no longer pending.")
        return

    if action == "approve":
        await context.bot.send_message(pending["user_id"], pending["draft"])
        sheet.log_reply(pending["user_id"], pending["draft"], mode="owner-approved")
        await query.edit_message_text(f"✅ Sent to {pending['user_name']}: \"{pending['draft']}\"")
        del STATE["pending_approvals"][approval_id]

    elif action == "skip":
        await query.edit_message_text(f"🚫 Skipped reply to {pending['user_name']}.")
        del STATE["pending_approvals"][approval_id]

    elif action == "edit":
        await query.edit_message_text(
            f"✏️ Reply with the corrected text for {pending['user_name']}, "
            f"prefixed with /send {approval_id}\n\nOriginal draft:\n{pending['draft']}"
        )


async def send_edited(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/send <approval_id> <edited text> -- owner-only, sends a corrected draft."""
    if update.effective_user.id != OWNER_ID:
        return
    parts = update.message.text.split(maxsplit=2)
    if len(parts) < 3:
        await update.message.reply_text("Usage: /send <approval_id> <your edited reply>")
        return
    _, approval_id, edited_text = parts
    pending = STATE["pending_approvals"].get(approval_id)
    if not pending:
        await update.message.reply_text("That request is no longer pending.")
        return
    await context.bot.send_message(pending["user_id"], edited_text)
    sheet.log_reply(pending["user_id"], edited_text, mode="owner-edited")
    await update.message.reply_text(f"✅ Sent edited reply to {pending['user_name']}.")
    del STATE["pending_approvals"][approval_id]


# ---------- Owner control commands ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        await update.message.reply_text("Hi! Send me a message and I'll help however I can.")
        return
    keyboard = [
        [InlineKeyboardButton("🎭 Change Personality", callback_data="menu:personality")],
        [InlineKeyboardButton("📊 Today's Stats", callback_data="menu:stats")],
        [InlineKeyboardButton("🤖 Toggle Auto-Reply", callback_data="menu:toggle")],
    ]
    status = "ON" if STATE["auto_reply_enabled"] else "OFF"
    await update.message.reply_text(
        f"👋 Mrs. Chief of Staff, online.\nAuto-reply: {status}\nPersonality: "
        f"{PERSONALITIES[STATE['personality']]['name']}\n\nPending approvals: "
        f"{len(STATE['pending_approvals'])}",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def toggle_auto_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    STATE["auto_reply_enabled"] = not STATE["auto_reply_enabled"]
    await update.message.reply_text(
        f"Auto-reply is now {'ON' if STATE['auto_reply_enabled'] else 'OFF'}."
    )


async def set_personality(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    args = context.args
    if not args or args[0] not in PERSONALITIES:
        options = ", ".join(PERSONALITIES.keys())
        await update.message.reply_text(f"Usage: /personality <name>\nOptions: {options}")
        return
    STATE["personality"] = args[0]
    await update.message.reply_text(f"Personality set to: {PERSONALITIES[args[0]]['name']}")


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != OWNER_ID:
        return
    s = sheet.today_stats()
    await update.message.reply_text(
        f"📊 Today:\nMessages: {s['messages']}\nAuto-answered: {s['auto']}\n"
        f"Owner-approved: {s['approved']}\nSpam blocked: {s['spam']}\n"
        f"Pending approvals: {len(STATE['pending_approvals'])}"
    )


# ---------- Daily digest ----------

async def send_daily_digest(app: Application):
    s = sheet.today_stats()
    await app.bot.send_message(
        OWNER_ID,
        f"🌙 Daily digest:\n{s['messages']} messages, {s['auto']} auto-answered, "
        f"{s['approved']} you approved, {s['spam']} spam blocked.\n"
        f"{len(STATE['pending_approvals'])} still pending your review."
    )


async def _on_startup(app: Application):
    """Runs once inside the bot's own event loop -- safe place to start the scheduler."""
    scheduler = AsyncIOScheduler()
    scheduler.add_job(lambda: app.create_task(send_daily_digest(app)), "cron", hour=21)
    scheduler.start()
    log.info("Scheduler started.")


def main():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    app = ApplicationBuilder().token(BOT_TOKEN).post_init(_on_startup).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("toggle", toggle_auto_reply))
    app.add_handler(CommandHandler("personality", set_personality))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CommandHandler("send", send_edited))
    app.add_handler(CallbackQueryHandler(handle_approval_callback, pattern=r"^(approve|edit|skip):"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_incoming))

    log.info("Secretary bot running (Bot API mode -- your personal account is untouched).")
    app.run_polling()


if __name__ == "__main__":
    main()