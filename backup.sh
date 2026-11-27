#!/usr/bin/env bash
# Nightly SQLite backup to the NAS mount (cron or n8n). Uses SQLite's online backup API; safe while running.
set -euo pipefail
docker exec booking-assistant python -m app.backup backup /data/assistant.db /data/backups
docker exec booking-assistant python -m app.backup prune /data/backups 14
# copy the newest backup to the NAS (adjust the mount path once confirmed)
latest=$(ls -1t /opt/booking-assistant/data/backups/assistant-*.db | head -1)
cp "$latest" /mnt/nas/assistant-backups/
