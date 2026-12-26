#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Zaka AI - a single-file Telegram bot that talks to any OpenAI-compatible API.

Everything is configured with environment variables. No key or token is ever
written inside this file.

Required variables:
    TELEGRAM_BOT_TOKEN   token from @BotFather
    AI_API_KEY           the provider key (starts with sk-)
Optional variables:
    AI_BASE_URL          default https://zaka.la/v1
    AI_MODEL             default zaka-standard
    REPLY_LANGUAGE       auto | ar | en      (default auto)
    MAX_HISTORY          messages kept per chat, 0 = no memory (default 12)
    PORT                 set by the host, only used for the health check page
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from telegram import BotCommand, Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ---------------------------------------------------------------------------
# 1. Settings, all read from environment variables
# ---------------------------------------------------------------------------

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
AI_API_KEY = os.environ.get("AI_API_KEY", "").strip()
def normalise_base_url(value: str) -> str:
    """Make any reasonable base URL work.

    We drop trailing slashes and a trailing "/chat/completions", because the
    code adds "/chat/completions" itself, and a bare host gets "/v1". So
    https://zaka.la, https://zaka.la/v1/, https://zaka.la/v1/chat/completions
    all end up as https://zaka.la/v1, and the request never becomes
    /v1/v1/chat/completions.
    """
    from urllib.parse import urlparse

    url = (value or "").strip().rstrip("/")
    if url.lower().endswith("/chat/completions"):
        url = url[: -len("/chat/completions")].rstrip("/")
    parsed = urlparse(url)
    if parsed.path in ("", "/"):
        url = url + "/v1"          # bare host: https://zaka.la -> https://zaka.la/v1
    return url


AI_BASE_URL = normalise_base_url(
    os.environ.get("AI_BASE_URL", "").strip() or "https://zaka.la/v1"
)
AI_MODEL = os.environ.get("AI_MODEL", "").strip() or "zaka-standard"
REPLY_LANGUAGE = (os.environ.get("REPLY_LANGUAGE", "").strip().lower() or "auto")

try:
    MAX_HISTORY = max(0, int(os.environ.get("MAX_HISTORY", "12")))
except ValueError:
    MAX_HISTORY = 12

REQUEST_TIMEOUT = 90.0          # seconds to wait for the AI provider
TELEGRAM_LIMIT = 4000           # Telegram's hard limit is 4096, keep a margin

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("zaka")


# ---------------------------------------------------------------------------
# 2. Startup checks: fail with one readable line, never a traceback
# ---------------------------------------------------------------------------

def check_config() -> None:
    """Stop right away with a clear message if a setting is missing."""
    problems = []

    if not TELEGRAM_BOT_TOKEN:
        problems.append(
            "TELEGRAM_BOT_TOKEN is empty. Add it in the host's Environment panel. "
            "| المتغير TELEGRAM_BOT_TOKEN ناقص."
        )
    elif ":" not in TELEGRAM_BOT_TOKEN:
        problems.append(
            "TELEGRAM_BOT_TOKEN looks wrong. It must look like 123456789:AAE... "
            "Copy it again from @BotFather. | شكل التوكن غلط."
        )

    if not AI_API_KEY:
        problems.append(
            "AI_API_KEY is empty. Add it in the host's Environment panel. "
            "| المتغير AI_API_KEY ناقص."
        )

    if not AI_BASE_URL.startswith("http"):
        problems.append(
            "AI_BASE_URL must start with https:// (example: https://zaka.la/v1). "
            "| رابط AI_BASE_URL لازم يبدأ بـ https://"
        )

    if REPLY_LANGUAGE not in ("auto", "ar", "en"):
        problems.append(
            "REPLY_LANGUAGE must be auto, ar or en. "
            "| قيمة REPLY_LANGUAGE لازم تكون auto أو ar أو en"
        )

    if problems:
        print("\n[CONFIG ERROR] The bot did not start:", file=sys.stderr)
        for item in problems:
            print("  - " + item, file=sys.stderr)
        print(
            "\nFix the variable(s) above in the host panel, save, and the service "
            "restarts by itself.\n",
            file=sys.stderr,
        )
        sys.exit(1)


# ---------------------------------------------------------------------------
# 3. Text used by the bot (Arabic by default, English when asked)
# ---------------------------------------------------------------------------

