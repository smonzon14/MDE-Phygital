"""Export the processed take data (no video), pseudonymized, into a folder ready to share or upload (e.g. as a
private Hugging Face dataset, see ml/README.md).

    .venv/bin/python export_takes.py --out ../../exports/takes           # every take in sessions/
    .venv/bin/python export_takes.py --out DIR --runs ../../ml/runs     # plus the ML runs' configs, logs, metrics

What goes in, per take: take.json (scrubbed), pressure.bin + pressure_time.csv, mat_status.csv, env.csv,
events.csv, cameras.json, mat.json, the pose files (pose2d_camA/B.csv, pose3d.csv) and aligned_frames.csv.
What stays out: the videos, heart rate (hr.csv and the strap's details), subjects.json (heights and weights),
transfer_log.csv (phone clip names), and anything not on that list.

Pseudonyms: each subject becomes S01, S02, ... in order of their first take. The key is kept in
sessions/pseudonyms.json, which never leaves this computer, so the same person keeps the same pseudonym in later
exports. Real names (and aliases listed in that file) are replaced wherever they appear, in any text file and in
folder names; phone names, clip names, IP addresses, device ids and the WHOOP serial are removed. The export then
re-reads every text file it wrote and stops with an error if any of those is still there.

Unchanged files are hard links to the originals (no extra disk space); the export folder is refreshed in place.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent
TAKE_FILES = ('take.json', 'pressure.bin', 'pressure_time.csv', 'mat_status.csv', 'env.csv', 'events.csv',
              'cameras.json', 'mat.json', 'pose2d_camA.csv', 'pose2d_camB.csv', 'pose3d.csv', 'aligned_frames.csv')
RUN_FILES = ('config.json', 'log.txt', 'metrics.json')
TEXT_SUFFIXES = ('.json', '.csv', '.txt', '.md')
KEY_FILE = 'pseudonyms.json'

IP_RE = re.compile(r'\b(?:10|127|192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2,3}\b')
UDID_RE = re.compile(r'\b[0-9A-F]{8}-[0-9A-F]{16}\b|\b[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\b',
                     re.I)
MAC_RE = re.compile(r'\b[0-9A-F]{2}(?::[0-9A-F]{2}){5}\b', re.I)
WHOOP_RE = re.compile(r'WHOOP\s+[0-9A-F]{6,}', re.I)
EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+\.[\w.]+')
CLIP_RE = re.compile(r'\b[A-Za-z0-9]+_\d{8}_C\d+\.(?:mov|mp4)\b', re.I)     # Blackmagic Camera clip names
HR_WORDS = re.compile(r'heart.?rate|WHOOP|\bHR\b|\bbpm\b', re.I)


def load_key(sessions):
    path = Path(sessions) / KEY_FILE
    key = {'_note': 'Pseudonyms for exports (export_takes.py). Stays on this computer: never share or commit it.',
           'subjects': {}, 'aliases': {}, 'redact': []}
    if path.exists():
        key.update(json.loads(path.read_text(encoding='utf-8')))
    return path, key


def assign(key, takes):
    """S01, S02, ... by first take, for subjects without one yet."""
    have = {k.casefold(): v for k, v in key['subjects'].items()}
    used = set(have.values())
    n = max([int(v[1:]) for v in used if re.fullmatch(r'S\d+', v)] or [0])
    for folder in takes:
        m = json.loads((folder / 'take.json').read_text(encoding='utf-8'))
        name = (m.get('subject') or '').strip()
        if name and name.casefold() not in have and name.casefold() != 'unknown':
            n += 1
            key['subjects'][name] = have[name.casefold()] = f'S{n:02d}'
    return key


class Scrubber:
    def __init__(self, key, user_paths=()):
        self.names = {}                                    # word (casefolded) -> pseudonym
        for name, code in key['subjects'].items():
            self.names[name.casefold()] = code
        for alias, name in (key.get('aliases') or {}).items():
            code = self.names.get(str(name).casefold())
            if code:
                self.names[alias.casefold()] = code
        words = sorted(self.names, key=len, reverse=True)
        # not \b: '_' counts as a word character there, and names turn up as fold_<name>, <name>_take, ...
        self.name_re = re.compile(r'(?<![A-Za-z0-9])(' + '|'.join(re.escape(w) for w in words) + r')(?![A-Za-z0-9])',
                                  re.I) if words else None
        self.redact = [re.compile(re.escape(r), re.I) for r in (key.get('redact') or []) if r]
        self.paths = [p for p in user_paths if p]

    def pseudonym(self, name):
        return self.names.get((name or '').strip().casefold(), name)

    def text(self, s):
        for p in self.paths:
            s = s.replace(p, '<local>')
        s = WHOOP_RE.sub('WHOOP <serial>', s)
        s = CLIP_RE.sub('<clip>', s)
        s = IP_RE.sub('<ip>', s)
        s = UDID_RE.sub('<id>', s)
        s = MAC_RE.sub('<id>', s)
        s = EMAIL_RE.sub('<email>', s)
        for rx in self.redact:
            s = rx.sub('<redacted>', s)
        if self.name_re is not None:
            s = self.name_re.sub(lambda m: self.names[m.group(1).casefold()], s)
        return s

    def leftovers(self, s):
        """What identifying text remains (empty when clean)."""
        out = []
        for label, rx in (('IP', IP_RE), ('device id', UDID_RE), ('device id', MAC_RE), ('WHOOP serial', WHOOP_RE),
                          ('email', EMAIL_RE), ('clip name', CLIP_RE)):
            out += [f'{label} {m.group(0)!r}' for m in rx.finditer(s)][:3]
        if self.name_re is not None:
            out += [f'name {m.group(0)!r}' for m in self.name_re.finditer(s)][:3]
        out += [f'path {p!r}' for p in self.paths if p in s]
        return out


def scrub_take_json(m, sc):
    m = json.loads(json.dumps(m))
    m['subject'] = sc.pseudonym(m.get('subject')) if m.get('subject') else m.get('subject')
    (m.get('devices') or {}).pop('hr', None)                       # no heart rate in the export
    m['streams'] = [s for s in m.get('streams') or [] if not (isinstance(s, dict) and (
        str(s.get('name', '')).lower() in ('hr', 'heart_rate') or str(s.get('file', '')).lower() == 'hr.csv'))]
    m['warnings'] = [w for w in m.get('warnings') or [] if not HR_WORDS.search(str(w))]
    for slot, c in (m.get('cameras') or {}).items():
        if not isinstance(c, dict):
            continue
        dev = c.get('device')
        if isinstance(dev, dict):
            c['device'] = {'model': dev.get('model'), 'simulated': dev.get('simulated')}
        c.pop('original_name', None)
        c.pop('transfer', None)
    m['exported'] = {'tool': 'export_takes.py', 'note': 'pseudonymized; no video, heart rate, heights or weights'}
    return m


def put(src, dst, sc, text=None):
    """Write the scrubbed text if it differs from the source, else hard-link the source."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        dst.unlink()
    if text is None and src.suffix.lower() in TEXT_SUFFIXES:
        raw = src.read_text(encoding='utf-8', errors='replace')
        clean = sc.text(raw)
        text = None if clean == raw else clean
    if text is not None:
        dst.write_text(text, encoding='utf-8')
        return 'scrubbed'
    try:
        os.link(src, dst)
        return 'linked'
    except OSError:
        shutil.copy2(src, dst)
        return 'copied'


