#!/usr/bin/env python3
"""Testes unitarios sem camera/modelo (unittest)."""

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from calibration import Calibration, calibrate_from_pose
from camera_ingest import PoseSlot, SharedFrame
from filters import OneEuroFilter, OneEuroVec3
from hand_roi_worker import compute_hand_roi, extract_hand_roi, finger_curls
from pose_worker import make_body, world_to_openvr


class TestFilters(unittest.TestCase):
    def test_first_sample_passes(self):
        f = OneEuroFilter(1.2, 0.04)
        self.assertAlmostEqual(f.filter(3.7, 0.0), 3.7)
        v = OneEuroVec3(1.2, 0.04)
        self.assertEqual(v.filter([1.0, 2.0, 3.0], 0.0), [1.0, 2.0, 3.0])

    def test_smooths_jitter(self):
        f = OneEuroFilter(1.2, 0.04)
        t = 0.0
        raw = [1.0 if i % 2 == 0 else 1.2 for i in range(60)]
        out = []
        for x in raw:
            out.append(f.filter(x, t))
            t += 1.0 / 60.0
        spread_raw = max(raw) - min(raw)
        spread_out = max(out[10:]) - min(out[10:])
        self.assertLess(spread_out, spread_raw * 0.5)


class TestHandROI(unittest.TestCase):
    def test_roi_min_clamp_and_inside(self):
        roi = compute_hand_roi((0.5, 0.5), (0.51, 0.5), 1920, 1080)
        self.assertIsNotNone(roi)
        x1, y1, x2, y2 = roi
        self.assertEqual(x2 - x1, 160)
        self.assertEqual(y2 - y1, 160)
        self.assertTrue(0 <= x1 < x2 <= 1920 and 0 <= y1 < y2 <= 1080)

    def test_roi_max_clamp_and_center(self):
        roi = compute_hand_roi((0.1, 0.1), (0.9, 0.1), 1920, 1080)
        self.assertIsNotNone(roi)
        x1, y1, x2, y2 = roi
        self.assertEqual(x2 - x1, 384)
        self.assertEqual(y2 - y1, 384)
        # centro em wx + 0.35*(tx-wx) = 0.38*1920 = 729.6 px
        self.assertAlmostEqual((x1 + x2) / 2.0, 729.6, delta=1.0)

    def test_roi_shifted_into_frame_near_edge(self):
        roi = compute_hand_roi((0.01, 0.01), (0.2, 0.01), 1920, 1080)
        self.assertIsNotNone(roi)
        x1, y1, x2, y2 = roi
        self.assertEqual(x1, 0)
        self.assertEqual(y1, 0)
        self.assertTrue(0 <= x2 <= 1920 and 0 <= y2 <= 1080)

    def test_roi_invalid(self):
        self.assertIsNone(compute_hand_roi((0.5, 0.5), (0.5, 0.5), 1920, 1080))
        self.assertIsNone(compute_hand_roi((0.5, 0.5), (0.6, 0.5), 0, 1080))

    def test_extract_hand_roi_visibility(self):
        pose = [[0.0, 0.0, 0.0, 0.0] for _ in range(33)]
        pose[16] = [0.5, 0.5, 0.0, 0.9]
        pose[20] = [0.55, 0.5, 0.0, 0.9]
        self.assertIsNotNone(extract_hand_roi(pose, "right", 1920, 1080))
        self.assertIsNone(extract_hand_roi(pose, "left", 1920, 1080))
        pose[20][3] = 0.2
        self.assertIsNone(extract_hand_roi(pose, "right", 1920, 1080))


class TestFingerCurls(unittest.TestCase):
    CHAINS = [(1, 2, 3, 4), (5, 6, 7, 8), (9, 10, 11, 12),
              (13, 14, 15, 16), (17, 18, 19, 20)]

    def _lm(self, folded: bool):
        lm = [(0.0, 0.0, 0.0) for _ in range(21)]
        for k, (a, b, c, d) in enumerate(self.CHAINS):
            base = (0.05 * (k + 1), 0.0, 0.0)
            if not folded:
                pts = [(base[0] + 0.03 * i, 0.0, 0.0) for i in range(4)]
            else:
                # dobra para tras: cada par de vetores opostos => angulo pi
                pts = [(base[0], 0.0, 0.0), (base[0] + 0.03, 0.0, 0.0),
                       (base[0], 0.0, 0.0), (base[0] + 0.03, 0.0, 0.0)]
            lm[a], lm[b], lm[c], lm[d] = pts
        return lm

    def test_straight_hand_near_zero(self):
        curls = finger_curls(self._lm(False))
        self.assertEqual(len(curls), 5)
        for c in curls:
            self.assertLess(c, 0.05)

    def test_fist_near_one(self):
        curls = finger_curls(self._lm(True))
        self.assertEqual(len(curls), 5)
        for c in curls:
            self.assertGreater(c, 0.9)
            self.assertLessEqual(c, 1.0)