TEXTS = {
    "ar": {
        "start": (
            "أهلاً! أنا زاكا، مساعد ذكي على تيليجرام.\n\n"
            "ابعتلي أي سؤال أو رسالة وأنا برد عليك.\n\n"
            "/test لفحص الاتصال بمزود الذكاء الاصطناعي\n"
            "/clear لحذف المحادثة والبدء من جديد\n"
            "/help كل الأوامر"
        ),
        "help": (
            "الأوامر المتوفرة:\n"
            "/start رسالة الترحيب\n"
            "/test فحص الاتصال بمزود الذكاء الاصطناعي (السرعة، الموديل، نوع الخطأ)\n"
            "/clear حذف المحادثة الحالية والبدء من جديد\n"
            "/help عرض هذه القائمة"
        ),
        "cleared": "تم. حذفت المحادثة السابقة، ابدأ من جديد.",
        "nothing_to_clear": "ما في محادثة محفوظة أصلاً. ابعت رسالتك.",
        "typing_fail": "صار خطأ غير متوقع. جرّب مرة تانية بعد شوي.",
        "test_running": "جاري الفحص...",
        "test_ok": "الفحص نجح ✅",
        "test_fail": "الفحص فشل ❌",
    },
    "en": {
        "start": (
            "Hi! I am Zaka, a smart assistant on Telegram.\n\n"
            "Send me any question or message and I will answer.\n\n"
            "/test check the AI provider connection\n"
            "/clear delete this conversation and start over\n"
            "/help all commands"
        ),
        "help": (
            "Commands:\n"
            "/start welcome message\n"
            "/test check the AI provider (speed, model, error type)\n"
            "/clear delete this conversation and start over\n"
            "/help show this list"
        ),
        "cleared": "Done. The previous conversation is deleted, start fresh.",
        "nothing_to_clear": "There was no saved conversation. Just send your message.",
        "typing_fail": "Something went wrong. Please try again in a moment.",
        "test_running": "Testing...",
        "test_ok": "Test passed",
        "test_fail": "Test failed",
    },
}


def texts() -> dict:
    """Pick the bot's own wording: English only when REPLY_LANGUAGE=en."""
    return TEXTS["en"] if REPLY_LANGUAGE == "en" else TEXTS["ar"]


def build_system_prompt() -> str:
    if REPLY_LANGUAGE == "ar":
        language_line = (
            "Always answer in Arabic, in clear simple Modern Standard Arabic."
        )
    elif REPLY_LANGUAGE == "en":
        language_line = "Always answer in English."
    else:
        language_line = (
            "Answer in the same language the user writes in. If the user writes "
            "Arabic, answer in Arabic."
        )

    return (
        "You are Zaka, a helpful and concise assistant inside Telegram. "
        + language_line
        + " Keep answers short and easy to read on a phone screen. "
        "Use plain text: no markdown tables and no code fences unless the user "
        "asks for code. Never invent facts; if you are not sure, say so."
    )


# ---------------------------------------------------------------------------
# 4. The AI call (any OpenAI-compatible endpoint)
# ---------------------------------------------------------------------------

class AIError(Exception):
    """A failure we can explain to the user in one or two lines."""

    def __init__(self, title: str, detail: str = ""):
        super().__init__(title)
        self.title = title
        self.detail = detail


