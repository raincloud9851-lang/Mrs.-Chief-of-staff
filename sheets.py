"""
Lightweight Google Sheets logger. Keeps three tabs: Messages, Replies, Spam.
Falls back to local-only logging (prints a warning once) if credentials
aren't configured yet, so the bot still runs during initial setup.
"""

import os
import logging
from datetime import datetime, date

log = logging.getLogger("secretary-bot.sheets")

try:
    import gspread
    from google.oauth2.service_account import Credentials
    GSPREAD_AVAILABLE = True
except ImportError:
    GSPREAD_AVAILABLE = False

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetLogger:
    def __init__(self):
        self.enabled = False
        self._today_counts = {"messages": 0, "auto": 0, "approved": 0, "spam": 0, "day": date.today()}

        sheet_id = os.getenv("GOOGLE_SHEET_ID")
        cred_file = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")

        if not GSPREAD_AVAILABLE or not sheet_id or not os.path.exists(cred_file):
            log.warning(
                "Google Sheets not configured (missing gspread, GOOGLE_SHEET_ID, or "
                "%s) -- logging to console only. See .env.example for setup.", cred_file
            )
            return

        try:
            creds = Credentials.from_service_account_file(cred_file, scopes=SCOPES)
            gc = gspread.authorize(creds)
            self.sh = gc.open_by_key(sheet_id)
            self.messages_ws = self._get_or_create_ws("Messages", ["Time", "UserID", "Name", "Text"])
            self.replies_ws = self._get_or_create_ws("Replies", ["Time", "UserID", "Text", "Mode"])
            self.spam_ws = self._get_or_create_ws("Spam", ["Time", "UserID", "Name", "Text"])
            self.enabled = True
            log.info("Google Sheets logging enabled.")
        except Exception as e:
            log.error("Failed to connect to Google Sheets: %s -- logging to console only.", e)

    def _get_or_create_ws(self, title, header):
        try:
            ws = self.sh.worksheet(title)
        except Exception:
            ws = self.sh.add_worksheet(title=title, rows=1000, cols=len(header))
            ws.append_row(header)
        return ws

    def _reset_if_new_day(self):
        if self._today_counts["day"] != date.today():
            self._today_counts = {"messages": 0, "auto": 0, "approved": 0, "spam": 0, "day": date.today()}

    def log_message(self, user_id, name, text):
        self._reset_if_new_day()
        self._today_counts["messages"] += 1
        ts = datetime.now().isoformat(timespec="seconds")
        if self.enabled:
            self.messages_ws.append_row([ts, str(user_id), name, text])
        else:
            log.info("[MSG] %s (%s): %s", name, user_id, text)

    def log_reply(self, user_id, text, mode):
        self._reset_if_new_day()
        if mode == "auto-faq":
            self._today_counts["auto"] += 1
        else:
            self._today_counts["approved"] += 1
        ts = datetime.now().isoformat(timespec="seconds")
        if self.enabled:
            self.replies_ws.append_row([ts, str(user_id), text, mode])
        else:
            log.info("[REPLY:%s] to %s: %s", mode, user_id, text)

    def log_spam(self, user_id, name, text):
        self._reset_if_new_day()
        self._today_counts["spam"] += 1
        ts = datetime.now().isoformat(timespec="seconds")
        if self.enabled:
            self.spam_ws.append_row([ts, str(user_id), name, text])
        else:
            log.info("[SPAM] %s (%s): %s", name, user_id, text)

    def today_stats(self):
        self._reset_if_new_day()
        return self._today_counts