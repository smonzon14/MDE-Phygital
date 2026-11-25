"""Pose settings shared by the offline pipeline (pose_worker.py), live 3D (live.py) and the dashboard's
"Pose settings" panel. Saved in calibration/pose_settings.json (gitignored); anything missing or out of range
falls back to the default. Pure Python: imported by the recorder (.venv) and by the workers (.venv-pose).

Each take's take.json `pose.settings` records the values it was processed with; Reprocess uses the current ones.
"""
import json
import os
from pathlib import Path

VERSION = 1

# key: (default, kind, options or (min, max, step), label, hint, group, advanced)
SCHEMA = {
    'offline_model': ('heavy', 'choice', ('full', 'heavy'), 'Model (after a take)',
                      'heavy is about twice as slow as full (still ~3x real time per camera) and finds arms and '
                      'legs more reliably', 'Detection', False),
    'detection_conf': (0.5, 'float', (0.1, 0.9, 0.05), 'Person detection',
                       'How sure the model must be that a person is there before it starts tracking. Lower finds '
                       'people in poor light or odd poses, but also finds people who aren\'t there', 'Detection', False),
    'presence_conf': (0.5, 'float', (0.1, 0.9, 0.05), 'Person presence',
                      'How sure it must stay that the person is still there. Lower keeps a track through '
                      'difficult frames; too low keeps tracking after the person has left', 'Detection', False),
    'tracking_conf': (0.5, 'float', (0.1, 0.9, 0.05), 'Tracking',
                      'Below this the model re-detects the person from scratch instead of following the last '
                      'frame. Lower is steadier, higher recovers faster from a wrong track', 'Detection', False),
    'visibility_min': (0.5, 'float', (0.1, 0.9, 0.05), 'Joint visibility',
                       'A joint is used (for 3D, and drawn) only when the model rates it at least this visible. '
                       'Lower shows more joints, including guessed ones', 'Joints', False),
    'reproj_gate_pct': (2.0, 'float', (0.5, 6.0, 0.25), 'Two-camera agreement (%)',
                        'A 3D joint is dropped when it lands further than this from where the cameras saw it, as '
                        '% of the picture\'s long side (2% is about 43 px in a 2160 px clip)', 'Joints', False),
    'single_view': (True, 'bool', None, 'Complete from one camera',
                    'When only one camera sees a joint (e.g. the far arm), place it along that camera\'s line of '
                    'sight at the person\'s bone length, and when only one camera sees the person, from that '
                    'camera alone for a short while. Typical error about 5 cm. Such joints are drawn dimmer',
                    'Joints', False),
    'max_gap_s': (0.5, 'float', (0.0, 2.0, 0.05), 'Fill gaps up to (s)',
                  'A joint that drops out for at most this long is filled in: interpolated across the gap after a '
                  'take, held at its last position in live 3D. Longer fills more but guesses more (about 2 cm '
                  'typical error at 0.5 s). 0 = off', 'Joints', False),
    'smoothing': ('medium', 'choice', ('off', 'low', 'medium', 'high', 'custom'), 'Smoothing',
                  'More smoothing is steadier but lags on fast moves', 'Smoothing', False),
    'smooth_min_cutoff': (1.5, 'float', (0.1, 10.0, 0.1), 'Min cutoff (Hz)',
                          'One-Euro filter, used with Smoothing = custom: lower = smoother when still',
                          'Smoothing', True),
    'smooth_beta': (0.5, 'float', (0.0, 5.0, 0.05), 'Speed coefficient',
                    'One-Euro filter, used with Smoothing = custom: higher = less lag on fast moves',
                    'Smoothing', True),
    'contrast_boost': (False, 'bool', None, 'Contrast boost',
                       'Evens out the brightness of each picture (CLAHE) before pose detection; can help with a '
                       'white shirt on a white bed or against white walls', 'Image', False),
    'contrast_strength': (2.0, 'float', (1.0, 6.0, 0.5), 'Contrast strength',
                          'How strongly contrast is boosted (CLAHE clip limit)', 'Image', True),
    'live_fps': (12, 'int', (2, 15, 1), 'Live frames per second',
                 'Per camera, at most (the previews run at about 12). Lower uses less CPU', 'Live', False),
    'live_model': ('full', 'choice', ('full', 'heavy'), 'Live model',
                   'heavy is steadier but uses about twice the CPU', 'Live', False),
}

# One-Euro (min_cutoff, beta) per smoothing preset; None = no smoothing.
SMOOTHING = {'off': None, 'low': (3.0, 1.0), 'medium': (1.5, 0.5), 'high': (0.7, 0.3)}

DEFAULTS = {k: v[0] for k, v in SCHEMA.items()}


def _clean(key, value):
    default, kind, rng = SCHEMA[key][:3]
    try:
        if kind == 'bool':
            return bool(value) if isinstance(value, (bool, int)) else str(value).lower() in ('1', 'true', 'yes', 'on')
        if kind == 'choice':
            return value if value in rng else default
        lo, hi, _step = rng
        v = int(round(float(value))) if kind == 'int' else float(value)
        if v != v:            # NaN
            return default
        return min(hi, max(lo, v))
    except (TypeError, ValueError):
        return default


def clean(values):
    """Known keys only, each valid (clamped / defaulted)."""
    out = dict(DEFAULTS)
    for k, v in (values or {}).items():
        if k in SCHEMA:
            out[k] = _clean(k, v)
    return out


def path_for(calibration_dir):
    return Path(calibration_dir) / 'pose_settings.json'


def load(calibration_dir):
    """The current settings: the file's values over the defaults (a missing or broken file gives defaults)."""
    try:
        data = json.loads(path_for(calibration_dir).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    return clean((data or {}).get('settings', data) if isinstance(data, dict) else {})


def save(calibration_dir, values):
    """Clean, then write atomically. Returns what was saved."""
    vals = clean(values)
    path = path_for(calibration_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps({'version': VERSION, 'settings': vals}, indent=2) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return vals


def smoothing_params(settings):
    """(min_cutoff, beta), or None for no smoothing."""
    s = clean(settings)
    if s['smoothing'] == 'custom':
        return (s['smooth_min_cutoff'], s['smooth_beta'])
    return SMOOTHING[s['smoothing']]


def offline_differences(used, current):
    """Settings that change the offline result and differ between `used` (a take's pose.settings) and `current`:
    a list of (key, used, current). Live-only settings, and advanced values that are not in effect, are ignored."""
    a, b = clean(used), clean(current)

    def relevant(k):
        if k.startswith('live_'):
            return False
        if k in ('smooth_min_cutoff', 'smooth_beta'):
            return a['smoothing'] == 'custom' or b['smoothing'] == 'custom'
        if k == 'contrast_strength':
            return a['contrast_boost'] or b['contrast_boost']
        return True
    return [(k, a[k], b[k]) for k in SCHEMA if relevant(k) and a[k] != b[k]]


def schema():
    """For the dashboard: every setting with its default, kind, range or options, label, hint, group."""
    out = []
    for k, (default, kind, rng, label, hint, group, advanced) in SCHEMA.items():
        item = {'key': k, 'default': default, 'kind': kind, 'label': label, 'hint': hint, 'group': group,
                'advanced': advanced}
        if kind == 'choice':
            item['options'] = list(rng)
        elif rng:
            item['min'], item['max'], item['step'] = rng
        out.append(item)
    return out
