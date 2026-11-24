#!/bin/bash
# One-time setup for MDE Capture on a Mac. Safe to re-run (e.g. after pulling changes).
#   1. Python environment for the recorder (.venv): mat, heart rate, and the iPhones
#      (WebRTC, Bonjour, Keychain; no Qt)
#   2. CineRemote source, pinned: the recorder imports its phone-session code as a library
#   3. capture.local.sh for this machine's settings
#
#   ./setup.sh --cineremote-app   also sets up CineRemote's own window with the one-button patch,
#                                 the alternative to the dashboard (see README.md)
set -e
cd "$(dirname "$0")"
CINE_URL=https://github.com/jimmyvegas29/cineremote.git
CINE_REF=a7a9747   # CineRemote 1.1.11

WITH_APP=0
for arg in "$@"; do
  case "$arg" in
    --cineremote-app) WITH_APP=1 ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

PY=$(command -v python3.13 || command -v python3.12 || command -v python3.14 || command -v python3 || true)
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "Needs Python 3.12 or newer. Install it with: brew install python" >&2
  exit 1
fi
echo "Using $("$PY" --version) at $PY"

echo "1/3 recorder environment (a few minutes the first time: WebRTC and video decoding for the phones)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/pip install -q -r requirements.txt

echo "2/3 CineRemote source (the phone-session code the recorder uses)"
if [ ! -d cineremote_onebutton_source/.git ]; then
  git clone -q "$CINE_URL" cineremote_onebutton_source
  git -C cineremote_onebutton_source checkout -q "$CINE_REF"
fi
HEAD=$(git -C cineremote_onebutton_source rev-parse --short=7 HEAD)
if [ "$HEAD" != "$CINE_REF" ]; then
  echo "WARNING: cineremote_onebutton_source is at $HEAD, not $CINE_REF (CineRemote 1.1.11), which the recorder was tested with."
fi
.venv/bin/python -c 'import sys; sys.path.insert(0, "cineremote_onebutton_source"); from cineremote import session' \
  || { echo "CineRemote's session code does not import with .venv; see the error above." >&2; exit 1; }

echo "3/3 local settings"
[ -f capture.local.sh ] || cp capture.local.example.sh capture.local.sh

if [ "$WITH_APP" -eq 1 ]; then
  echo "+ CineRemote's own window (PySide6) with the one-button patch"
  [ -x cineremote_onebutton_source/venv/bin/python ] || "$PY" -m venv cineremote_onebutton_source/venv
  cineremote_onebutton_source/venv/bin/pip install -q -r cineremote_onebutton_source/requirements.txt
  .venv/bin/python patch_cineremote_onebutton.py --cineremote-root cineremote_onebutton_source --ensure
fi

echo
echo "Done. Put your heart-rate strap's name in capture.local.sh (optional), then double-click 'MDE Capture.app'."
