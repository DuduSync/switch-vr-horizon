#!/usr/bin/env python3
"""Worker MediaPipe Hand Landmarker via Smart Crop ROI (spec 6.2/6.3).

Le a ultima pose do PoseSlot, calcula o ROI quadrado ao redor da mao do seu
lado no frame mais recente, redimensiona para 256x256 e roda o HandLandmarker
em IMAGE mode. Helpers de ROI e finger curl sao puros (testaveis sem modelo).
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

# Pose: punho 15/16 e dedo indicador 19/20 (17/18 pinky, 21/22 thumb).
HAND_ROI_JOINTS = {"left": (15, 19), "right": (16, 20)}
# Cadeias (mcp, pip, dip, tip) + theta_max (rad): polegar 1.8, demais 2.6.
FINGER_CHAINS = (
    (1, 2, 3, 4, 1.8),      # thumb
    (5, 6, 7, 8, 2.6),      # index
    (9, 10, 11, 12, 2.6),   # middle
    (13, 14, 15, 16, 2.6),  # ring
    (17, 18, 19, 20, 2.6),  # pinky
)


def compute_hand_roi(wrist_norm, tip_norm, frame_w: int, frame_h: int,
                     min_side: int = 160, max_side: int = 384):
    """ROI quadrado (x1, y1, x2, y2) em pixels a partir do punho e da ponta do
    indicador normalizados [0..1]. Retorna None se invalido."""
    if frame_w <= 0 or frame_h <= 0:
        return None
    if wrist_norm is None or tip_norm is None or len(wrist_norm) < 2 or len(tip_norm) < 2:
        return None
    try:
        wx = float(wrist_norm[0]) * frame_w
        wy = float(wrist_norm[1]) * frame_h
        tx = float(tip_norm[0]) * frame_w
        ty = float(tip_norm[1]) * frame_h
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (wx, wy, tx, ty)):
        return None
    if tx == wx and ty == wy:
        return None
    cx = wx + 0.35 * (tx - wx)
    cy = wy + 0.35 * (ty - wy)
    dist = math.hypot(tx - wx, ty - wy)
    side = min(max(2.6 * dist, float(min_side)), float(max_side))
    side = min(side, float(frame_w), float(frame_h))
    side_i = max(1, int(round(side)))
    x1 = int(round(cx - side_i / 2.0))
    y1 = int(round(cy - side_i / 2.0))
    x1 = min(max(x1, 0), frame_w - side_i)
    y1 = min(max(y1, 0), frame_h - side_i)
    return (x1, y1, x1 + side_i, y1 + side_i)


def extract_hand_roi(pose_norm, side: str, frame_w: int, frame_h: int,
                     visibility_min: float = 0.25):
    """ROI da mao `side` usando landmarks do Pose (punho + cotovelo/indicador).

    Da prioridade ao antebraco (cotovelo->punho) porque o ponto do indicador do
    Pose costuma variar/errar quando a mao inclina; se so houver indicador usa a
    formula original. Caixa generosa para o HandLandmarker achar a mao mesmo
    inclinada.
    """
    if not pose_norm or side not in HAND_ROI_JOINTS:
        return None
    wi, ti = HAND_ROI_JOINTS[side]
    ei = 13 if side == "left" else 14
    need = max(wi, ti, ei)
    if len(pose_norm) <= need:
        return None
    wrist = pose_norm[wi]
    if len(wrist) < 4 or float(wrist[3]) < visibility_min:
        return None
    try:
        wx = float(wrist[0]) * frame_w
        wy = float(wrist[1]) * frame_h
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(wx) and math.isfinite(wy)):
        return None

    elbow_ok = False
    ex = ey = 0.0
    ep = pose_norm[ei]
    if len(ep) >= 4 and float(ep[3]) >= visibility_min:
        ex, ey = float(ep[0]) * frame_w, float(ep[1]) * frame_h
        if math.hypot(wx - ex, wy - ey) >= 8.0:
            elbow_ok = True

    tip_ok = False
    tx = ty = 0.0
    tp = pose_norm[ti]
    if len(tp) >= 4 and float(tp[3]) >= visibility_min:
        tx, ty = float(tp[0]) * frame_w, float(tp[1]) * frame_h
        if math.hypot(tx - wx, ty - wy) >= 2.0:
            tip_ok = True

    if elbow_ok:
        # continua a direcao do antebraco alem do punho; caixa cobre mao inteira
        dx, dy = wx - ex, wy - ey
        forearm = math.hypot(dx, dy)
        cx = wx + 0.30 * dx
        cy = wy + 0.30 * dy
        side_px = max(1.9 * forearm, 200.0)
    elif tip_ok:
        cx = wx + 0.35 * (tx - wx)
        cy = wy + 0.35 * (ty - wy)
        side_px = 2.6 * math.hypot(tx - wx, ty - wy)
    else:
        return None

    side_px = min(max(side_px, 180.0), 448.0)
    side_px = min(side_px, float(frame_w), float(frame_h))
    if side_px < 16:
        return None
    side_i = max(1, int(round(side_px)))
    x1 = int(round(cx - side_i / 2.0))
    y1 = int(round(cy - side_i / 2.0))
    x1 = min(max(x1, 0), max(0, frame_w - side_i))
    y1 = min(max(y1, 0), max(0, frame_h - side_i))
    return (x1, y1, min(frame_w, x1 + side_i), min(frame_h, y1 + side_i))


def _pt(p):
    return (float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)


def _angle(u, v) -> float:
    nu = math.sqrt(u[0] * u[0] + u[1] * u[1] + u[2] * u[2])
    nv = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if nu < 1e-9 or nv < 1e-9:
        return 0.0
    cosang = (u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) / (nu * nv)
    return math.acos(max(-1.0, min(1.0, cosang)))


def finger_curls(lm21) -> list[float]:
    """Curl normalizado [thumb, index, middle, ring, pinky] em 0..1.

    Usa os 3 vetores de falange de cada dedo: (theta12 + theta23) / theta_max.
    Deve receber world landmarks (metros) quando disponiveis.
    """
    if not lm21 or len(lm21) < 21:
        return [0.0] * 5
    out = []
    for a, b, c, d, tmax in FINGER_CHAINS:
        pa, pb, pc, pd = _pt(lm21[a]), _pt(lm21[b]), _pt(lm21[c]), _pt(lm21[d])
        v1 = (pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2])
        v2 = (pc[0] - pb[0], pc[1] - pb[1], pc[2] - pb[2])
        v3 = (pd[0] - pc[0], pd[1] - pc[1], pd[2] - pc[2])
        theta = _angle(v1, v2) + _angle(v2, v3)
        out.append(max(0.0, min(1.0, theta / tmax)))
    return out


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


def _not_detected(side: str, fid: int, ts_us: int, roi, infer_ms: float = 0.0) -> dict:
    return {
        "side": side,
        "frame_id": int(fid),
        "ts_us": int(ts_us),
        "detected": False,
        "confidence": 0.0,
        "curl": [0.0] * 5,
        "points": [],
        "roi": list(roi) if roi is not None else None,
        "infer_ms": float(infer_ms),
    }


def _run_hand_worker(shared_name: str, pose_slot_name: str, model_path: str,
                     side: str, out_queue, stats=None, cpu_num_threads: int | None = None,
                     delegate: str = "gpu", max_fps: float = 15.0):
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    shared = SharedFrame(name=shared_name, create=False)
    slot = PoseSlot(name=pose_slot_name, create=False)

    def _make_options(use_gpu: bool):
        if use_gpu:
            base_opts = mp_python.BaseOptions(
                model_asset_path=model_path,
                delegate=mp_python.BaseOptions.Delegate.GPU,
            )
        elif cpu_num_threads:
            base_opts = mp_python.BaseOptions(model_asset_path=model_path, cpu_num_threads=int(cpu_num_threads))
        else:
            base_opts = mp_python.BaseOptions(model_asset_path=model_path)
        return vision.HandLandmarkerOptions(
            base_options=base_opts,
            running_mode=vision.RunningMode.IMAGE,
            num_hands=1,
            min_hand_detection_confidence=0.15,
            min_hand_presence_confidence=0.15,
            min_tracking_confidence=0.15,
        )

    last_fid = 0
    last_roi = None
    last_roi_t = 0.0
    retry_phase = 0
    last_proc_t = 0.0
    last_retry_t = 0.0
    landmarker = None
    try:
        if delegate == "gpu":
            try:
                landmarker = vision.HandLandmarker.create_from_options(_make_options(True))
            except Exception as e:
                print(f"[hand_worker:{side}] GPU delegate indisponivel ({e}); fallback CPU", flush=True)
        if landmarker is None:
            landmarker = vision.HandLandmarker.create_from_options(_make_options(False))
        with landmarker:
            while True:
                pose = slot.read()
                if not pose or not pose.get("pose_norm"):
                    time.sleep(0.005)
                    continue
                fid = int(pose.get("frame_id") or 0)
                if fid == 0 or fid == last_fid:
                    time.sleep(0.002)
                    continue
                last_fid = fid
                if max_fps and max_fps > 0:
                    now_t = time.monotonic()
                    if now_t - last_proc_t < (1.0 / max_fps) - 0.002:
                        time.sleep(0.002)
                        continue
                    last_proc_t = now_t
                ts_us = int(pose.get("ts_us") or time.time_ns() // 1000)
                w = int(pose.get("width") or 0)
                h = int(pose.get("height") or 0)
                roi = extract_hand_roi(pose["pose_norm"], side, w, h)
                now = time.monotonic()
                if roi is not None:
                    last_roi = roi
                    last_roi_t = now
                elif last_roi is not None and (now - last_roi_t) < 0.35:
                    # pose perdeu o punho por um instante: mantem o ultimo ROI
                    roi = last_roi
                if roi is None:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(side, fid, ts_us, None), stats)
                    continue

                got = None
                deadline = time.monotonic() + 0.05
                while time.monotonic() < deadline:
                    candidate = shared.read()
                    if candidate is not None:
                        frame0, f0, _ = candidate
                        if f0 >= fid and frame0.shape[1] == w and frame0.shape[0] == h:
                            got = frame0
                            break
                    time.sleep(0.002)
                if got is None:
                    _bump(stats, 0)
                    _put_latest(out_queue, _not_detected(side, fid, ts_us, roi), stats)
                    continue

                def _infer(r, rot_code=0):
                    x1, y1, x2, y2 = r
                    crop = got[y1:y2, x1:x2]
                    if crop.size == 0:
                        return None, 0.0
                    if rot_code == 90:
                        crop = cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
                    elif rot_code == 180:
                        crop = cv2.rotate(crop, cv2.ROTATE_180)
                    elif rot_code == 270:
                        crop = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
                    crop256 = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LINEAR)
                    rgb = cv2.cvtColor(crop256, cv2.COLOR_BGR2RGB)
                    mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                    t0 = time.perf_counter()
                    res = landmarker.detect(mp_img)
                    return res, (time.perf_counter() - t0) * 1000.0

                result, infer_ms = _infer(roi, 0)
                used_roi = roi
                used_rot = 0
                # Se falhou: tenta ROI 1.4x maior rotacionando (cicla 180/90/270/0 a
                # cada frame com falha) -- detecta mao inclinada/segurando celular
                # sem gastar 8 inferencias por frame.
                if result is None or not result.hand_landmarks:
                    x1, y1, x2, y2 = roi
                    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                    side_e = min(max((x2 - x1) * 1.4, 220.0), 480.0)
                    nx1 = int(max(0, round(cx - side_e / 2.0)))
                    ny1 = int(max(0, round(cy - side_e / 2.0)))
                    nx2 = int(min(w, nx1 + side_e))
                    ny2 = int(min(h, ny1 + side_e))
                    nx1 = max(0, nx2 - int(side_e))
                    ny1 = max(0, ny2 - int(side_e))
                    now_retry = time.monotonic()
                    if nx2 - nx1 >= 32 and ny2 - ny1 >= 32 and now_retry - last_retry_t >= 0.07:
                        last_retry_t = now_retry
                        rot_cycle = (180, 90, 270, 0)
                        rot_code = rot_cycle[retry_phase % len(rot_cycle)]
                        retry_phase += 1
                        res2, ms2 = _infer((nx1, ny1, nx2, ny2), rot_code)
                        infer_ms += ms2
                        if res2 is not None and res2.hand_landmarks:
                            result = res2
                            used_roi = (nx1, ny1, nx2, ny2)
                            used_rot = rot_code
                if result is not None and result.hand_landmarks:
                    last_roi = used_roi
                    last_roi_t = time.monotonic()

                x1, y1, x2, y2 = used_roi

                if result is not None and result.hand_landmarks:
                    norm_lm = result.hand_landmarks[0]
                    world_lm = (result.hand_world_landmarks[0]
                                if result.hand_world_landmarks else norm_lm)
                    curl = finger_curls([(p.x, p.y, p.z) for p in world_lm])
                    points = []
                    for p in norm_lm[:21]:
                        px, py = float(p.x), float(p.y)
                        # desfaz a rotacao aplicada no crop para voltar ao crop original
                        if used_rot == 90:
                            px, py = py, 1.0 - px
                        elif used_rot == 180:
                            px, py = 1.0 - px, 1.0 - py
                        elif used_rot == 270:
                            px, py = 1.0 - py, px
                        points.append([round(px, 4), round(py, 4)])
                    conf = 0.0
                    if result.handedness and result.handedness[0]:
                        conf = float(result.handedness[0][0].score)
                    if conf < 0.25:
                        msg = _not_detected(side, fid, ts_us, used_roi, infer_ms)
                    else:
                        msg = {
                            "side": side,
                            "frame_id": fid,
                            "ts_us": ts_us,
                            "detected": True,
                            "confidence": conf,
                            "curl": curl,
                            "points": points,
                            "roi": [x1, y1, x2, y2],
                            "infer_ms": infer_ms,
                        }
                else:
                    msg = _not_detected(side, fid, ts_us, used_roi, infer_ms)
                _bump(stats, 0)
                _put_latest(out_queue, msg, stats)
    finally:
        shared.close(unlink=False)
        slot.close(unlink=False)


def _run_hand_worker_both(shared_name: str, pose_slot_name: str, model_path: str,
                          left_queue, right_queue, left_stats, right_stats,
                          cpu_num_threads: int | None = None, delegate: str = "gpu",
                          max_fps: float = 15.0):
    """Um unico HandLandmarker (1 contexto GPU) processa as duas maos em sequencia.

    Economiza ~800 MB de VRAM e um processo em relacao a dois workers separados.
    """
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    shared = SharedFrame(name=shared_name, create=False)
    slot = PoseSlot(name=pose_slot_name, create=False)

    def _make_options(use_gpu: bool):
        if use_gpu:
            base_opts = mp_python.BaseOptions(
                model_asset_path=model_path,
                delegate=mp_python.BaseOptions.Delegate.GPU,
            )
        elif cpu_num_threads:
            base_opts = mp_python.BaseOptions(model_asset_path=model_path, cpu_num_threads=int(cpu_num_threads))
        else:
            base_opts = mp_python.BaseOptions(model_asset_path=model_path)
        return vision.HandLandmarkerOptions(
            base_options=base_opts,
            running_mode=vision.RunningMode.IMAGE,
            num_hands=1,
            min_hand_detection_confidence=0.15,
            min_hand_presence_confidence=0.15,
            min_tracking_confidence=0.15,
        )

    landmarker = None
    if delegate == "gpu":
        try:
            landmarker = vision.HandLandmarker.create_from_options(_make_options(True))
        except Exception as e:
            print(f"[hand_worker:both] GPU delegate indisponivel ({e}); fallback CPU", flush=True)
    if landmarker is None:
        landmarker = vision.HandLandmarker.create_from_options(_make_options(False))

    states = {
        "left": {"roi": None, "roi_t": 0.0, "phase": 0, "retry_t": 0.0},
        "right": {"roi": None, "roi_t": 0.0, "phase": 0, "retry_t": 0.0},
    }
    queues = {"left": (left_queue, left_stats), "right": (right_queue, right_stats)}
    last_fid = 0
    last_proc_t = 0.0
    try:
        with landmarker:
            while True:
                pose = slot.read()
                if not pose or not pose.get("pose_norm"):
                    time.sleep(0.005)
                    continue
                fid = int(pose.get("frame_id") or 0)
                if fid == 0 or fid == last_fid:
                    time.sleep(0.002)
                    continue
                last_fid = fid
                if max_fps and max_fps > 0:
                    now_t = time.monotonic()
                    if now_t - last_proc_t < (1.0 / max_fps) - 0.002:
                        time.sleep(0.002)
                        continue
                    last_proc_t = now_t
                ts_us = int(pose.get("ts_us") or time.time_ns() // 1000)
                w = int(pose.get("width") or 0)
                h = int(pose.get("height") or 0)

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

                for side in ("left", "right"):
                    stt = states[side]
                    q, st = queues[side]
                    roi = extract_hand_roi(pose["pose_norm"], side, w, h)
                    now = time.monotonic()
                    if roi is not None:
                        stt["roi"] = roi
                        stt["roi_t"] = now
                    elif stt["roi"] is not None and (now - stt["roi_t"]) < 0.35:
                        roi = stt["roi"]
                    if roi is None or got is None:
                        _bump(st, 0)
                        _put_latest(q, _not_detected(side, fid, ts_us, roi), st)
                        continue

                    def _infer(r, rot_code=0):
                        x1, y1, x2, y2 = r
                        crop = got[y1:y2, x1:x2]
                        if crop.size == 0:
                            return None, 0.0
                        if rot_code == 90:
                            crop = cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE)
                        elif rot_code == 180:
                            crop = cv2.rotate(crop, cv2.ROTATE_180)
                        elif rot_code == 270:
                            crop = cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE)
                        crop256 = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LINEAR)
                        mp_img = mp.Image(image_format=mp.ImageFormat.SRGB,
                                          data=cv2.cvtColor(crop256, cv2.COLOR_BGR2RGB))
                        t0 = time.perf_counter()
                        res = landmarker.detect(mp_img)
                        return res, (time.perf_counter() - t0) * 1000.0

                    result, infer_ms = _infer(roi, 0)
                    used_roi, used_rot = roi, 0
                    if result is None or not result.hand_landmarks:
                        x1, y1, x2, y2 = roi
                        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                        side_e = min(max((x2 - x1) * 1.4, 220.0), 480.0)
                        nx1 = int(max(0, round(cx - side_e / 2.0)))
                        ny1 = int(max(0, round(cy - side_e / 2.0)))
                        nx2 = int(min(w, nx1 + side_e))
                        ny2 = int(min(h, ny1 + side_e))
                        nx1 = max(0, nx2 - int(side_e))
                        ny1 = max(0, ny2 - int(side_e))
                        now_retry = time.monotonic()
                        if (nx2 - nx1 >= 32 and ny2 - ny1 >= 32 and
                                now_retry - stt["retry_t"] >= 0.07):
                            stt["retry_t"] = now_retry
                            rot_cycle = (180, 90, 270, 0)
                            rot_code = rot_cycle[stt["phase"] % len(rot_cycle)]
                            stt["phase"] += 1
                            res2, ms2 = _infer((nx1, ny1, nx2, ny2), rot_code)
                            infer_ms += ms2
                            if res2 is not None and res2.hand_landmarks:
                                result = res2
                                used_roi = (nx1, ny1, nx2, ny2)
                                used_rot = rot_code
                    if result is not None and result.hand_landmarks:
                        stt["roi"] = used_roi
                        stt["roi_t"] = time.monotonic()
                        x1, y1, x2, y2 = used_roi
                        norm_lm = result.hand_landmarks[0]
                        world_lm = (result.hand_world_landmarks[0]
                                    if result.hand_world_landmarks else norm_lm)
                        curl = finger_curls([(p.x, p.y, p.z) for p in world_lm])
                        points = []
                        for p in norm_lm[:21]:
                            px, py = float(p.x), float(p.y)
                            if used_rot == 90:
                                px, py = py, 1.0 - px
                            elif used_rot == 180:
                                px, py = 1.0 - px, 1.0 - py
                            elif used_rot == 270:
                                px, py = 1.0 - py, px
                            points.append([round(px, 4), round(py, 4)])
                        conf = 0.0
                        if result.handedness and result.handedness[0]:
                            conf = float(result.handedness[0][0].score)
                        if conf < 0.25:
                            msg = _not_detected(side, fid, ts_us, used_roi, infer_ms)
                        else:
                            msg = {
                                "side": side,
                                "frame_id": fid,
                                "ts_us": ts_us,
                                "detected": True,
                                "confidence": conf,
                                "curl": curl,
                                "points": points,
                                "roi": [x1, y1, x2, y2],
                                "infer_ms": infer_ms,
                            }
                    else:
                        msg = _not_detected(side, fid, ts_us, used_roi, infer_ms)
                    _bump(st, 0)
                    _put_latest(q, msg, st)
    finally:
        shared.close(unlink=False)
        slot.close(unlink=False)


def hand_worker_both_process(shared_name: str, pose_slot_name: str, model_path: str,
                             left_queue, right_queue, left_stats=None, right_stats=None,
                             cpu_num_threads: int | None = None, delegate: str = "gpu",
                             max_fps: float = 15.0):
    from camera_ingest import set_pdeathsig
    set_pdeathsig()
    cv2.setNumThreads(1)
    _run_hand_worker_both(shared_name, pose_slot_name, model_path, left_queue, right_queue,
                          left_stats, right_stats, cpu_num_threads=cpu_num_threads,
                          delegate=delegate, max_fps=max_fps)


def hand_worker_process(shared_name: str, pose_slot_name: str, model_path: str,
                        side: str, out_queue, stats=None, cpu_num_threads: int | None = None,
                        delegate: str = "gpu", max_fps: float = 15.0):
    """Entrypoint multiprocessing do worker de mao (side = 'left'/'right')."""
    from camera_ingest import set_pdeathsig
    set_pdeathsig()
    cv2.setNumThreads(1)
    _run_hand_worker(shared_name, pose_slot_name, model_path, side, out_queue, stats=stats,
                     cpu_num_threads=cpu_num_threads, delegate=delegate, max_fps=max_fps)


def main() -> int:
    ap = argparse.ArgumentParser(description="MediaPipe Hand worker (ROI do Pose -> fila)")
    ap.add_argument("--shm-name", required=True)
    ap.add_argument("--pose-slot", required=True)
    ap.add_argument("--model", default="models/hand_landmarker.task")
    ap.add_argument("--side", choices=["left", "right"], default="right")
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
    proc = ctx.Process(target=hand_worker_process,
                       args=(args.shm_name, args.pose_slot, args.model, args.side, q, stats),
                       daemon=True)
    proc.start()
    print(f"[hand_worker:{args.side}] shm={args.shm_name} slot={args.pose_slot} (Ctrl+C para sair)")
    start = time.monotonic()
    last_t = start
    n = 0
    det = 0
    try:
        while proc.is_alive():
            now = time.monotonic()
            if args.seconds > 0 and now - start >= args.seconds:
                break
            try:
                msg = q.get(timeout=0.5)
            except queue.Empty:
                continue
            n += 1
            if msg.get("detected"):
                det += 1
            if now - last_t >= 1.0:
                pct = (100.0 * det / n) if n else 0.0
                print(f"[hand_worker:{args.side}] fps={n / (now - last_t):.1f} "
                      f"detect={pct:.0f}% infer_ms={msg['infer_ms']:.1f} drops={stats[1]}")
                n = 0
                det = 0
                last_t = now
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.join(timeout=2)
        print(f"[hand_worker:{args.side}] fim: frames={stats[0]} drops={stats[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
