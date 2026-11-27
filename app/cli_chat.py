"""Try the assistant in a terminal with the REAL model, a throwaway database and a fake calendar. No Telegram, no Notion,
no Calendar, no client contact. Useful for tuning the short, one-question style before going live.

  set ANTHROPIC_API_KEY=... & set ANTHROPIC_MODEL=... & python -m app.cli_chat
Type messages as the owner. Ctrl+C to quit. Sample clients are fictional.
"""
import os
import tempfile
import time
from datetime import datetime

from app import config
from app.ai import AnthropicLLM
from app.calendar_client import FakeCalendar
from app.conversation import Deps, handle_incoming
from app.db import Store
from app.rules import load_rules
from app.scheduler import ClientSpec

SAMPLE = [ClientSpec("client_a", name="Client A (sample)", allowed_days=(1, 2), duration_range=(150, 180)),
          ClientSpec("client_c", name="Client C (sample)", duration_range=(120, 150)),
          ClientSpec("client_b", name="Client B (sample)", needs_observation=True)]


def main():
    store = Store(os.path.join(tempfile.mkdtemp(), "cli.db"))
    llm = AnthropicLLM(config.require("ANTHROPIC_API_KEY"), config.require("ANTHROPIC_MODEL"))
    deps = Deps(store, llm, FakeCalendar(), lambda: SAMPLE, load_rules(), config.TZ)
    n = 0
    while True:
        text = input("Owner> ")
        n += 1
        handle_incoming(deps, "cli", "owner", str(n), text)
        for row in store.pending_outbound():
            print("Assistant>", row["text"])
            store.mark_sent(row["id"], f"cli-{row['id']}")


if __name__ == "__main__":
    main()
