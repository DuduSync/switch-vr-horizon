#!/usr/bin/env python3
"""Worker MediaPipe Face Landmarker via ROI do rosto (Pose -> crop 256 -> 478 pts).

Devolve contorno dos labios (externo/interno) em pixels do frame, mouth_open
(blendshape jawOpen + fallback geometrico 13/14) e confianca, para o pipeline
desenhar a boca e mandar no JSON de visao.
"""

from __future__ import annotations

import argparse
import math
import queue
import sys
import time
from pathlib import Path

import cv2

from camera_ingest import PoseSlot, SharedFrame

# Indices do Pose usados para achar o rosto: nariz(0), olhos(2,5), orelhas(7,8)
FACE_POSE_JOINTS = (0, 2, 5, 7, 8)
# FaceMesh (478): anel externo e interno dos labios (poligonos fechados)
LIPS_OUTER = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269,
              267, 0, 37, 39, 40, 185]
LIPS_INNER = [78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311,
              312, 13, 82, 81, 80, 191]


def extract_face_roi(pose_norm, frame_w: int, frame_h: int, visibility_min: float = 0.20):
    if not pose_norm or len(pose_norm) <= max(FACE_POSE_JOINTS):
        return None
    xs, ys = [], []
    for idx in FACE_POSE_JOINTS:
        lm = pose_norm[idx]
        if len(lm) >= 4 and float(lm[3]) >= visibility_min:
            xs.append(float(lm[0]) * frame_w)
            ys.append(float(lm[1]) * frame_h)
    if len(xs) < 2:
        return None
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    w = maxx - minx
    h = maxy - miny
    side = min(max(max(w, h) * 1.9, 128.0), 360.0)
    side = min(side, float(frame_w), float(frame_h))
    if side < 32:
        return None
    cx = (minx + maxx) / 2.0
    cy = (miny + maxy) / 2.0 + 0.05 * side
    side_i = max(1, int(round(side)))
    x1 = int(round(cx - side_i / 2.0))
    y1 = int(round(cy - side_i / 2.0))
    x1 = min(max(x1, 0), max(0, frame_w - side_i))
    y1 = min(max(y1, 0), max(0, frame_h - side_i))
    return (x1, y1, min(frame_w, x1 + side_i), min(frame_h, y1 + side_i))


def lips_geometry(landmarks):
    """Fallback geometrico de abertura da boca (landmarks normalizados do crop)."""
    try:
        up = landmarks[13]
        lo = landmarks[14]
        left = landmarks[61]
        right = landmarks[291]
        h = math.hypot(lo.x - up.x, lo.y - up.y)
        w = max(1e-6, math.hypot(right.x - left.x, right.y - left.y))
        return min(max((h / w - 0.04) / 0.55, 0.0), 1.0)
    except Exception:
        return 0.0


def _bump(stats, idx: int):
    if stats is None:
        return
    try:
        with stats.get_lock():
            stats[idx] += 1
    except AttributeError:
        stats[idx] += 1


def _put_latest(out_queue, msg: dict, stats=None):
    try:
        out_queue.put_nowait(msg)
    except queue.Full:
        _bump(stats, 1)


def _not_detected(fid: int, ts_us: int, roi=None, infer_ms: float = 0.0) -> dict:
    return {
        "frame_id": int(fid),
        "ts_us": int(ts_us),
        "detected": False,
        "confidence": 0.0,
        "mouth_open": 0.0,
        "tongue_out": 0.0,
        "lips_outer": [],
        "lips_inner": [],
        "center": None,
        "roi": list(roi) if roi is not None else None,
        "infer_ms": float(infer_ms),
    }


