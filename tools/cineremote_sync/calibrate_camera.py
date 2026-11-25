#!/usr/bin/env python3
"""Lens calibration for one phone (optional: pose_worker.py otherwise estimates the focal length itself from the
tags and the person). Runs in .venv-pose.

  1. Print the board:      .venv-pose/bin/python calibrate_camera.py board
     -> calibration/charuco_board.pdf (US Letter, print at 100% / "actual size") and charuco_board.png (300 dpi).
     Check with a ruler that a square measures 30 mm; if not, pass the measured size with --square-mm below.
  2. Film it with the phone, in the SAME mode as the takes (Blackmagic Camera, same lens, zoom, resolution,
     orientation and stabilisation): 20-40 s, moving the board slowly through the whole picture, tilted various
     ways, near and far. Copy the clip to the Mac.
  3. Calibrate:            .venv-pose/bin/python calibrate_camera.py clip <clip.mov> --name "<phone name>"
     <phone name> is the phone's name on the dashboard (take.json cameras.<slot>.device.name). Writes
     calibration/<safe name>.json, which pose_worker.py then uses for clips of that phone with the same frame size.

calibration/<safe name>.json fields: format "mde-camera-calibration", version 1, device_name, width, height (the
upright frame the numbers are for), fx, fy, cx, cy (px), dist [k1, k2, p1, p2, k3] (OpenCV model), rms_px,
frames_used, board {kind, squares, square_mm, marker_mm, dictionary}, lens (from the clip), source_clip (file
name), created_at.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import posekit as pk  # noqa: E402

SQUARES = (7, 5)          # columns x rows: 210 x 150 mm at 30 mm, fits Letter and A4
SQUARE_MM, MARKER_MM = 30.0, 22.0
DICT = 'DICT_5X5_100'     # not the room tags' family, so the two never get confused
DPI = 300


def board(square_mm=SQUARE_MM, marker_mm=MARKER_MM):
    import cv2
    d = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, DICT))
    return cv2.aruco.CharucoBoard(SQUARES, square_mm / 1000, marker_mm / 1000, d)


def make_board(out_dir):
    import cv2
    from PIL import Image
    out_dir.mkdir(parents=True, exist_ok=True)
    px_per_mm = DPI / 25.4
    w, h = (round(SQUARES[0] * SQUARE_MM * px_per_mm), round(SQUARES[1] * SQUARE_MM * px_per_mm))
    img = board().generateImage((w, h), marginSize=0, borderBits=1)
    png = out_dir / 'charuco_board.png'
    Image.fromarray(img).save(png, dpi=(DPI, DPI))
    page = np.full((round(11 * DPI), round(8.5 * DPI)), 255, np.uint8)       # US Letter, portrait
    rot = np.ascontiguousarray(np.rot90(img))                                 # long side along the page
    y0, x0 = (page.shape[0] - rot.shape[0]) // 2, (page.shape[1] - rot.shape[1]) // 2
    page[y0:y0 + rot.shape[0], x0:x0 + rot.shape[1]] = rot
    cv2.putText(page, f'ChArUco {SQUARES[0]}x{SQUARES[1]}, squares {SQUARE_MM:g} mm, markers {MARKER_MM:g} mm, {DICT}',
                (x0, y0 - 60), cv2.FONT_HERSHEY_SIMPLEX, 1.3, 0, 3)
    cv2.putText(page, 'Print at 100% (actual size). Check: one square = 30 mm. Keep it flat (tape it to a board).',
                (x0, y0 + rot.shape[0] + 90), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 0, 3)
    pdf = out_dir / 'charuco_board.pdf'
    Image.fromarray(page).save(pdf, 'PDF', resolution=DPI)
    return png, pdf


def calibrate_clip(clip, name, out_dir, every_s=0.4, square_mm=SQUARE_MM, rotation='coded'):
    import cv2
    b = board(square_mm, square_mm * MARKER_MM / SQUARE_MM)
    det = cv2.aruco.CharucoDetector(b)
    cap = cv2.VideoCapture(str(clip))
    cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    step = max(1, int(round(fps * every_s)))
    rot = 0 if rotation == 'coded' else int(rotation) % 360
    objs, imgs, n, size = [], [], 0, None
    while True:
        ok = cap.grab()
        if not ok:
            break
        if n % step == 0:
            ok, bgr = cap.retrieve()
            if rot:
                bgr = pk.rotate_image(bgr, rot)
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            size = gray.shape[::-1]
            cc, ci, _, _ = det.detectBoard(gray)
            if ci is not None and len(ci) >= 8:
                o, i = b.matchImagePoints(cc, ci)
                if o is not None and len(o) >= 8:
                    objs.append(o.astype(np.float32))
                    imgs.append(i.astype(np.float32))
        n += 1
    cap.release()
    if len(objs) < 12:
        raise SystemExit(f'only {len(objs)} usable views of the board (need 12+): film it larger, sharper, from more angles')
    rms, K, dist, _, _ = cv2.calibrateCamera(objs, imgs, size, None, None, flags=cv2.CALIB_FIX_K3)
    out = {'format': 'mde-camera-calibration', 'version': 1, 'device_name': name, 'width': int(size[0]),
           'height': int(size[1]), 'fx': float(K[0, 0]), 'fy': float(K[1, 1]), 'cx': float(K[0, 2]),
           'cy': float(K[1, 2]), 'dist': [float(x) for x in np.ravel(dist)[:5]], 'rms_px': round(float(rms), 3),
           'frames_used': len(objs),
           'board': {'kind': 'charuco', 'squares': list(SQUARES), 'square_mm': square_mm,
                     'marker_mm': square_mm * MARKER_MM / SQUARE_MM, 'dictionary': DICT},
           'source_clip': Path(clip).name, 'created_at': datetime.now().astimezone().isoformat(timespec='seconds')}
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f'{pk.safe_name(name)}.json'
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(out, indent=1) + '\n')
    tmp.replace(path)
    return path, out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    pb = sub.add_parser('board', help='write the printable board (PDF + PNG)')
    pb.add_argument('--out', type=Path, default=HERE / 'calibration')
    pc = sub.add_parser('clip', help='calibrate from a clip of the board')
    pc.add_argument('clip', type=Path)
    pc.add_argument('--name', required=True, help="the phone's name on the dashboard")
    pc.add_argument('--out', type=Path, default=HERE / 'calibration')
    pc.add_argument('--square-mm', type=float, default=SQUARE_MM, help='measured square size of the printed board')
    pc.add_argument('--every', type=float, default=0.4, help='seconds between frames used')
    pc.add_argument('--rotation', default='coded', help="'coded' (as pose_worker.py) or 0/90/180/270")
    args = ap.parse_args(argv)
    if args.cmd == 'board':
        png, pdf = make_board(args.out)
        print(f'wrote {pdf} and {png}')
    else:
        path, out = calibrate_clip(args.clip, args.name, args.out, args.every, args.square_mm, args.rotation)
        print(f"wrote {path}: fx {out['fx']:.1f} fy {out['fy']:.1f} cx {out['cx']:.1f} cy {out['cy']:.1f} "
              f"rms {out['rms_px']} px from {out['frames_used']} views")
    return 0


if __name__ == '__main__':
    sys.exit(main())
