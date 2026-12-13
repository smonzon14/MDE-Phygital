"""Joint sets and skeleton structure.

pose3d.csv holds MediaPipe's 33 landmarks. Training uses a subset: the face and finger landmarks barely touch
the mat and the cameras place them least reliably, so the default set is the 17 body joints below.
"""
from __future__ import annotations

BODY17 = ['nose', 'left_shoulder', 'right_shoulder', 'left_elbow', 'right_elbow', 'left_wrist', 'right_wrist',
          'left_hip', 'right_hip', 'left_knee', 'right_knee', 'left_ankle', 'right_ankle', 'left_heel', 'right_heel',
          'left_foot_index', 'right_foot_index']

JOINT_SETS = {'body17': BODY17}

# Segments whose length a person can't change: used for the limb-length loss (as Intelligent Carpet does).
BONES = [('left_shoulder', 'right_shoulder'), ('left_hip', 'right_hip'),
         ('left_shoulder', 'left_hip'), ('right_shoulder', 'right_hip'),
         ('left_shoulder', 'left_elbow'), ('left_elbow', 'left_wrist'),
         ('right_shoulder', 'right_elbow'), ('right_elbow', 'right_wrist'),
         ('left_hip', 'left_knee'), ('left_knee', 'left_ankle'),
         ('right_hip', 'right_knee'), ('right_knee', 'right_ankle'),
         ('left_ankle', 'left_heel'), ('left_heel', 'left_foot_index'),
         ('right_ankle', 'right_heel'), ('right_heel', 'right_foot_index')]


def joint_names(spec, available):
    """The joints to train on: a JOINT_SETS name, 'all' (every landmark in the file) or an explicit list."""
    if spec == 'all':
        return list(available)
    names = JOINT_SETS[spec] if isinstance(spec, str) else list(spec)
    missing = [n for n in names if n not in available]
    if missing:
        raise ValueError(f'pose3d.csv has no {missing}')
    return names


def mirror_index(names):
    """For each joint, the index of its left/right counterpart (itself if it has none): a mirrored person's
    left arm is where the right arm was."""
    pos = {n: i for i, n in enumerate(names)}
    out = []
    for n in names:
        if n.startswith('left_'):
            out.append(pos.get('right_' + n[5:], pos[n]))
        elif n.startswith('right_'):
            out.append(pos.get('left_' + n[6:], pos[n]))
        else:
            out.append(pos[n])
    return out


def bone_index(names):
    pos = {n: i for i, n in enumerate(names)}
    return [(pos[a], pos[b]) for a, b in BONES if a in pos and b in pos]
