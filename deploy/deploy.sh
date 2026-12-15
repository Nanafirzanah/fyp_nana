#!/usr/bin/env bash
# Run ON the EC2 instance by the pipeline (deploy/README.md, section 6): pull the backend
# image that GitHub already built and tested, restart, and go back to the previous image if
# the new one does not become healthy.
set -euo pipefail
cd "$(dirname "$0")"

IMAGE=ghcr.io/nanafirzanah/fyp_nana-backend

# Remember the image that is running now, so there is something to go back to.
PREV=$(docker compose images -q backend 2>/dev/null | head -n 1 || true)
if [ -n "$PREV" ]; then
  docker tag "$PREV" "$IMAGE:previous"
fi

docker compose pull backend
docker compose build clamav   # cached, a no-op unless clamav/ changed
docker compose up -d

healthy() {
  for _ in $(seq 1 30); do
    if curl -fsS http://localhost:8000/health >/dev/null 2>&1; then return 0; fi
    sleep 4
  done
  return 1
}

if healthy; then
  echo "deployed: backend is healthy"
  docker image prune -f >/dev/null
  exit 0
fi

echo "the new backend did not become healthy"
docker compose logs --tail 40 backend || true
if [ -n "$PREV" ]; then
  echo "going back to the previous image"
  docker tag "$IMAGE:previous" "$IMAGE:latest"
  docker compose up -d --no-build backend
  if healthy; then echo "rolled back: the previous version is running again"; else echo "the rollback is not healthy either"; fi
fi
exit 1
