"""Turn the posture scorer's printout (mat2pose.posture --no-write --run <14 voxel folds>) into CSVs for 05."""
import csv, re, sys
txt = open(sys.argv[1]).read()
out = sys.argv[2]
names = ['back', 'left side', 'right side', 'stomach', 'reclined', 'sitting in bed', 'sitting at edge', 'standing']
m = re.search(r'ALL posture agreement ([\d.]+)% over (\d+) frames', txt)
overall, total = float(m.group(1)), int(m.group(2))
rows = []
for n in names:
    mm = re.search(r'^\s+' + re.escape(n) + r'\s+((?:\s*\d+%){8})\s+\((\d+)\)', txt, re.M)
    shares = [int(x) for x in re.findall(r'(\d+)%', mm.group(1))]
    rows.append([n, int(mm.group(2))] + shares)
with open(f'{out}/posture_confusion.csv', 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['camera_posture', 'frames'] + [f'model_{x.replace(" ", "_")}_pct' for x in names])
    w.writerows(rows)
with open(f'{out}/posture_agreement.csv', 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['camera_posture', 'frames', 'same_label_pct', 'most_often_mistaken_for', 'mistaken_pct'])
    for i, r in enumerate(rows):
        others = [(s, names[j]) for j, s in enumerate(r[2:]) if j != i]
        s, n = max(others)
        w.writerow([r[0], r[1], r[2 + i], n, s])
    w.writerow(['ALL', total, overall, '', ''])
ev = re.findall(r'^\s+(\w+)\s+found (\d+)/(\d+), extra (\d+)(.*)$', txt, re.M)
with open(f'{out}/movement_detection.csv', 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['movement', 'camera_events', 'found_by_mat', 'found_pct', 'extra_mat_only', 'timing_and_agreement'])
    for k, fnd, c, x, rest in ev:
        w.writerow([k, int(c), int(fnd), round(100 * int(fnd) / int(c), 1), int(x), rest.lstrip('; ').strip()])
m = re.search(r'hands at stand-ups \(rows camera, columns model\):\s+same (\d+)%\n\s+none\s+left\s+right\s+both\n((?:\s+\w+\s+\d+\s+\d+\s+\d+\s+\d+\n)+)', txt)
with open(f'{out}/standup_hands.csv', 'w', newline='') as f:
    w = csv.writer(f)
    w.writerow(['camera_hands', 'model_none', 'model_left', 'model_right', 'model_both'])
    for line in m.group(2).strip().splitlines():
        w.writerow(line.split())
print(overall, total, len(rows), len(ev), 'hands same', m.group(1))
