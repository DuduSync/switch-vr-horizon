#!/usr/bin/env python3
"""Calibracao corporal (altura -> proporcoes e medidas do Pose world)."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class Calibration:
    body_height: float = 1.75
    eye_height: float = 1.62
    arm_length: float = 0.58
    shoulder_width: float = 0.385
    hip_height: float = 0.93

    @classmethod
    def from_body_height(cls, body_height: float) -> "Calibration":
        """Proporcoes: braco 33.2%, ombros 22%, olhos 94%, quadril 53%."""
        h = float(body_height)
        return cls(
            body_height=h,
            eye_height=0.94 * h,
            arm_length=0.332 * h,
            shoulder_width=0.22 * h,
            hip_height=0.53 * h,
        )

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path) -> "Calibration":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        fields = cls.__dataclass_fields__
        return cls(**{k: float(v) for k, v in data.items() if k in fields})


def _dist(a, b) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))


def _clamp_measure(val, ref: float) -> float:
    if val is None or not math.isfinite(val) or val <= 0:
        return ref
    return max(0.6 * ref, min(1.4 * ref, val))


def calibrate_from_pose(pose_world, body_height: float = 1.75) -> Calibration:
    """Mede ombros, braco e quadril dos world landmarks (33x3, metros) e faz
    clamp entre 0.6x e 1.4x dos valores derivados da altura."""
    base = Calibration.from_body_height(body_height)
    if not pose_world or len(pose_world) < 33:
        return base

    shoulder_width = _dist(pose_world[11], pose_world[12])

    arm_l = _dist(pose_world[11], pose_world[13]) + _dist(pose_world[13], pose_world[15])
    arm_r = _dist(pose_world[12], pose_world[14]) + _dist(pose_world[14], pose_world[16])
    arms = [a for a in (arm_l, arm_r) if a > 0]
    arm_length = sum(arms) / len(arms) if arms else None

    # Origem do world e' o centro dos quadris; y para baixo. Altura do quadril
    # ~= |y| do tornozelo + altura tornozelo-sola (~0.07 m).
    ankle_y = (abs(float(pose_world[27][1])) + abs(float(pose_world[28][1]))) / 2.0
    hip_height = ankle_y + 0.07 if ankle_y > 0 else None

    return Calibration(
        body_height=base.body_height,
        eye_height=base.eye_height,
        arm_length=_clamp_measure(arm_length, base.arm_length),
        shoulder_width=_clamp_measure(shoulder_width, base.shoulder_width),
        hip_height=_clamp_measure(hip_height, base.hip_height),
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Calibracao corporal a partir da altura")
    ap.add_argument("--body-height", type=float, default=1.75)
    ap.add_argument("--out", default="calibration.json")
    args = ap.parse_args()
    calib = Calibration.from_body_height(args.body_height)
    calib.save(args.out)
    print(f"body_height={calib.body_height:.3f} eye_height={calib.eye_height:.3f} "
          f"arm_length={calib.arm_length:.3f} shoulder_width={calib.shoulder_width:.3f} "
          f"hip_height={calib.hip_height:.3f} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
