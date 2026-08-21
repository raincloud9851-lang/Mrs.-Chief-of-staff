# Secretary Bot (Bot API edition)

A Telegram assistant bot that triages incoming messages, auto-answers
verified FAQs, and drafts everything else for your one-tap approval.
Built on the official Bot API — it does **not** automate your personal
Telegram account.

## Why this version instead of a "userbot"

Telegram's Terms of Service prohibit automating a *personal* account
(via libraries like Telethon/Pyrogram acting as you). Violating this can
get the account limited or banned, and auto-replying to your real
contacts without their knowledge is a consent problem independent of
Telegram's rules. This bot instead:

- Runs as its own bot identity (`@YourSecretaryBot`) that people choose
  to message — no deception about who/what they're talking to.
- Never reads or touches your personal inbox.
- Auto-sends only pre-written, verbatim FAQ answers you control in
  `knowledge_base.json` — the AI chooses *which* answer fits, but never
  freely generates the text that goes out unsupervised.
- Routes anything about money, refunds, or payments to your approval
  queue, always, no exceptions.
- Silently drops spam instead of engaging with it (no "roast mode" —
  that's a fast way to get a bot reported).

## Setup

1. **Create the bot:** message [@BotFather](https://t.me/BotFather) on
   Telegram, run `/newbot`, follow the prompts. Copy the token.
2. **Get your numeric user ID:** message
   [@userinfobot](https://t.me/userinfobot). Copy the number.
3. **Get an OpenAI API key** from platform.openai.com.
4. **(Optional but recommended) Set up Google Sheets logging:**
   - Google Cloud Console → new project → enable "Google Sheets API".
   - Create a service account, download its JSON key, save it as
     `service_account.json` in this folder.
   - Create a Google Sheet, share it (Editor access) with the email
     found in `service_account.json` under `client_email`.
   - Copy the Sheet ID from its URL:
     `docs.google.com/spreadsheets/d/THIS_PART/edit`
   - If you skip this step, the bot still runs fine — it just logs to
     the console instead of a sheet.
5. **Fill in `.env`** (copy from `.env.example`).
6. **Edit `knowledge_base.json`** — replace the placeholder answers with
   your real business info. This is the most important file: it's the
   only source of truth for anything auto-sent.
7. **Edit `personalities.json`** — swap `[Your Name]` / `[your domain]`
   for your actual details.
8. Install and run:
   ```bash
   pip install -r requirements.txt
   python main.py
   ```

## How it behaves

- Someone messages the bot → checked against your FAQ keywords first.
- **Clean FAQ match, not money-related** → auto-sends the exact answer
  from `knowledge_base.json` immediately.
- **Anything else** → GPT-4o classifies it (lead / spam / general) and
  drafts a reply, then sends *you* a message with Approve / Edit / Skip
  buttons. Nothing reaches the other person until you tap Approve (or
  send an edited version via `/send <id> <text>`).
- **Spam** → silently ignored, logged, no notification to you (so you're
  not interrupted by it), no reply sent to the spammer.
- **Refund/payment/invoice keywords** → always escalated to you, even if
  they technically match an FAQ.

## Owner commands (only work for your OWNER_ID)

- `/start` — status + quick menu
- `/toggle` — turn auto-reply on/off entirely
- `/personality <name>` — switch tone (see `personalities.json`)
- `/stats` — today's counts
- `/send <approval_id> <text>` — send an edited version of a draft

## What I deliberately left out (and why)

- **100 personalities.** More isn't better here — see "On the 100
  personalities idea" below.
- **Auto-moderation / auto-ban in groups.** False positives banning real
  members are worse than manual moderation; add this later once you
  trust the classifier on your actual traffic.
- **Payment/crypto auto-verification.** Verifying a payment from a
  screenshot is exactly the kind of thing that needs a human, every
  time — the cost of a false positive is real money.
- **"Do not disturb, will reply at 9AM" auto-messages.** Sending a
  templated "owner is asleep" message to a stranger doesn't add value
  over just... replying at 9AM. Left out to reduce message volume.
- **Encrypting knowledge_base.json.** If your server is compromised,
  encrypting a file whose decryption key lives on the same server
  protects against approximately nothing. If you need real protection,
  that's a server-security problem (proper secrets management, access
  control), not an app-level one — encrypting this specific file would
  be theater.

## Rate limits & scaling

Telegram's Bot API has generous limits for typical use (roughly 30
messages/second bot-wide, 1/second per chat) — you're extremely unlikely
to hit these outside high-volume situations, and if you do, `python-telegram-bot`
will queue automatically.