def export(sessions, out, runs=None, takes=None, log=print):
    sessions, out = Path(sessions), Path(out)
    folders = sorted(p for p in sessions.iterdir() if (p / 'take.json').is_file() and not p.is_symlink())
    if takes:
        folders = [p for p in folders if any(p.name.startswith(t) for t in takes)]
    key_path, key = load_key(sessions)
    assign(key, folders)
    key_path.write_text(json.dumps(key, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    sc = Scrubber(key, user_paths=[str(HERE.parents[1]), str(Path.home())])
    counts = {}
    out.mkdir(parents=True, exist_ok=True)
    for folder in folders:
        m = json.loads((folder / 'take.json').read_text(encoding='utf-8'))
        dst = out / 'takes' / folder.name
        if dst.exists():
            shutil.rmtree(dst)
        for name in TAKE_FILES:
            src = folder / name
            if not src.is_file():
                continue
            text = sc.text(json.dumps(scrub_take_json(m, sc), indent=2, ensure_ascii=False)) + '\n' \
                if name == 'take.json' else None
            how = put(src, dst / name, sc, text)
            counts[how] = counts.get(how, 0) + 1
    subjects = {}
    for folder in folders:
        s = json.loads((out / 'takes' / folder.name / 'take.json').read_text(encoding='utf-8')).get('subject')
        subjects.setdefault(s or 'unknown', []).append(folder.name)
    n_runs = 0
    if runs:
        rdst = out / 'ml_runs'
        if rdst.exists():
            shutil.rmtree(rdst)
        for run in sorted(p for p in Path(runs).iterdir() if p.is_dir() and not p.name.startswith(('_', '.'))):
            if 'partial' in run.name:
                continue
            for src in sorted(run.rglob('*')):
                if not src.is_file() or src.name not in RUN_FILES:
                    continue
                rel = src.relative_to(runs)
                parts = [re.sub(r'^fold_(.+)$', lambda mm: 'fold_' + sc.pseudonym(mm.group(1)), q) for q in rel.parts]
                how = put(src, rdst.joinpath(*parts), sc)
                counts[how] = counts.get(how, 0) + 1
            n_runs += 1
    write_readme(out, folders, subjects, n_runs)
    problems = verify(out, sc)
    if problems:
        raise SystemExit('export stopped: identifying text left in\n  ' + '\n  '.join(problems[:20]))
    total = sum(p.stat().st_size for p in out.rglob('*') if p.is_file() and '.cache' not in p.parts)
    log(f'{len(folders)} takes ({", ".join(f"{k}: {len(v)}" for k, v in sorted(subjects.items()))}), '
        f'{n_runs} ML runs -> {out} ({total / 1e6:.0f} MB; files {counts}); checked clean')
    return out


def verify(out, sc):
    problems = []
    for p in Path(out).rglob('*'):
        if '.cache' in p.parts:
            continue
        hits = sc.leftovers(p.name)
        if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES:
            hits += sc.leftovers(p.read_text(encoding='utf-8', errors='replace'))
        problems += [f'{p.relative_to(out)}: {h}' for h in hits]
    return problems


def write_readme(out, folders, subjects, n_runs):
    lines = [
        '---', 'pretty_name: MDE Phygital bed-exit takes', 'tags: [pressure-mat, pose-estimation, bed-exit]', '---',
        '', '# MDE Phygital bed-exit takes (processed, pseudonymized)', '',
        'A pressure mat (18 x 64 cells, 2.5 cm, 160 x 45 cm) on a bed, recorded with two phone cameras. Each take '
        'holds the mat frames, the 2D skeleton from each camera and the 3D skeleton triangulated from both, on one '
        'clock. People lie, sit up and get out of bed.', '',
        f'- {len(folders)} takes, {len(subjects)} people (pseudonyms S01, S02, ...; '
        + ', '.join(f'{k}: {len(v)} take(s)' for k, v in sorted(subjects.items())) + ')',
        '- No video, heart rate, heights or weights. Phone, device and clip names are removed.',
        f'- Exported {dt.date.today().isoformat()} by `tools/cineremote_sync/export_takes.py`.', '',
        '## Layout', '',
        '`takes/<take_id>/`:', '',
        '| File | What |', '|---|---|',
        '| `take.json` | the take: times, devices, streams, cameras, mat timing, 3D processing |',
        '| `pressure.bin`, `pressure_time.csv` | mat frames (mV) and when each was scanned |',
        '| `pose2d_camA.csv`, `pose2d_camB.csv` | 2D landmarks per camera frame |',
        '| `pose3d.csv` | 3D skeleton in metres, on the take clock |',
        '| `cameras.json` | camera intrinsics and poses, AprilTag poses |',
        '| `mat.json` | where the mat lay (fitted from the data, about +-3 cm) |',
        '| `env.csv`, `mat_status.csv`, `events.csv` | temperature and humidity, mat status lines, take events |',
        '',
        'The file formats are described in `docs/session_format.md` of the code repository; '
        '`tools/cineremote_sync/load_take.py` and `ml/mat2pose` read them.', '',
    ]
    if n_runs:
        lines += ['`ml_runs/<run>/`: the configuration, training log and metrics of each mat-to-skeleton training run '
                  '(`ml/mat2pose`); `fold_<pseudonym>` is the cross-validation fold that held that person out.', '']
    (Path(out) / 'README.md').write_text('\n'.join(lines), encoding='utf-8')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--sessions', type=Path, default=HERE / 'sessions')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--runs', type=Path, help='ml/runs: also export each run\'s config.json, log.txt, metrics.json')
    ap.add_argument('--takes', nargs='*', help='only these take ids (prefixes)')
    args = ap.parse_args(argv)
    out = args.out.resolve()
    if out == args.sessions.resolve() or args.sessions.resolve() in out.parents:
        sys.exit('--out must be outside the sessions folder')
    export(args.sessions, out, runs=args.runs, takes=args.takes)


if __name__ == '__main__':
    main()
