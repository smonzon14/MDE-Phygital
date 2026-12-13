#!/bin/bash
# One-time setup for MDE Capture on a Mac. Safe to re-run (e.g. after pulling changes).
#   1. Python environment for the recorder (.venv): mat, heart rate, and the iPhones
#      (WebRTC, Bonjour, Keychain; no Qt)
#   2. CineRemote source, pinned: the recorder imports its phone-session code as a library
#   3. Wi-Fi clip transfer environment (.venv-ios: pymobiledevice3, kept apart from the recorder's)
#   4. 3D pose environment (.venv-pose: MediaPipe, OpenCV) and the pose models (models/, ~40 MB download)
#   5. capture.local.sh for this machine's settings
#
#   ./setup.sh --cineremote-app     also sets up CineRemote's own window with the one-button patch,
#                                   the alternative to the dashboard (see README.md)
#   ./setup.sh --no-wifi-transfer   skips step 3 (clips are then copied from the phones by hand)
#   ./setup.sh --no-pose            skips step 4 (no 2D pose / calibration / 3D skeleton)
set -e
cd "$(dirname "$0")"
CINE_URL=https://github.com/jimmyvegas29/cineremote.git
CINE_REF=a7a9747   # CineRemote 1.1.11

WITH_APP=0
WITH_IOS=1
WITH_POSE=1
for arg in "$@"; do
  case "$arg" in
    --cineremote-app) WITH_APP=1 ;;
    --no-wifi-transfer) WITH_IOS=0 ;;
    --no-pose) WITH_POSE=0 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

PY=$(command -v python3.13 || command -v python3.12 || command -v python3.14 || command -v python3 || true)
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then
  echo "Needs Python 3.12 or newer. Install it with: brew install python" >&2
  exit 1
fi
echo "Using $("$PY" --version) at $PY"

echo "1/5 recorder environment (a few minutes the first time: WebRTC and video decoding for the phones)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv
.venv/bin/pip install -q -r requirements.txt

echo "2/5 CineRemote source (the phone-session code the recorder uses)"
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

if [ "$WITH_IOS" -eq 1 ]; then
  echo "3/5 Wi-Fi clip transfer environment (.venv-ios; a few minutes the first time)"
  [ -x .venv-ios/bin/python ] || "$PY" -m venv .venv-ios
  .venv-ios/bin/pip install -q -r requirements-ios.txt
  .venv-ios/bin/python -c 'import pymobiledevice3' \
    || { echo "pymobiledevice3 does not import in .venv-ios; see the error above." >&2; exit 1; }
else
  echo "3/5 Wi-Fi clip transfer: skipped (--no-wifi-transfer)"
fi

if [ "$WITH_POSE" -eq 1 ]; then
  echo "4/5 3D pose environment (.venv-pose: MediaPipe, OpenCV; a few minutes the first time)"
  [ -x .venv-pose/bin/python ] || "$PY" -m venv .venv-pose
  .venv-pose/bin/pip install -q -r requirements-pose.txt
  .venv-pose/bin/python -c 'import mediapipe, cv2' \
    || { echo "MediaPipe / OpenCV do not import in .venv-pose; see the error above." >&2; exit 1; }
  mkdir -p models
  for M in full heavy; do
    F="models/pose_landmarker_$M.task"
    if [ ! -s "$F" ]; then
      echo "    downloading $F"
      curl -fsSL --retry 2 -o "$F.part" \
        "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_$M/float16/latest/pose_landmarker_$M.task" \
        && mv "$F.part" "$F" || { rm -f "$F.part"; echo "Could not download $F" >&2; exit 1; }
    fi
  done
else
  echo "4/5 3D pose: skipped (--no-pose)"
fi

echo "5/5 local settings"
[ -f capture.local.sh ] || cp capture.local.example.sh capture.local.sh

if [ "$WITH_APP" -eq 1 ]; then
  echo "+ CineRemote's own window (PySide6) with the one-button patch"
  [ -x cineremote_onebutton_source/venv/bin/python ] || "$PY" -m venv cineremote_onebutton_source/venv
  cineremote_onebutton_source/venv/bin/pip install -q -r cineremote_onebutton_source/requirements.txt
  .venv/bin/python patch_cineremote_onebutton.py --cineremote-root cineremote_onebutton_source --ensure
fi

echo
echo "Done. Put your heart-rate strap's name in capture.local.sh (optional), then double-click 'MDE Capture.app'."
