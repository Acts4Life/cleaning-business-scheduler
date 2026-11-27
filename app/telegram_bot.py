"""Telegram interface (pyTelegramBotAPI).

Every update is persisted FIRST by conversation.handle_incoming, then the outbox is delivered. Only allowlisted
Telegram ids get any response (everyone else is ignored silently). No commands are required to continue, pause,
correct or switch topics: everything is natural language handled by the model + tools.
"""
import logging
import threading
import time

from app import outbox
from app.conversation import handle_incoming, recover_pending

log = logging.getLogger("assistant.telegram")


def build_bot(token, allowed_ids, deps):
    import telebot
    bot = telebot.TeleBot(token, threaded=True)

    def send(chat_id, text):
        return str(bot.send_message(chat_id, text).message_id)

    def allowed(m):
        return str(m.from_user.id) in allowed_ids

    @bot.message_handler(content_types=["text"])
    def on_text(m):
        if not allowed(m):
            return
        try:
            handle_incoming(deps, str(m.chat.id), str(m.from_user.id), str(m.message_id), m.text,
                            reply_to=str(m.reply_to_message.message_id) if m.reply_to_message else None)
        except Exception:
            log.exception("turn failed; message stays queued for retry")
        outbox.deliver_pending(deps.store, send)

    @bot.message_handler(content_types=["voice", "audio"])
    def on_voice(m):
        if allowed(m):
            bot.reply_to(m, "Voice notes are coming later. Can you type it for now?")

    return bot, send


def start_sender_loop(store, send, interval=5):
    """Retries undelivered replies (e.g. after a Telegram outage or restart)."""
    def loop():
        while True:
            try:
                outbox.deliver_pending(store, send)
            except Exception:
                log.exception("sender loop error")
            time.sleep(interval)
    threading.Thread(target=loop, daemon=True, name="assistant-sender").start()


def run(token, allowed_ids, deps):
    bot, send = build_bot(token, allowed_ids, deps)
    recover_pending(deps)
    start_sender_loop(deps.store, send)
    bot.infinity_polling(skip_pending=False, timeout=30)
