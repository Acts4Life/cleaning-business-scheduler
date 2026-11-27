#!/usr/bin/env bash
# Build and (re)create the assistant container on app-server. Run from the app folder on the host.
# Always RECREATE (stop/rm/run); `docker restart` does NOT re-read --env-file.
set -euo pipefail
docker build -t booking-assistant:latest .
docker stop booking-assistant 2>/dev/null || true
docker rm booking-assistant 2>/dev/null || true
docker run -d --name booking-assistant --restart unless-stopped \
  --network app-net -p 8095:8095 \
  -v /opt/booking-assistant/data:/data \
  -v /opt/booking-assistant/config/notion_map.json:/srv/app/notion_map.json:ro \
  -v /opt/booking-assistant/config/rules.json:/srv/app/rules.json:ro \
  -v /opt/booking-assistant/config/google-sa.json:/run/secrets/google-sa.json:ro \
  --env-file /opt/booking-assistant/config/app.env \
  booking-assistant:latest
docker ps --filter name=booking-assistant