def explain_http_error(status: int, body: str) -> AIError:
    """Turn a provider status code into a clear Arabic explanation."""
    provider_message = ""
    error_code = ""
    try:
        import json as _json

        data = _json.loads(body)
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            provider_message = str(err.get("message") or err.get("code") or "")
            error_code = str(err.get("code") or "") + " " + str(err.get("type") or "")
        elif isinstance(err, str):
            provider_message = err
        elif isinstance(data, dict):
            provider_message = str(data.get("message") or "")
    except Exception:
        provider_message = body or ""

    provider_message = " ".join(provider_message.split())[:300]

    # A quota or balance problem can arrive as 402, 403 or 429. Trust the
    # provider's own wording first, so "no credit" never reads as "no permission".
    quota_words = ("quota", "insufficient", "balance", "credit", "billing")
    haystack = (error_code + " " + provider_message).lower()
    if any(word in haystack for word in quota_words):
        return AIError(
            "رصيد الحساب عند المزود خلص. عبّي رصيد من لوحة Zaka وبعدها /test بيرجع يشتغل.",
            ("رسالة المزود: " + provider_message) if provider_message else "",
        )

    if status == 401:
        title = "المفتاح مرفوض (401). راجع AI_API_KEY."
    elif status == 402:
        title = "الحساب بلا رصيد (402). عبّي رصيد عند المزود."
    elif status == 403:
        title = "المفتاح ما عنده صلاحية لهذا الطلب (403). راجع صلاحيات المفتاح."
    elif status == 404:
        title = "العنوان أو الموديل غلط (404). راجع AI_BASE_URL و AI_MODEL."
    elif status == 429:
        title = "تجاوزت الحد أو خلص الرصيد (429). استنى شوي أو راجع حسابك."
    elif 500 <= status < 600:
        title = "المزود عنده عطل مؤقت (" + str(status) + "). جرّب بعد دقيقة."
    else:
        title = "المزود رجّع خطأ (HTTP " + str(status) + ")."

    detail = ("رسالة المزود: " + provider_message) if provider_message else ""
    return AIError(title, detail)


async def ask_ai(messages: list, max_tokens: int | None = None) -> str:
    """Send the conversation to the provider and return the reply text."""
    url = AI_BASE_URL + "/chat/completions"
    payload = {
        "model": AI_MODEL,
        "messages": messages,
        "temperature": 0.7,
    }
    if max_tokens:
        payload["max_tokens"] = max_tokens

    headers = {
        "Authorization": "Bearer " + AI_API_KEY,
        "Content-Type": "application/json",
    }

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise AIError(
            "انتهت المدة وما رجع جواب (timeout). جرّب رسالة أقصر أو ارفع REQUEST_TIMEOUT."
        )
    except httpx.HTTPError as exc:
        raise AIError(
            "ما قدرت أوصل لعنوان الـ API. راجع AI_BASE_URL والإنترنت عند المزود.",
            str(exc)[:200],
        )

    if response.status_code != 200:
        raise explain_http_error(response.status_code, response.text)

    try:
        data = response.json()
        content = data["choices"][0]["message"]["content"]
    except Exception:
        raise AIError(
            "وصل رد من المزود بس مش مفهوم. غالباً AI_MODEL غلط أو العنوان غلط.",
            response.text[:200],
        )

    if isinstance(content, list):  # some providers return parts
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )

    content = (content or "").strip()
    if not content:
        raise AIError("المزود رجّع رد فاضي. جرّب مرة تانية.")
    return content


# ---------------------------------------------------------------------------
# 5. Per-chat memory and long-message splitting
# ---------------------------------------------------------------------------

HISTORY: dict[int, list] = {}


def get_history(chat_id: int) -> list:
    return list(HISTORY.get(chat_id, []))


def remember(chat_id: int, role: str, content: str) -> None:
    if MAX_HISTORY <= 0:
        return
    history = HISTORY.setdefault(chat_id, [])
    history.append({"role": role, "content": content})
    if len(history) > MAX_HISTORY:
        del history[: len(history) - MAX_HISTORY]


def clear_history(chat_id: int) -> int:
    """Delete one chat's history and return how many messages were removed."""
    return len(HISTORY.pop(chat_id, []))


def split_text(text: str, limit: int = TELEGRAM_LIMIT) -> list:
    """Cut a long answer into Telegram-sized pieces without breaking words."""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    chunks = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = 0
        for separator in ("\n\n", "\n", ". ", "؟ ", "! ", "، ", " ", ""):
            index = window.rfind(separator)
            if separator == "":
                cut = limit          # one huge word: hard cut
                break
            if index > limit // 2:   # never take a tiny first piece
                cut = index + len(separator)
                break
        piece = remaining[:cut].rstrip()
        if piece:
            chunks.append(piece)
        remaining = remaining[cut:].lstrip("\n")
    if remaining.strip():
        chunks.append(remaining.strip())
    return chunks


# ---------------------------------------------------------------------------
# 6. Small helpers
# ---------------------------------------------------------------------------

async def keep_typing(bot, chat_id: int, stop: asyncio.Event) -> None:
    """Show 'typing...' until the answer is ready."""
    while not stop.is_set():
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=4.5)
        except asyncio.TimeoutError:
            continue


