#!/usr/bin/env python3
"""Map each pressure frame to closest original iPhone video frame using visible pressure-tap markers.

Markers must be identified in all 3 streams. Two markers reduce drift errors.
"""
import argparse
import bisect
import csv
import json
import subprocess
from pathlib import Path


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--session', required=True, type=Path)
    ap.add_argument('--markers', required=True, type=Path,
                    help='CSV with pressure_frame_index,camera_a_frame,camera_b_frame')
    ap.add_argument('--video-a', required=True, type=Path)
    ap.add_argument('--video-b', required=True, type=Path)
    args = ap.parse_args()

    pressure = [json.loads(x) for x in (args.session / 'pressure_frames.jsonl').read_text().splitlines() if x.strip()]
    if not pressure:
        ap.error('No decoded pressure frames in this session')
    ptime = {int(p['frame_index']): p['host_monotonic_ns']/1e9 for p in pressure}
    va, vb = pts(args.video_a), pts(args.video_b)
    with args.markers.open(newline='') as f:
        marks = list(csv.DictReader(f))
    if not marks:
        ap.error('At least one event marker is needed; two are recommended')

    aa, ab = [], []
    for m in marks:
        pi = int(m['pressure_frame_index'])
        ai, bi = int(m['camera_a_frame']), int(m['camera_b_frame'])
        if pi not in ptime or not (0 <= ai < len(va)) or not (0 <= bi < len(vb)):
            ap.error(f'Invalid marker: {m}')
        aa.append((ptime[pi], va[ai]))
        ab.append((ptime[pi], vb[bi]))

    output = args.session / 'aligned_frames.csv'
    with output.open('w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['pressure_frame_index', 'pressure_host_unix_ns', 'pressure_host_monotonic_ns',
                    'camera_a_frame', 'camera_a_pts_s', 'camera_a_match_error_ms',
                    'camera_b_frame', 'camera_b_pts_s', 'camera_b_match_error_ms'])
        for p in pressure:
            t = p['host_monotonic_ns']/1e9
            target_a, target_b = interpolate(t, aa), interpolate(t, ab)
            ia, ib = nearest(va, target_a), nearest(vb, target_b)
            w.writerow([p['frame_index'], p['host_unix_ns'], p['host_monotonic_ns'], ia, va[ia],
                        round(1000*(va[ia]-target_a), 3), ib, vb[ib],
                        round(1000*(vb[ib]-target_b), 3)])
    print(f'Wrote {output} ({len(pressure)} pressure frames aligned)')
    print('WARNING: Host timestamps are USB receipt times; actual pressure acquisition latency is uncalibrated.')
    print('WARNING: This aligns recorded samples; it does NOT perform pose estimation or camera calibration.')


if __name__ == '__main__':
    main()