def _run_face_worker(shared_name: str, pose_slot_name: str, model_path: str,
                     out_queue, stats=None, cpu_num_threads: int | None = None):
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    shared = SharedFrame(name=shared_name, create=False)
    slot = PoseSlot(name=pose_slot_name, create=False)
    base_opts = mp_python.BaseOptions(model_asset_path=model_path)
    if cpu_num_threads:
        base_opts = mp_python.BaseOptions(model_asset_path=model_path, cpu_num_threads=int(cpu_num_threads))
    options = vision.FaceLandmarkerOptions(
        base_options=base_opts,
        running_mode=vision.RunningMode.IMAGE,
        num_faces=1,
        output_face_blendshapes=True,
        min_face_detection_confidence=0.30,
        min_face_presence_confidence=0.30,
    )
    last_fid = 0
    try:
        with vision.FaceLandmarker.create_from_options(options) as landmarker:
            while True:
                pose = slot.read()
                if not pose or not pose.get("pose_norm"):
                    time.sleep(0.004)
                    continue
                fid = int(pose.get("frame_id") or 0)
                if fid == 0 or fid == last_fid:
                    time.sleep(0.002)
                    continue
                last_fid = fid
                ts_us = int(pose.get("ts_us") or time.time_ns() // 1000)
                w = int(pose.get("width") or 0)
                h = int(pose.get("height") or 0)
                roi = extract_face_roi(pose["pose_norm"], w, h)
                if roi is None:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(fid, ts_us), stats)
                    continue

                got = None
                deadline = time.monotonic() + 0.05
                while time.monotonic() < deadline:
                    cand = shared.read()
                    if cand is not None:
                        frame0, f0, _ = cand
                        if f0 >= fid and frame0.shape[1] == w and frame0.shape[0] == h:
                            got = frame0
                            break
                    time.sleep(0.002)
                if got is None:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(fid, ts_us, roi), stats)
                    continue

                x1, y1, x2, y2 = roi
                crop = got[y1:y2, x1:x2]
                if crop.size == 0:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(fid, ts_us, roi), stats)
                    continue
                crop256 = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LINEAR)
                rgb = cv2.cvtColor(crop256, cv2.COLOR_BGR2RGB)
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                t0 = time.perf_counter()
                result = landmarker.detect(mp_img)
                infer_ms = (time.perf_counter() - t0) * 1000.0

                if not result.face_landmarks:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(fid, ts_us, roi, infer_ms), stats)
                    continue

                lm = result.face_landmarks[0]
                rw = float(x2 - x1)
                rh = float(y2 - y1)

                def to_frame(i):
                    p = lm[i]
                    return [round(x1 + float(p.x) * rw, 1), round(y1 + float(p.y) * rh, 1)]

                outer = [to_frame(i) for i in LIPS_OUTER if i < len(lm)]
                inner = [to_frame(i) for i in LIPS_INNER if i < len(lm)]
                geo = lips_geometry(lm)
                # Abertura geometrica bruta (altura interna / largura da boca)
                try:
                    up, lo, lc, rc = lm[13], lm[14], lm[61], lm[291]
                    hw = math.hypot(lo.y - up.y, lo.x - up.x) / max(
                        1e-6, math.hypot(rc.x - lc.x, rc.y - lc.y))
                except Exception:
                    hw = 0.0
                # Lingua: FaceLandmarker nao tem blendshape tongueOut -> heuristica de cor
                # dentro do poligono interno dos labios (rosa/vermelho com boca aberta).
                pink_ratio = 0.0
                dark_ratio = 0.0
                white_ratio = 0.0
                if len(lm) >= 478 and len(LIPS_INNER) >= 3:
                    try:
                        pts = np.array(
                            [[int(lm[i].x * 256), int(lm[i].y * 256)] for i in LIPS_INNER],
                            dtype=np.int32,
                        )
                        mask = np.zeros((256, 256), np.uint8)
                        cv2.fillPoly(mask, [pts.reshape(-1, 1, 2)], 255)
                        m = mask > 0
                        if int(m.sum()) > 0:
                            pix = crop256[m]
                            hsv = cv2.cvtColor(crop256, cv2.COLOR_BGR2HSV)[m]
                            b = pix[:, 0].astype(np.int32)
                            g = pix[:, 1].astype(np.int32)
                            r = pix[:, 2].astype(np.int32)
                            s = hsv[:, 1].astype(np.int32)
                            v = hsv[:, 2].astype(np.int32)
                            pink_ratio = float(((r > 70) & (r > g + 18) & (r > b + 5) & (s > 45)).mean())
                            dark_ratio = float((v < 60).mean())
                            white_ratio = float(((s < 50) & (v > 140)).mean())
                    except Exception:
                        pass
                tongue_geo = 0.0
                if hw >= 0.10:
                    open_factor = min(max((hw - 0.08) / 0.18, 0.0), 1.0)
                    color_factor = min(max((pink_ratio - 0.18) / 0.35, 0.0), 1.0)
                    tongue_geo = open_factor * color_factor
                jaw = 0.0
                tongue_blend = 0.0
                conf = 0.0
                if result.face_blendshapes and result.face_blendshapes[0]:
                    for cat in result.face_blendshapes[0]:
                        if cat.category_name == "jawOpen":
                            jaw = float(cat.score)
                        elif cat.category_name == "tongueOut":
                            tongue_blend = float(cat.score)
                        elif cat.category_name in ("mouthClose",):
                            conf = max(conf, float(cat.score))
                tongue = max(tongue_blend, tongue_geo)
                mouth_open = max(jaw, geo)
                center = to_frame(13) if len(lm) > 13 else None
                msg = {
                    "frame_id": fid,
                    "ts_us": ts_us,
                    "detected": True,
                    "confidence": round(conf, 3),
                    "mouth_open": round(min(max(mouth_open, 0.0), 1.0), 3),
                    "tongue_out": round(min(max(tongue, 0.0), 1.0), 3),
                    "jaw_open": round(jaw, 3),
                    "mouth_geo": round(geo, 3),
                    "pink_ratio": round(pink_ratio, 3),
                    "lip_hw": round(hw, 3),
                    "lips_outer": outer,
                    "lips_inner": inner,
                    "center": center,
                    "roi": [x1, y1, x2, y2],
                    "infer_ms": infer_ms,
                }
                _bump(stats, 0)
                _put_latest(out_queue, msg, stats)
    finally:
        shared.close(unlink=False)
        slot.close(unlink=False)


