"""Consistent SQLite backup + restore proof.

  python -m app.backup backup /data/assistant.db /backups          # timestamped copy via SQLite's online backup API
  python -m app.backup verify /backups/assistant-<stamp>.db          # integrity_check + row counts
  python -m app.backup prune /backups 14                        # keep the newest 14

The backup API is safe while the assistant is running (unlike copying the file). Prove a restore at least once before go-live:
`verify` a backup, copy it to a scratch path, point APP_DB_PATH at it, and start the assistant.
"""
import glob
import os
import sqlite3
import sys
from datetime import datetime, timezone


def backup(db_path, dest_dir):
    os.makedirs(dest_dir, exist_ok=True)
    out = os.path.join(dest_dir, f"assistant-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.db")
    src, dst = sqlite3.connect(db_path), sqlite3.connect(out)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return out


def verify(path):
    c = sqlite3.connect(path)
    try:
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("messages", "plans", "facts", "outbox", "write_intents")}
    finally:
        c.close()
    return ok, counts


def prune(dest_dir, keep):
    files = sorted(glob.glob(os.path.join(dest_dir, "assistant-*.db")))
    for f in files[:-keep] if keep > 0 else files:
        os.remove(f)
    return len(files[-keep:]) if keep > 0 else 0


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "backup":
        print(backup(sys.argv[2], sys.argv[3]))
    elif cmd == "verify":
        print(verify(sys.argv[2]))
    elif cmd == "prune":
        print(prune(sys.argv[2], int(sys.argv[3])))
