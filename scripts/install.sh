#!/bin/sh
# Install hulansiao for the current user with uv; optionally run the web app as a
# systemd --user service bound to 127.0.0.1.
#
#   sh install.sh                        install release v0.1.0 from GitHub as a uv tool
#   sh install.sh --ref main             install another tag or branch
#   sh install.sh --wheel FILE_OR_URL    install a wheel, e.g. a GitHub release asset
#   sh install.sh --extras ocr,browser   add optional features (browser also fetches Chromium)
#   sh install.sh --service [--port N]   also install, start and health-check the service
#   sh install.sh --uninstall            stop and remove the service, then the tool
#   sh install.sh --dry-run ...          print what would run, change nothing
set -eu

REPO_URL="https://github.com/TED-H-com/hulansiao"
REF="v0.1.0"
WHEEL=""
EXTRAS=""
SERVICE=0
PORT=8790
UNINSTALL=0
DRY_RUN=0
UNIT_NAME="hulansiao.service"

say() { printf '%s\n' "$*"; }
die() { printf 'install.sh: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Usage: sh install.sh [options]

  --ref REF              tag or branch to install from GitHub (default: v0.1.0)
  --wheel FILE_OR_URL    install this wheel instead, e.g. a GitHub release asset
  --extras LIST          optional features: ocr, browser (browser also fetches Chromium)
  --service              also install, start and health-check a systemd --user service
  --port N               service port on 127.0.0.1 (default: 8790)
  --uninstall            stop and remove the service, then the tool
  --dry-run              print what would run and change nothing
USAGE
  exit "${1:-0}"
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) [ $# -ge 2 ] || die "--ref needs a value"; REF=$2; shift 2 ;;
    --wheel) [ $# -ge 2 ] || die "--wheel needs a value"; WHEEL=$2; shift 2 ;;
    --extras) [ $# -ge 2 ] || die "--extras needs a value"; EXTRAS=$2; shift 2 ;;
    --service) SERVICE=1; shift ;;
    --port) [ $# -ge 2 ] || die "--port needs a value"; PORT=$2; shift 2 ;;
    --uninstall) UNINSTALL=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage 0 ;;
    *) say "unknown option: $1" >&2; usage 2 ;;
  esac
done

case "$PORT" in
  ''|*[!0-9]*) die "--port must be a number between 1 and 65535" ;;
esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "--port must be a number between 1 and 65535"
case "$EXTRAS" in
  *[!a-z,]*) die "--extras takes a comma-separated list such as ocr,browser" ;;
esac

run() {
  say "+ $*"
  if [ "$DRY_RUN" -eq 0 ]; then
    "$@"
  fi
}

command -v uv >/dev/null 2>&1 || die "uv is required: https://docs.astral.sh/uv/getting-started/installation/"

UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_PATH="$UNIT_DIR/$UNIT_NAME"

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -f "$UNIT_PATH" ]; then
    run systemctl --user disable --now "$UNIT_NAME"
    run rm -f "$UNIT_PATH"
    run systemctl --user daemon-reload
  fi
  run uv tool uninstall hulansiao
  say "hulansiao removed. Audit history in ${HULANSIAO_HOME:-$HOME/.local/share/hulansiao} was kept."
  exit 0
fi

if [ -n "$WHEEL" ]; then
  case "$WHEEL" in
    http://*|https://*) SOURCE="$WHEEL" ;;
    *)
      [ -f "$WHEEL" ] || die "wheel not found: $WHEEL"
      WHEEL_DIR=$(cd "$(dirname "$WHEEL")" && pwd)
      SOURCE="file://$WHEEL_DIR/$(basename "$WHEEL")"
      ;;
  esac
else
  SOURCE="git+$REPO_URL@$REF"
fi
SPEC="hulansiao${EXTRAS:+[$EXTRAS]} @ $SOURCE"

run uv tool install --force --python 3.12 "$SPEC"

BIN_DIR=$(uv tool dir --bin)
TOOL_PY="$(uv tool dir)/hulansiao/bin/python"
HULANSIAO="$BIN_DIR/hulansiao"

if [ "$DRY_RUN" -eq 0 ]; then
  "$HULANSIAO" --version
fi

case ",$EXTRAS," in
  *,browser,*) run "$TOOL_PY" -m playwright install chromium ;;
esac

if [ "$SERVICE" -eq 1 ]; then
  command -v systemctl >/dev/null 2>&1 || die "--service needs systemd (systemctl not found)"
  UNIT=$(cat <<UNIT
[Unit]
Description=hulansiao local web app on 127.0.0.1:$PORT
Documentation=$REPO_URL

[Service]
Type=simple
ExecStart=$HULANSIAO serve --host 127.0.0.1 --port $PORT
Environment=ORT_DISABLE_TELEMETRY=1 PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=3
TimeoutStopSec=20
NoNewPrivileges=yes

[Install]
WantedBy=default.target
UNIT
)
  say "+ write $UNIT_PATH"
  if [ "$DRY_RUN" -eq 1 ]; then
    say "$UNIT"
  else
    mkdir -p "$UNIT_DIR"
    printf '%s\n' "$UNIT" >"$UNIT_PATH"
  fi
  run systemctl --user daemon-reload
  run systemctl --user enable "$UNIT_NAME"
  run systemctl --user restart "$UNIT_NAME"
  if [ "$DRY_RUN" -eq 0 ]; then
    URL="http://127.0.0.1:$PORT/api/health"
    tries=0
    until "$TOOL_PY" -c "import sys, urllib.request as r; r.build_opener(r.ProxyHandler({})).open(sys.argv[1], timeout=2)" "$URL" 2>/dev/null; do
      tries=$((tries + 1))
      if [ "$tries" -ge 30 ]; then
        systemctl --user --no-pager status "$UNIT_NAME" >&2 || true
        die "the service did not answer $URL within 30 s"
      fi
      sleep 1
    done
    say "hulansiao is running: http://127.0.0.1:$PORT/  (systemctl --user status $UNIT_NAME)"
  fi
fi

case ":$PATH:" in
  *":$BIN_DIR:"*) ;;
  *) say "Add $BIN_DIR to PATH to run hulansiao directly (or run: uv tool update-shell)." ;;
esac
say "Done. Try: hulansiao check --help"
