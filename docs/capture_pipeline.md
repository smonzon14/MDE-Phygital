# Capture and Pairing Pipeline

## Streams

A single experimental take contains three independent raw streams:

1. 18 × 64 pressure frames from the ESP32-S3.
2. Camera A original iPhone video.
3. Camera B original iPhone video.

The shared Take ID is the primary bookkeeping key. It does not imply frame-perfect synchronization.

## Timing

The pressure recorder stores host receive timestamps. These represent USB arrival time, not exact ADC sample time. Camera files have their own recording time/timecode. A visible physical pressure/contact event near the beginning and end of each take is used to estimate offset and drift.

## Future computer-vision pipeline

```text
Camera A + Camera B
        ↓
2D body keypoints
        ↓
camera calibration / triangulation
        ↓
3D pose labels
        ↕ time alignment
18×64 pressure frames
        ↓
pressure → pose model
```

This follows the high-level supervision strategy used by MIT Intelligent Carpet while adapting it to this project's hardware and capture stack.
