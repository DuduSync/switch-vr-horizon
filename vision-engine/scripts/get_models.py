#!/usr/bin/env python3
"""Baixa os modelos .task oficiais do MediaPipe para vision-engine/models/."""

import hashlib
import sys
import urllib.request
from pathlib import Path

MODELS = {
    "pose_landmarker_full.task": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task",
    "pose_landmarker_lite.task": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
    "pose_landmarker_heavy.task": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_heavy/float16/1/pose_landmarker_heavy.task",
    "hand_landmarker.task": "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
    "face_landmarker.task": "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
}


def download(name: str, url: str, dest_dir: Path) -> Path:
    dest = dest_dir / name
    if dest.exists() and dest.stat().st_size > 100_000:
        print(f"[ok] {name} ja existe ({dest.stat().st_size / 1e6:.1f} MB)")
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    print(f"[down] {name} <- {url}")
    urllib.request.urlretrieve(url, tmp)
    digest = hashlib.sha256(tmp.read_bytes()).hexdigest()
    tmp.replace(dest)
    print(f"[ok] {name} ({dest.stat().st_size / 1e6:.1f} MB, sha256={digest[:12]}...)")
    return dest


def main() -> int:
    default_dir = Path(__file__).resolve().parent.parent / "models"
    target_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else default_dir
    wanted = sys.argv[2:] or ["pose_landmarker_full.task", "pose_landmarker_lite.task", "hand_landmarker.task", "face_landmarker.task"]
    for name in wanted:
        if name not in MODELS:
            print(f"[erro] modelo desconhecido: {name} (opcoes: {', '.join(MODELS)})")
            return 2
        download(name, MODELS[name], target_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