class TestCalibration(unittest.TestCase):
    def test_from_body_height(self):
        c = Calibration.from_body_height(1.80)
        self.assertAlmostEqual(c.body_height, 1.80)
        self.assertAlmostEqual(c.eye_height, 0.94 * 1.80)
        self.assertAlmostEqual(c.arm_length, 0.332 * 1.80)
        self.assertAlmostEqual(c.shoulder_width, 0.22 * 1.80)
        self.assertAlmostEqual(c.hip_height, 0.53 * 1.80)

    def test_calibrate_clamp(self):
        pose = [[0.0, 0.0, 0.0] for _ in range(33)]
        pose[11] = (0.2, 0.0, 0.0)
        pose[12] = (-0.2, 0.0, 0.0)        # ombros = 0.40 m (dentro do clamp)
        pose[13] = (0.5, 0.0, 0.0)
        pose[15] = (0.8, 0.0, 0.0)         # braco esq = 0.60 m
        pose[14] = (-0.5, 0.0, 0.0)
        pose[16] = (-0.8, 0.0, 0.0)        # braco dir = 0.60 m
        pose[27] = (0.1, 0.9, 0.0)
        pose[28] = (-0.1, 0.9, 0.0)
        c = calibrate_from_pose(pose, 1.75)
        self.assertAlmostEqual(c.shoulder_width, 0.40)
        self.assertAlmostEqual(c.arm_length, 0.60)
        self.assertAlmostEqual(c.hip_height, 0.9 + 0.07)

    def test_calibrate_clamps_absurd_values(self):
        pose = [[0.0, 0.0, 0.0] for _ in range(33)]
        pose[11] = (0.0, -0.5, 0.0)
        pose[12] = (10.0, -0.5, 0.0)       # ombros absurdos -> clamp 1.4x
        pose[13] = (0.3, 0.0, 0.0)
        pose[15] = (0.6, 0.0, 0.0)
        pose[14] = (-0.3, 0.0, 0.0)
        pose[16] = (-0.6, 0.0, 0.0)
        pose[27] = (0.1, 5.0, 0.0)
        pose[28] = (-0.1, 5.0, 0.0)
        base = Calibration.from_body_height(1.75)
        c = calibrate_from_pose(pose, 1.75)
        self.assertAlmostEqual(c.shoulder_width, 1.4 * base.shoulder_width)
        self.assertAlmostEqual(c.arm_length, 1.4 * base.arm_length)
        self.assertAlmostEqual(c.hip_height, 1.4 * base.hip_height)

    def test_save_load_roundtrip(self):
        c = Calibration.from_body_height(1.65)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cal.json"
            c.save(p)
            loaded = Calibration.load(p)
        self.assertEqual(loaded, c)


class TestSharedMemory(unittest.TestCase):
    def test_shared_frame_roundtrip(self):
        name = f"swvr_test_frame_{uuid.uuid4().hex}"
        shm = SharedFrame(name=name, create=True, max_bytes=32 * 32 * 3)
        try:
            frame = np.arange(32 * 32 * 3, dtype=np.uint8).reshape(32, 32, 3)
            fid = shm.write(frame, 123456)
            got = shm.read()
            self.assertIsNotNone(got)
            f, fid2, ts = got
            self.assertEqual(fid2, fid)
            self.assertEqual(ts, 123456)
            self.assertTrue(np.array_equal(f, frame))
        finally:
            shm.close(unlink=True)

    def test_pose_slot_roundtrip(self):
        name = f"swvr_test_pose_{uuid.uuid4().hex}"
        slot = PoseSlot(name=name, create=True)
        try:
            msg = {"frame_id": 7, "pose_norm": [[0.1, 0.2, 0.3, 0.9]]}
            slot.write(msg)
            self.assertEqual(slot.read(), msg)
        finally:
            slot.close(unlink=True)


class TestPoseConversion(unittest.TestCase):
    def test_world_to_openvr_sanity(self):
        hip = 0.95
        p_lo = world_to_openvr((0.2, -0.6, 0.3), hip)
        p_hi = world_to_openvr((0.2, -0.8, 0.3), hip)
        self.assertEqual(p_lo[0], -0.2)
        self.assertAlmostEqual(p_lo[1], hip + 0.6)
        self.assertAlmostEqual(p_lo[2], -0.3)
        self.assertGreater(p_hi[1], p_lo[1])  # y para cima
        for z in (-0.5, 0.0, 0.5):
            self.assertLessEqual(world_to_openvr((0.0, 0.0, z), hip)[2], 0.0)

    def test_make_body_visibility_and_head(self):
        pose_world = [[0.0, 0.0, 0.0] for _ in range(33)]
        pose_norm = [[0.5, 0.5, 0.0, 0.9] for _ in range(33)]
        pose_world[2] = (0.05, -0.65, 0.1)
        pose_world[5] = (-0.05, -0.65, 0.1)
        pose_world[11] = (0.15, -0.5, 0.0)
        pose_norm[16][3] = 0.1  # right_wrist invisivel
        out = make_body(pose_world, pose_norm, hip_height=0.95)
        self.assertEqual(out["body"]["right_wrist"], None)
        self.assertEqual(len(out["body"]["left_shoulder"]), 3)
        self.assertAlmostEqual(out["head_pos"][1], 0.95 + 0.65)
        self.assertAlmostEqual(out["head_pos"][2], -0.1)


if __name__ == "__main__":
    unittest.main()
