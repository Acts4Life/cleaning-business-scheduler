"""The ONE send path for everything the assistant says (Telegram today; client texting later plugs in here).

deliver_pending() delivers queued rows and marks them sent only after the provider confirms. A failed send leaves
the row pending (retried) so a question that never arrived is never treated as asked.

draft_client_message(): v1 behavior. The assistant drafts a client text and shows it to the owner, who sends it herself.
The draft is stored (status draft -> copied) so approve-and-send can be added later without redesign.
"""
import logging

log = logging.getLogger("assistant.outbox")


def deliver_pending(store, send, max_attempts=5):
    """send(chat_id, text) -> provider message id (str). Returns count delivered."""
    delivered = 0
    for row in store.pending_outbound():
        try:
            tg_id = send(row["chat_id"], row["text"])
            if not tg_id:
                raise RuntimeError("provider returned no message id")
            store.mark_sent(row["id"], tg_id)
            delivered += 1
        except Exception as e:                      # keep going; this row stays pending
            log.warning("send failed for outbox %s: %s", row["id"], type(e).__name__)
            store.bump_outbound_attempt(row["id"], max_attempts)
    return delivered


def draft_client_message(store, owner_chat_id, client_id, text, placement_id=None):
    """Store the draft and queue a copy-ready message to the owner. The assistant never sends it to the client in v1."""
    draft_id = store.add_draft(client_id, text, placement_id)
    store.queue_outbound(owner_chat_id, f"Draft for the client:\n\n{text}", f"draft:{draft_id}")
    return draft_id