def is_for_me(update: Update, bot) -> bool:
    """In groups: answer only when mentioned or when replying to the bot."""
    message = update.effective_message
    chat = update.effective_chat
    if message is None or chat is None:
        return False
    if chat.type == "private":
        return True
    text = message.text or ""
    if bot.username and ("@" + bot.username.lower()) in text.lower():
        return True
    reply = message.reply_to_message
    return bool(reply and reply.from_user and reply.from_user.id == bot.id)


def strip_mention(text: str, bot) -> str:
    if not bot.username:
        return text
    return re.sub(r"@" + re.escape(bot.username), "", text, flags=re.IGNORECASE).strip()


# ---------------------------------------------------------------------------
# 7. Commands
# ---------------------------------------------------------------------------

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(texts()["start"])


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(texts()["help"])


async def cmd_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    removed = clear_history(chat_id)
    await update.effective_message.reply_text(
        texts()["cleared"] if removed else texts()["nothing_to_clear"]
    )


async def cmd_test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/test - one tiny request, then a full report."""
    message = update.effective_message
    await message.reply_text(texts()["test_running"])

    started = time.perf_counter()
    try:
        reply = await ask_ai(
            [
                {"role": "system", "content": "You are a connection test."},
                {"role": "user", "content": "Reply with the single word: OK"},
            ],
            max_tokens=8,
        )
        elapsed = int((time.perf_counter() - started) * 1000)
        lines = [
            texts()["test_ok"],
            "",
            "Connection: success",
            "Latency: " + str(elapsed) + " ms",
            "Model: " + AI_MODEL,
            "Base URL: " + AI_BASE_URL,
            "Reply: " + reply[:80],
        ]
    except AIError as exc:
        elapsed = int((time.perf_counter() - started) * 1000)
        lines = [
            texts()["test_fail"],
            "",
            "Connection: failed",
            "Latency: " + str(elapsed) + " ms",
            "Model: " + AI_MODEL,
            "Base URL: " + AI_BASE_URL,
            "Reason: " + exc.title,
        ]
        if exc.detail:
            lines.append(exc.detail)
    except Exception as exc:  # never crash on a diagnostic
        lines = [
            texts()["test_fail"],
            "",
            "Connection: failed",
            "Reason: " + type(exc).__name__ + ": " + str(exc)[:200],
        ]

    await message.reply_text("\n".join(lines))


# ---------------------------------------------------------------------------
# 8. Normal messages
# ---------------------------------------------------------------------------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    chat = update.effective_chat
    bot = context.bot

    if message is None or chat is None or not message.text:
        return
    if not is_for_me(update, bot):
        return

    user_text = strip_mention(message.text, bot)
    if not user_text:
        return

    chat_id = chat.id
    messages = [{"role": "system", "content": build_system_prompt()}]
    messages += get_history(chat_id)
    messages.append({"role": "user", "content": user_text})

    stop = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(bot, chat_id, stop))

    try:
        answer = await ask_ai(messages)
    except AIError as exc:
        stop.set()
        typing_task.cancel()
        text = "⚠️ " + exc.title
        if exc.detail:
            text += "\n" + exc.detail
        await message.reply_text(text)
        return
    except Exception as exc:
        stop.set()
        typing_task.cancel()
        log.exception("unexpected failure")
        await message.reply_text("⚠️ " + texts()["typing_fail"] + "\n" + type(exc).__name__)
        return

    stop.set()
    typing_task.cancel()

    remember(chat_id, "user", user_text)
    remember(chat_id, "assistant", answer)

    for chunk in split_text(answer):
        try:
            await message.reply_text(chunk)
        except Exception:
            log.exception("could not send a message chunk")
            break


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("handler error: %s", context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ " + texts()["typing_fail"]
            )
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 9. Command menu inside Telegram
# ---------------------------------------------------------------------------

AR_COMMANDS = [
    BotCommand("start", "رسالة الترحيب"),
    BotCommand("test", "فحص الاتصال بمزود الذكاء الاصطناعي"),
    BotCommand("clear", "حذف المحادثة والبدء من جديد"),
    BotCommand("help", "كل الأوامر"),
]

EN_COMMANDS = [
    BotCommand("start", "Welcome message"),
    BotCommand("test", "Check the AI provider connection"),
    BotCommand("clear", "Delete this conversation"),
    BotCommand("help", "All commands"),
]


async def post_init(app: Application) -> None:
    try:
        await app.bot.set_my_commands(AR_COMMANDS, language_code="ar")
        await app.bot.set_my_commands(EN_COMMANDS)
    except Exception as exc:
        log.warning("could not set the command menu: %s", exc)


# ---------------------------------------------------------------------------
# 10. Health check page (keeps Render's free web service happy)
# ---------------------------------------------------------------------------

def start_health_server() -> None:
    port_value = os.environ.get("PORT", "").strip()
    if not port_value.isdigit():
        return
    port = int(port_value)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b"Zaka AI bot is running"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):  # noqa: N802
            self.do_GET()

        def log_message(self, *args):  # keep the log quiet
            pass

    server = HTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("health check listening on port %s", port)



def validate_telegram_token() -> str:
    """Ask Telegram who this token belongs to, before starting the bot.

    Doing this ourselves keeps a rejected token from printing a stack trace in
    the host's log; the user gets one readable line instead.
    """
    url = "https://api.telegram.org/bot" + TELEGRAM_BOT_TOKEN + "/getMe"
    try:
        response = httpx.get(url, timeout=20.0)
    except httpx.HTTPError as exc:
        print("\n[START ERROR] No connection to Telegram: " + str(exc)[:200], file=sys.stderr)
        print("  Check the service's internet, then restart it.", file=sys.stderr)
        print("  | ما في اتصال بتيليجرام. جرّب تعيد تشغيل الخدمة.", file=sys.stderr)
        sys.exit(1)

    if response.status_code == 401:
        print("\n[START ERROR] Telegram refused the token (401).", file=sys.stderr)
        print("  Copy TELEGRAM_BOT_TOKEN again from @BotFather, exactly as it is,", file=sys.stderr)
        print("  with no space and no extra word before or after it.", file=sys.stderr)
        print("  | التوكن مرفوض. انسخه مرة تانية من @BotFather بدون أي زيادة.", file=sys.stderr)
        sys.exit(1)

    if response.status_code != 200:
        print("\n[START ERROR] Telegram answered HTTP " + str(response.status_code) + ".", file=sys.stderr)
        print("  " + response.text[:200], file=sys.stderr)
        sys.exit(1)

    try:
        return response.json()["result"]["username"]
    except Exception:
        print("\n[START ERROR] Telegram's answer was not readable.", file=sys.stderr)
        sys.exit(1)


# ---------------------------------------------------------------------------
# 11. Start
# ---------------------------------------------------------------------------

def main() -> None:
    check_config()
    start_health_server()
    username = validate_telegram_token()

    print("[OK] Zaka AI bot starting", flush=True)
    print("     bot      : @" + username, flush=True)
    print("     model    : " + AI_MODEL, flush=True)
    print("     base URL : " + AI_BASE_URL, flush=True)
    print("     language : " + REPLY_LANGUAGE, flush=True)
    print("     memory   : " + str(MAX_HISTORY) + " messages per chat", flush=True)
    print("     token    : accepted (hidden)", flush=True)

    app = (
        ApplicationBuilder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("test", cmd_test))
    app.add_handler(CommandHandler("clear", cmd_clear))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_error_handler(on_error)

    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
    except Exception as exc:
        name = type(exc).__name__
        text = str(exc)
        print("\n[START ERROR] The bot stopped: " + name, file=sys.stderr)
        if "InvalidToken" in name or "Unauthorized" in text:
            print(
                "  The token was refused by Telegram. Copy TELEGRAM_BOT_TOKEN again "
                "from @BotFather, exactly as it is.",
                file=sys.stderr,
            )
            print("  | التوكن مرفوض من تيليجرام. انسخه مرة تانية من @BotFather.", file=sys.stderr)
        elif "Conflict" in name or "terminated by other" in text.lower():
            print(
                "  Another copy of the bot is running with the same token. "
                "Stop the other one (a second service, or a test run on your phone).",
                file=sys.stderr,
            )
            print("  | في نسخة تانية من البوت شغالة بنفس التوكن. وقّفها.", file=sys.stderr)
        else:
            print("  " + text[:400], file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
