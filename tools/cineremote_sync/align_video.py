#!/usr/bin/env python3
"""Map each pressure frame of a take to the closest frame of each original iPhone video,
using physical sync markers (a visible tap/press on the mat) identified in all 3 streams.

One marker gives an offset; two or more (start and end of the take) also correct drift.
Markers CSV (see markers_template.csv): pressure_frame_index,camera_a_frame,camera_b_frame

    python align_video.py --take sessions/T0001_20261124_145403 --markers markers.csv

The videos default to the take's camera slots in take.json (<take_id>_camA.mov and
<take_id>_camB.mov in the take folder). Writes aligned_frames.csv into the take folder.
All take streams share one clock (t_ns), so the same mapping applies to HR and env rows. Mat frames are
placed by their sample times (pressure_time.csv, mat_time.py) when the take has them, else by arrival.
Needs ffprobe (ffmpeg) on PATH; no numpy.
"""
import argparse
import bisect
import csv
import json
from pathlib import Path
import subprocess

from load_take import TakeFormatError, pressure_times_ns, read_manifest, read_time_file


def pts(video):
    cmd = ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_frames',
           '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'json', str(video)]
    result = json.loads(subprocess.check_output(cmd))
    ts = [float(f['best_effort_timestamp_time']) for f in result.get('frames', [])
          if f.get('best_effort_timestamp_time') not in (None, 'N/A')]
    if not ts:
        raise RuntimeError(f'No frame presentation timestamps: {video}')
    return ts


def nearest(values, t):
    i = bisect.bisect_left(values, t)
    return min((j for j in (i-1, i) if 0 <= j < len(values)), key=lambda j: abs(values[j]-t))


def interpolate(t, anchors):
    anchors = sorted(anchors)
    if len(anchors) == 1:
        return anchors[0][1] + (t-anchors[0][0])
    if t <= anchors[0][0]:
        a, b = anchors[0], anchors[1]
    elif t >= anchors[-1][0]:
        a, b = anchors[-2], anchors[-1]
    else:
        hi = bisect.bisect_right([x for x, _ in anchors], t)
        a, b = anchors[hi-1], anchors[hi]
    dt = b[0] - a[0]
    if dt == 0:
        raise ValueError('Two markers have the same pressure timestamp')
    return a[1] + (t-a[0]) * (b[1]-a[1]) / dt


def align(times_ns, marks, video_a, video_b):
    """Rows of aligned_frames.csv. times_ns: pressure t_ns per frame; marks: marker dicts;
    video_a / video_b: presentation times (s) of every frame of each video."""
    aa, ab = [], []
    for m in marks:
        pi = int(m['pressure_frame_index'])
        ai, bi = int(m['camera_a_frame']), int(m['camera_b_frame'])
        if not (0 <= pi < len(times_ns)) or not (0 <= ai < len(video_a)) or not (0 <= bi < len(video_b)):
            raise ValueError(f'Invalid marker (frame index out of range): {m}')
        aa.append((times_ns[pi] / 1e9, video_a[ai]))
        ab.append((times_ns[pi] / 1e9, video_b[bi]))
    rows = []
    for index, t_ns in enumerate(times_ns):
        t = t_ns / 1e9
        target_a, target_b = interpolate(t, aa), interpolate(t, ab)
        ia, ib = nearest(video_a, target_a), nearest(video_b, target_b)
        rows.append([index, t_ns, ia, video_a[ia], round(1000*(video_a[ia]-target_a), 3),
                     ib, video_b[ib], round(1000*(video_b[ib]-target_b), 3)])
    return rows


HEADER = ['pressure_frame_index', 't_ns', 'camera_a_frame', 'camera_a_pts_s', 'camera_a_match_error_ms',
          'camera_b_frame', 'camera_b_pts_s', 'camera_b_match_error_ms']


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--take', '--session', dest='take', required=True, type=Path, help='take folder (holds take.json)')
    ap.add_argument('--markers', required=True, type=Path,
                    help='CSV with pressure_frame_index,camera_a_frame,camera_b_frame')
    ap.add_argument('--video-a', type=Path, help="camera A clip (default: the take's camA file)")
    ap.add_argument('--video-b', type=Path, help="camera B clip (default: the take's camB file)")
    ap.add_argument('--out', type=Path, help='output CSV (default: <take>/aligned_frames.csv)')
    args = ap.parse_args()

    try:
        manifest = read_manifest(args.take)
        times = pressure_times_ns(args.take, manifest)
    except TakeFormatError as e:
        ap.error(str(e))
    sample = read_time_file(args.take, len(times))
    time_column, quality = 't_ns', 'arrival times (no pressure_time.csv: run mat_time.py on the take)'
    if sample and all(r[2] is not None for r in sample):
        times = [r[2] for r in sample]
        time_column = 't_sample_ns'
        quality = (manifest.get('mat_time') or {}).get('summary') or 'sample times'
    if not times:
        ap.error('No pressure frames in this take')
    cameras = manifest.get('cameras') or {}
    videos = []
    for given, slot in ((args.video_a, 'camA'), (args.video_b, 'camB')):
        path = given or (args.take / cameras.get(slot, {}).get('file', f'{manifest["take_id"]}_{slot}.mov'))
        if not path.is_file():
            ap.error(f'{slot} video not found: {path} (copy the original clip there or pass --video-{slot[-1].lower()})')
        videos.append(path)
    with args.markers.open(newline='') as f:
        marks = list(csv.DictReader(f))
    if not marks:
        ap.error('At least one event marker is needed; two are recommended')
    try:
        rows = align(times, marks, pts(videos[0]), pts(videos[1]))
    except ValueError as e:
        ap.error(str(e))

    output = args.out or args.take / 'aligned_frames.csv'
    with output.open('w', newline='') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow([time_column if h == 't_ns' else h for h in HEADER])
        w.writerows(rows)
    print(f'Wrote {output} ({len(rows)} pressure frames aligned)')
    print(f'Mat frames placed by {time_column}: {quality}')
    print('WARNING: This aligns recorded samples; it does NOT perform pose estimation or camera calibration.')


if __name__ == '__main__':
    main()
