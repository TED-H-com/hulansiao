#!/usr/bin/env bash
# Build the image, start the web app in it, then run scripts/smoke.py against it.
# Usage: scripts/docker_smoke.sh [deck.pptx]   (default: a generated fixture deck)
# Env:   HULANSIAO_SMOKE_IMAGE (default hulansiao:smoke), HULANSIAO_SMOKE_PORT (default 18790)
set -euo pipefail
cd "$(dirname "$0")/.."
image=${HULANSIAO_SMOKE_IMAGE:-hulansiao:smoke}
port=${HULANSIAO_SMOKE_PORT:-18790}
work=$(mktemp -d)
cid=""
cleanup() {
  if [ -n "$cid" ]; then
    docker logs "$cid" >"$work/container.log" 2>&1 || true
    docker stop --time 15 "$cid" >/dev/null || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT

deck=${1:-}
if [ -z "$deck" ]; then
  deck="$work/fixture_deck.pptx"
  uv run --frozen python - "$deck" <<'PY'
import sys
sys.path.insert(0, "tests")
from hulansiao_testkit.decks import build_deck, numbered
with open(sys.argv[1], "wb") as out:
    out.write(build_deck(numbered(20, skip=range(16, 20)), title="Fixture bakery deck"))
PY
fi

docker build --quiet --tag "$image" . >/dev/null
cid=$(docker run --detach --rm --publish "127.0.0.1:${port}:8790" "$image")
for _ in $(seq 1 60); do
  if python3 -c "import urllib.request as r; r.build_opener(r.ProxyHandler({})).open('http://127.0.0.1:${port}/api/health', timeout=2)" 2>/dev/null; then
    break
  fi
  sleep 1
done
python3 scripts/smoke.py "http://127.0.0.1:${port}" "$deck" --expect-band HYPE
docker exec "$cid" hulansiao --version
status=starting
for _ in $(seq 1 30); do
  status=$(docker inspect --format '{{.State.Health.Status}}' "$cid")
  [ "$status" = starting ] || break
  sleep 1
done
echo "container health: $status"
[ "$status" = healthy ]