def face_worker_process(shared_name: str, pose_slot_name: str, model_path: str,
                        out_queue, stats=None, cpu_num_threads: int | None = None):
    from camera_ingest import set_pdeathsig
    set_pdeathsig()
    _run_face_worker(shared_name, pose_slot_name, model_path, out_queue,
                     stats=stats, cpu_num_threads=cpu_num_threads)


def main() -> int:
    ap = argparse.ArgumentParser(description="MediaPipe Face worker (ROI do Pose -> boca/labios)")
    ap.add_argument("--shm-name", required=True)
    ap.add_argument("--pose-slot", required=True)
    ap.add_argument("--model", default="models/face_landmarker.task")
    ap.add_argument("--seconds", type=float, default=0.0)
    args = ap.parse_args()
    if not Path(args.model).exists():
        print(f"[erro] modelo nao encontrado: {args.model}. Rode: .venv/bin/python scripts/get_models.py",
              file=sys.stderr)
        return 1
    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    q = ctx.Queue(maxsize=8)
    stats = ctx.Array("Q", [0, 0])
    proc = ctx.Process(target=face_worker_process,
                       args=(args.shm_name, args.pose_slot, args.model, q, stats),
                       daemon=True)
    proc.start()
    print(f"[face_worker] shm={args.shm_name} slot={args.pose_slot} (Ctrl+C para sair)")
    start = time.monotonic()
    try:
        while proc.is_alive():
            if args.seconds > 0 and time.monotonic() - start >= args.seconds:
                break
            try:
                msg = q.get(timeout=0.5)
                if msg.get("detected"):
                    print(f"[face_worker] det={msg['confidence']} mouth={msg['mouth_open']} "
                          f"infer={msg['infer_ms']:.1f}ms")
            except queue.Empty:
                pass
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
