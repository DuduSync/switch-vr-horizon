#!/usr/bin/env python3
"""Fonte de camera sintetica para testar o vision-engine sem celular.

Publica um frame (imagem ou video) em loop na SharedFrame no mesmo formato do
camera_ingest (/phone-camera): header "<IIQQ" (w,h,frame_id,ts_us) + BGR cru.

Exemplos:
  vision-engine/.venv/bin/python tools/synthetic_camera.py --image /tmp/opencode/pose_portrait.png --shm swvr_frame_test --fps 60
  vision-engine/.venv/bin/python tools/synthetic_camera.py --video teste.mp4 --shm swvr_frame_test --fps 30 --seconds 10
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vision-engine"))
from camera_ingest import SharedFrame  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Camera sintetica -> SharedFrame (sem celular)")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="imagem (jpg/png) exibida em loop")
    src.add_argument("--video", help="arquivo de video exibido em loop")
    ap.add_argument("--shm", default="swvr_frame_test", help="nome da SharedFrame de saida")
    ap.add_argument("--fps", type=float, default=60.0)
    ap.add_argument("--width", type=int, default=1280, help="largura maxima da SharedFrame")
    ap.add_argument("--height", type=int, default=1280, help="altura maxima da SharedFrame")
    ap.add_argument("--seconds", type=float, default=0.0, help="tempo total (0 = infinito)")
    args = ap.parse_args()

    if args.image:
        img = cv2.imread(args.image)
        if img is None:
            print(f"[erro] nao abri imagem {args.image}", file=sys.stderr)
            return 1
        img = fit(img, args.width, args.height)
        frames = None
    else:
        cap = cv2.VideoCapture(args.video)
        if not cap.isOpened():
            print(f"[erro] nao abri video {args.video}", file=sys.stderr)
            return 1
        img = None
        frames = cap

    try:
        sf = SharedFrame(name=args.shm, create=True, max_bytes=args.width * args.height * 3)
    except FileExistsError:
        stale = SharedFrame(name=args.shm, create=False)
        stale.close(unlink=True)
        sf = SharedFrame(name=args.shm, create=True, max_bytes=args.width * args.height * 3)

    period = 1.0 / max(1.0, args.fps)
    t0 = time.monotonic()
    next_t = t0
    sent = 0
    try:
        while True:
            now = time.monotonic()
            if args.seconds > 0 and now - t0 >= args.seconds:
                break
            if img is None:
                ok, frame = frames.read()
                if not ok or frame is None:
                    frames.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = frames.read()
                    if not ok:
                        break
                frame = fit(frame, args.width, args.height)
            else:
                frame = img
            sf.write(frame, time.time_ns() // 1000)
            sent += 1
            next_t += period
            dt = next_t - time.monotonic()
            if dt > 0:
                time.sleep(dt)
            else:
                next_t = time.monotonic()
    except KeyboardInterrupt:
        pass
    finally:
        sf.close(unlink=True)
        if frames is not None:
            frames.release()
        print(f"[synthetic_camera] {sent} frames em {time.monotonic() - t0:.1f}s ({sent / max(1e-3, time.monotonic() - t0):.1f} fps)")
    return 0


def fit(frame: np.ndarray, max_w: int, max_h: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if w <= max_w and h <= max_h:
        return frame
    scale = min(max_w / w, max_h / h)
    return cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)


if __name__ == "__main__":
    raise SystemExit(main())
