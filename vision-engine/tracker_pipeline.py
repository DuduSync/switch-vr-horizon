#!/usr/bin/env python3
"""Orquestrador do vision-engine: frame mais recente + Pose (full) + 2 Hand workers +
Face worker (boca) + One Euro em tudo + envio JSON via UDP para o pc-daemon (29740).

Protocolo UDP (docs/architecture.md): pose_world = [[x,y,z,visibility] x33] + extras
(pose_norm suavizado, points das maos, face com labios/mouth_open).
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import queue
import signal
import socket
import struct
import sys
import time
from pathlib import Path

import cv2
import numpy as np

cv2.setNumThreads(1)

from calibration import Calibration
from camera_ingest import HEADER_FMT, LatestFrameCapture, PoseSlot, SharedFrame
from face_worker import LIPS_INNER, LIPS_OUTER, face_worker_process
from filters import OneEuroFilter, OneEuroVec3
from hand_roi_worker import hand_worker_both_process, hand_worker_process
from pose_worker import BODY_JOINTS, pose_worker_process

SEND_MIN_INTERVAL = 1.0 / 60.0
WINDOW_NAME = "SwitchVR Vision (MediaPipe)"
POSE_LINKS = (
    (11, 12), (11, 13), (13, 15), (12, 14), (14, 16),
    (11, 23), (12, 24), (23, 24), (23, 25), (25, 27),
    (24, 26), (26, 28), (27, 31), (28, 32),
    (0, 2), (0, 5), (2, 5), (2, 7), (5, 8), (0, 1), (0, 4),
)
HAND_LINKS = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)


def draw_debug_frame(frame_bgr, payload: dict, extra: str = ""):
    """Desenha esqueleto (pose_norm suavizado), maos (21 pts) e boca (lips) no frame."""
    vis = frame_bgr.copy()
    h, w = vis.shape[:2]
    pose_norm = payload.get("pose_norm") or []
    pts = {}
    for i, lm in enumerate(pose_norm):
        if len(lm) < 4:
            continue
        x = int(float(lm[0]) * w)
        y = int(float(lm[1]) * h)
        vis_conf = float(lm[3])
        pts[i] = (x, y, vis_conf)
        if 0 <= x < w and 0 <= y < h and vis_conf >= 0.25:
            color = (0, 255, 0) if vis_conf >= 0.5 else (0, 140, 255)
            cv2.circle(vis, (x, y), 4, color, -1, cv2.LINE_AA)
    for a, b in POSE_LINKS:
        if a in pts and b in pts and pts[a][2] >= 0.5 and pts[b][2] >= 0.5:
            cv2.line(vis, (pts[a][0], pts[a][1]), (pts[b][0], pts[b][1]), (255, 200, 0), 2, cv2.LINE_AA)

    # Face: contorno externo/interno dos labios + abertura da boca
    face = payload.get("face") or {}
    if face.get("detected"):
        outer = face.get("lips_outer") or []
        inner = face.get("lips_inner") or []
        for poly, color, thick in ((outer, (255, 0, 200), 2), (inner, (0, 220, 255), 1)):
            if len(poly) >= 3:
                arr = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
                cv2.polylines(vis, [arr], True, color, thick, cv2.LINE_AA)
        c = face.get("center")
        if c and len(c) == 2:
            cx, cy = int(c[0]), int(c[1])
            m = float(face.get("mouth_open", 0.0))
            cv2.rectangle(vis, (cx - 30, cy + 18), (cx + 30, cy + 30), (60, 60, 60), 1)
            cv2.rectangle(vis, (cx - 30, cy + 18), (cx - 30 + int(60 * m), cy + 30), (0, 220, 255), -1)
            cv2.putText(vis, f"boca {m:.2f}", (cx - 34, cy + 52),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 220, 255), 1, cv2.LINE_AA)

    # Maos: esqueleto 21 pontos + ROI + barras de curl
    for side, label, color in (("left_hand", "E", (255, 120, 255)), ("right_hand", "D", (0, 220, 255))):
        hd = payload.get(side) or {}
        roi = hd.get("roi")
        if not hd.get("detected"):
            continue
        if roi and len(roi) == 4:
            x1, y1, x2, y2 = [int(v) for v in roi]
            cv2.rectangle(vis, (x1, y1), (x2, y2), color, 1)
            conf = float(hd.get("confidence", 0.0))
            cv2.putText(vis, f"{label} {conf:.2f}", (max(4, x1), max(24, y1 - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)
            curls = hd.get("curl") or []
            for i, c in enumerate(curls[:5]):
                bx = max(4, x1) + i * 14
                by = min(h - 6, y2 + 10 + int((1.0 - float(c)) * 40))
                cv2.rectangle(vis, (bx, by), (bx + 10, min(h - 4, y2 + 50)), color, -1)
        hpts = hd.get("points") or []
        if len(hpts) >= 21:
            for a, b in HAND_LINKS:
                pa = hpts[a]
                pb = hpts[b]
                cv2.line(vis, (int(pa[0]), int(pa[1])), (int(pb[0]), int(pb[1])), color, 2, cv2.LINE_AA)
            for p in hpts[:21]:
                cv2.circle(vis, (int(p[0]), int(p[1])), 3, (255, 255, 255), -1, cv2.LINE_AA)
    cv2.putText(vis, extra, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2, cv2.LINE_AA)
    return vis


def _drain_latest(q, latest):
    got = None
    try:
        while True:
            got = q.get_nowait()
    except queue.Empty:
        pass
    return got if got is not None else latest


def main() -> int:
    def _sigterm(_signum, _frame):
        raise KeyboardInterrupt
    try:
        signal.signal(signal.SIGTERM, _sigterm)
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="Pipeline MediaPipe Pose+Hands+Face -> UDP JSON")
    ap.add_argument("--source", default="0", help="indice webcam, URL RTSP/MJPEG ou arquivo de video")
    ap.add_argument("--frame-shm", default="",
                    help="usa uma SharedFrame existente (ex.: swvr_frame_phone do phone-camera) em vez de abrir camera")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--model-pose", default="models/pose_landmarker_full.task")
    ap.add_argument("--model-hand", default="models/hand_landmarker.task")
    ap.add_argument("--model-face", default="models/face_landmarker.task")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=29740)
    ap.add_argument("--body-height", type=float, default=1.75)
    ap.add_argument("--calib-file", default="calibration.json")
    ap.add_argument("--no-hands", action="store_true")
    ap.add_argument("--no-face", action="store_true")
    ap.add_argument("--show", action="store_true",
                    help="abre janela de preview com o esqueleto MediaPipe desenhado sobre o video (tecla Q fecha)")
    ap.add_argument("--hand-confirm", type=int, default=1,
                    help="frames consecutivos p/ confirmar mao detectada (0/1 desliga; 2 = anti-falso-positivo)")
    ap.add_argument("--publish-overlay", default="",
                    help="publica o frame anotado (esqueleto+ROIs) numa SharedFrame (ex.: swvr_frame_overlay) pro dashboard")
    ap.add_argument("--pose-threads", type=int, default=6,
                    help="threads XNNPACK do PoseLandmarker por worker (0 = default)")
    ap.add_argument("--hand-threads", type=int, default=4,
                    help="threads XNNPACK do HandLandmarker por worker (0 = default)")
    ap.add_argument("--face-threads", type=int, default=2,
                    help="threads XNNPACK do FaceLandmarker (0 = default)")
    ap.add_argument("--delegate", choices=["gpu", "cpu"], default="gpu",
                    help="MediaPipe delegate p/ pose+maos: gpu (RTX/Vulkan via LiteRT) ou cpu")
    ap.add_argument("--face-delegate", choices=["gpu", "cpu"], default="cpu",
                    help="delegate do FaceLandmarker (cpu e' rapido e economiza VRAM/GPU)")
    ap.add_argument("--pose-fps", type=float, default=30.0,
                    help="taxa maxima de inferencia do Pose (0 = sem limite)")
    ap.add_argument("--hand-fps", type=float, default=15.0,
                    help="taxa maxima de inferencia de cada mao (0 = sem limite)")
    ap.add_argument("--face-fps", type=float, default=15.0,
                    help="taxa maxima de inferencia do rosto (0 = sem limite)")
    ap.add_argument("--seconds", type=float, default=0.0, help="tempo de execucao (0 = infinito)")
    ap.add_argument("--max-queue", type=int, default=4)
    args = ap.parse_args()

    if not Path(args.model_pose).exists():
        print(f"[erro] modelo de pose nao encontrado: {args.model_pose}. "
              "Rode: .venv/bin/python scripts/get_models.py", file=sys.stderr)
        return 1
    if not args.no_hands and not Path(args.model_hand).exists():
        print(f"[erro] modelo de mao nao encontrado: {args.model_hand}. "
              "Rode: .venv/bin/python scripts/get_models.py", file=sys.stderr)
        return 1
    if not args.no_face and not Path(args.model_face).exists():
        print(f"[erro] modelo de rosto nao encontrado: {args.model_face}. "
              "Rode: .venv/bin/python scripts/get_models.py", file=sys.stderr)
        return 1

    calib_path = Path(args.calib_file)
    if calib_path.exists():
        calib = Calibration.load(calib_path)
    else:
        calib = Calibration.from_body_height(args.body_height)

    ctx = mp.get_context("spawn")
    tag = f"{time.time_ns()}"
    capture = None
    attached_frame = None
    if args.frame_shm:
        frame_name = args.frame_shm
        try:
            attached_frame = SharedFrame(name=frame_name, create=False)
        except FileNotFoundError:
            print(f"[erro] SharedFrame '{frame_name}' nao existe. Suba o phone-camera/server.py antes.",
                  file=sys.stderr)
            return 1
    else:
        frame_name = f"swvr_frame_{tag}"
        capture = LatestFrameCapture(args.source, args.width, args.height, shared_name=frame_name)
        capture.start()
    slot_name = f"swvr_pose_{tag}"
    pose_slot = PoseSlot(name=slot_name, create=True)
    preview_sf = attached_frame
    if (args.show or args.publish_overlay) and preview_sf is None:
        try:
            preview_sf = SharedFrame(name=frame_name, create=False)
        except FileNotFoundError:
            preview_sf = None
    overlay_writer = None
    if args.publish_overlay:
        try:
            overlay_writer = SharedFrame(name=args.publish_overlay, create=True, max_bytes=1280 * 1280 * 3)
        except FileExistsError:
            stale = SharedFrame(name=args.publish_overlay, create=False)
            stale.close(unlink=True)
            overlay_writer = SharedFrame(name=args.publish_overlay, create=True, max_bytes=1280 * 1280 * 3)

    pose_q = ctx.Queue(maxsize=args.max_queue)
    hand_queues = {"left": ctx.Queue(maxsize=args.max_queue),
                   "right": ctx.Queue(maxsize=args.max_queue)}
    face_q = ctx.Queue(maxsize=args.max_queue)
    stats_pose = ctx.Array("Q", [0, 0])
    stats_hands = {"left": ctx.Array("Q", [0, 0]), "right": ctx.Array("Q", [0, 0])}
    stats_face = ctx.Array("Q", [0, 0])

    procs = []
    pose_proc = ctx.Process(
        target=pose_worker_process,
        args=(frame_name, args.model_pose, pose_q, stats_pose, calib.hip_height, args.pose_threads,
              args.delegate, args.pose_fps),
        daemon=True)
    procs.append(pose_proc)
    if not args.no_hands:
        # Um unico processo/contexto GPU para as duas maos (economiza ~800MB VRAM)
        p = ctx.Process(
            target=hand_worker_both_process,
            args=(frame_name, slot_name, args.model_hand, hand_queues["left"],
                  hand_queues["right"], stats_hands["left"], stats_hands["right"],
                  args.hand_threads, args.delegate, args.hand_fps),
            daemon=True)
        procs.append(p)
    if not args.no_face:
        p = ctx.Process(
            target=face_worker_process,
            args=(frame_name, slot_name, args.model_face, face_q, stats_face, args.face_threads,
                  args.face_delegate, args.face_fps),
            daemon=True)
        procs.append(p)
    for p in procs:
        p.start()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = (args.host, args.port)

    # Filtros One Euro (mais suaves para nao tremer os ossos): corpo 0.8/0.02,
    # punhos 1.2/0.04, cabeca 0.8/0.02, curl 1.5/0.08, landmarks 2D 0.9/0.02.
    body_filters = {k: OneEuroVec3(0.8, 0.02) for k in BODY_JOINTS if not k.endswith("_wrist")}
    wrist_filters = {"left": OneEuroVec3(1.2, 0.04), "right": OneEuroVec3(1.2, 0.04)}
    head_filter = OneEuroVec3(0.8, 0.02)
    curl_filters = {"left": [OneEuroFilter(1.5, 0.08) for _ in range(5)],
                    "right": [OneEuroFilter(1.5, 0.08) for _ in range(5)]}
    pose_filters = [[OneEuroFilter(0.9, 0.02), OneEuroFilter(0.9, 0.02)] for _ in range(33)]
    hand_point_filters = {
        side: [[OneEuroFilter(1.8, 0.04), OneEuroFilter(1.8, 0.04)] for _ in range(21)]
        for side in ("left", "right")
    }
    hand_points_smooth = {"left": [], "right": []}
    face_poly_filters = {"outer": [], "inner": []}
    face_center_filters = [OneEuroFilter(1.5, 0.04), OneEuroFilter(1.5, 0.04)]
    face_mouth_filter = OneEuroFilter(1.5, 0.05)
    face_smooth = {"detected": False, "mouth_open": 0.0, "lips_outer": [], "lips_inner": [], "center": None}
    last_wrist = {"left": [0.0, 0.0, 0.0], "right": [0.0, 0.0, 0.0]}
    last_hand = {"left": None, "right": None}
    last_good_hand = {"left": None, "right": None}
    last_good_t = {"left": 0.0, "right": 0.0}
    hand_streak = {"left": 0, "right": 0}
    face_seen = 0
    face_det = 0

    latest_pose = None
    last_send_t = 0.0
    pose_seen = 0
    frames_sent = 0
    infer_ms_sum = 0.0
    infer_ms_n = 0
    hand_seen = {"left": 0, "right": 0}
    hand_det = {"left": 0, "right": 0}

    def build_hand(side: str, body: dict, t: float) -> dict:
        wrist = body.get(f"{side}_wrist")
        if wrist is None:
            wrist = last_wrist[side]
        else:
            last_wrist[side] = wrist
        msg = last_hand[side]
        if not (msg and msg.get("detected")):
            lg = last_good_hand[side]
            if lg is not None and (time.monotonic() - last_good_t[side]) < 0.25:
                msg = lg
        if msg and msg.get("detected"):
            hand_streak[side] += 1
        else:
            hand_streak[side] = 0
        if msg and msg.get("detected") and hand_streak[side] >= max(1, args.hand_confirm):
            raw = msg.get("curl") or [0.0] * 5
            curl = [curl_filters[side][i].filter(float(raw[i]), t) for i in range(5)]
            return {
                "detected": True,
                "confidence": float(msg.get("confidence", 0.0)),
                "wrist": list(wrist),
                "curl": curl,
                "points": hand_points_smooth[side],
                "roi": msg.get("roi"),
            }
        return {"detected": False, "confidence": 0.0, "wrist": list(wrist), "curl": [0.0] * 5,
                "points": [], "roi": msg.get("roi") if msg and msg.get("detected") else None}

    attached_last_fid = 0
    attached_last_t = time.monotonic()
    attached_fps = 0.0
    if attached_frame is not None:
        try:
            _w, _h, attached_last_fid, _ts = struct.unpack_from(HEADER_FMT, attached_frame.shm.buf, 0)
        except Exception:
            pass
    overlay_last_t = 0.0

    def current_cap_fps() -> float:
        nonlocal attached_last_fid, attached_last_t, attached_fps
        if capture is not None:
            return capture.fps
        if attached_frame is not None:
            try:
                _w, _h, fid, _ts = struct.unpack_from(HEADER_FMT, attached_frame.shm.buf, 0)
                if fid >= attached_last_fid:
                    now_t = time.monotonic()
                    dt = now_t - attached_last_t
                    if dt >= 1.0:
                        attached_fps = max(0.0, (fid - attached_last_fid) / dt)
                        attached_last_fid = fid
                        attached_last_t = now_t
                else:
                    attached_last_fid = fid
                    attached_last_t = time.monotonic()
            except Exception:
                pass
        return attached_fps

    print(f"[pipeline] source={frame_name if args.frame_shm else args.source} "
          f"mode={'shm:' + args.frame_shm if args.frame_shm else 'camera'} udp={args.host}:{args.port} "
          f"hands={'off' if args.no_hands else 'on'} calib_hip={calib.hip_height:.2f} "
          "(Ctrl+C para sair)")

    start = time.monotonic()
    last_stats = start
    win = {"pose": 0, "sent": 0, "infer": 0.0, "infer_n": 0,
           "hand_seen": [0, 0], "hand_det": [0, 0], "drops": 0,
           "face_seen": 0, "face_det": 0}
    last_face = None

    try:
        while True:
            now = time.monotonic()
            if args.seconds > 0 and now - start >= args.seconds:
                break

            new_pose = False
            got_pose = _drain_latest(pose_q, None)
            if got_pose is not None:
                latest_pose = got_pose
                pose_seen += 1
                new_pose = True
                win["pose"] += 1
                win["infer"] += float(got_pose.get("infer_ms", 0.0))
                win["infer_n"] += 1
                if got_pose.get("pose_norm"):
                    try:
                        pose_slot.write(got_pose)
                    except ValueError:
                        pass

            for side in ("left", "right"):
                got_hand = _drain_latest(hand_queues[side], None)
                if got_hand is not None:
                    last_hand[side] = got_hand
                    hand_seen[side] += 1
                    win["hand_seen"][0 if side == "left" else 1] += 1
                    if got_hand.get("detected"):
                        hand_det[side] += 1
                        win["hand_det"][0 if side == "left" else 1] += 1
                        last_good_hand[side] = got_hand
                        last_good_t[side] = time.monotonic()
                        pts = got_hand.get("points") or []
                        roi = got_hand.get("roi")
                        if len(pts) >= 21 and roi and len(roi) == 4:
                            x1, y1, x2, y2 = [float(v) for v in roi]
                            th = time.monotonic()
                            sm = []
                            for k in range(21):
                                fx = x1 + float(pts[k][0]) * (x2 - x1)
                                fy = y1 + float(pts[k][1]) * (y2 - y1)
                                sm.append([
                                    hand_point_filters[side][k][0].filter(fx, th),
                                    hand_point_filters[side][k][1].filter(fy, th),
                                ])
                            hand_points_smooth[side] = sm
                if got_hand is not None and not got_hand.get("detected"):
                    # mantem o ultimo esqueleto por alguns frames para nao piscar
                    pass

            got_face = _drain_latest(face_q, None)
            if got_face is not None:
                last_face = got_face
                face_seen += 1
                win["face_seen"] += 1
                if got_face.get("detected"):
                    face_det += 1
                    win["face_det"] += 1
                    th = time.monotonic()
                    outer = got_face.get("lips_outer") or []
                    inner = got_face.get("lips_inner") or []
                    def _filter_poly(poly, key):
                        fl = face_poly_filters[key]
                        while len(fl) < len(poly):
                            fl.append([OneEuroFilter(1.5, 0.04), OneEuroFilter(1.5, 0.04)])
                        out = []
                        for idx, p in enumerate(poly):
                            out.append([
                                fl[idx][0].filter(float(p[0]), th),
                                fl[idx][1].filter(float(p[1]), th),
                            ])
                        return out
                    center_raw = got_face.get("center")
                    center_s = None
                    if center_raw and len(center_raw) == 2:
                        center_s = [
                            face_center_filters[0].filter(float(center_raw[0]), th),
                            face_center_filters[1].filter(float(center_raw[1]), th),
                        ]
                    face_smooth = {
                        "detected": True,
                        "confidence": got_face.get("confidence", 0.0),
                        "mouth_open": face_mouth_filter.filter(float(got_face.get("mouth_open", 0.0)), th),
                        "lips_outer": _filter_poly(outer, "outer"),
                        "lips_inner": _filter_poly(inner, "inner"),
                        "center": center_s,
                    }
                else:
                    face_smooth = {"detected": False, "mouth_open": 0.0, "lips_outer": [],
                                   "lips_inner": [], "center": None}

            if new_pose and latest_pose is not None:
                raw_body = latest_pose.get("body") or {}
                raw_head = latest_pose.get("head_pos")
                if raw_body.get("left_hip") or raw_body.get("right_hip") or raw_head:
                    t = time.monotonic()
                    if t - last_send_t >= SEND_MIN_INTERVAL - 1e-4:
                        body_out = {}
                        for key in BODY_JOINTS:
                            val = raw_body.get(key)
                            if val is None:
                                body_out[key] = None
                            elif key.endswith("_wrist"):
                                side = "left" if key.startswith("left") else "right"
                                body_out[key] = wrist_filters[side].filter(val, t)
                            else:
                                body_out[key] = body_filters[key].filter(val, t)
                        head_out = head_filter.filter(raw_head, t) if raw_head else None

                        pose_norm = latest_pose.get("pose_norm") or []
                        pose_norm_smooth = []
                        for i, lm in enumerate(pose_norm):
                            if len(lm) >= 4 and i < 33:
                                fx = pose_filters[i][0].filter(float(lm[0]), t)
                                fy = pose_filters[i][1].filter(float(lm[1]), t)
                                pose_norm_smooth.append([fx, fy, float(lm[2]), float(lm[3])])
                            elif len(lm) >= 4:
                                pose_norm_smooth.append([float(v) for v in lm[:4]])
                        pose_world_out = []
                        for i, p in enumerate(latest_pose.get("pose_world") or []):
                            vis = float(pose_norm[i][3]) if i < len(pose_norm) and len(pose_norm[i]) >= 4 else 1.0
                            pose_world_out.append([float(p[0]), float(p[1]), float(p[2]), vis])

                        payload = {
                            "ts_us": int(latest_pose.get("ts_us", time.time_ns() // 1000)),
                            "frame_id": int(latest_pose.get("frame_id", 0)),
                            "head_pos": head_out,
                            "pose_world": pose_world_out,
                            "pose_norm": pose_norm_smooth,
                            "body": body_out,
                            "left_hand": build_hand("left", body_out, t),
                            "right_hand": build_hand("right", body_out, t),
                            "face": face_smooth,
                        }
                        try:
                            sock.sendto(json.dumps(payload, separators=(",", ":")).encode("utf-8"),
                                        dest)
                            frames_sent += 1
                            win["sent"] += 1
                        except OSError:
                            pass
                        last_send_t = t

                        if (args.show or overlay_writer is not None) and preview_sf is not None:
                            got_vis = preview_sf.read()
                            if got_vis is not None:
                                shown = draw_debug_frame(
                                    got_vis[0], payload,
                                    extra=f"pose {latest_pose.get('infer_ms', 0.0):.0f}ms "
                                          f"sent={frames_sent} cap={current_cap_fps():.1f}fps "
                                          f"boca={face_smooth.get('mouth_open', 0.0):.2f}"
                                          if face_smooth.get("detected") else
                                          f"pose {latest_pose.get('infer_ms', 0.0):.0f}ms "
                                          f"sent={frames_sent} cap={current_cap_fps():.1f}fps")
                                if overlay_writer is not None and (t - overlay_last_t) >= 0.033:
                                    try:
                                        overlay_writer.write(shown, int(time.time_ns() // 1000))
                                        overlay_last_t = t
                                    except Exception:
                                        pass
                                if args.show:
                                    try:
                                        cv2.imshow(WINDOW_NAME, shown)
                                        if (cv2.waitKey(1) & 0xFF) == ord("q"):
                                            break
                                    except cv2.error as e:
                                        print(f"[pipeline] preview desativado (sem display?): {e}", file=sys.stderr)
                                        args.show = False

            now = time.monotonic()
            if now - last_stats >= 2.0:
                dt = now - last_stats
                pfps = win["pose"] / dt
                ams = (win["infer"] / win["infer_n"]) if win["infer_n"] else 0.0
                hs = win["hand_seen"]
                hd = win["hand_det"]
                hpct = (100.0 * (hd[0] + hd[1]) / (hs[0] + hs[1])) if (hs[0] + hs[1]) else 0.0
                fpct = (100.0 * win["face_det"] / win["face_seen"]) if win["face_seen"] else 0.0
                drops = stats_pose[1] + stats_hands["left"][1] + stats_hands["right"][1] + stats_face[1]
                print(f"[pipeline] pose_fps={pfps:.1f} infer_ms={ams:.1f} hands_det={hpct:.0f}% "
                      f"face_det={fpct:.0f}% sent={frames_sent} (+{win['sent']}/{dt:.0f}s) drops={drops} "
                      f"cap_fps={current_cap_fps():.1f}")
                win = {"pose": 0, "sent": 0, "infer": 0.0, "infer_n": 0,
                       "hand_seen": [0, 0], "hand_det": [0, 0], "drops": 0,
                       "face_seen": 0, "face_det": 0}
                last_stats = now

            time.sleep(0.001)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            try:
                p.terminate()
                p.join(timeout=2)
            except Exception:
                pass
        if capture is not None:
            capture.close(unlink=True)
        if attached_frame is not None:
            attached_frame.close(unlink=False)
        elif preview_sf is not None:
            preview_sf.close(unlink=False)
        if overlay_writer is not None:
            overlay_writer.close(unlink=True)
        if args.show:
            try:
                cv2.destroyAllWindows()
            except cv2.error:
                pass
        pose_slot.close(unlink=True)
        for q in [pose_q, face_q, *hand_queues.values()]:
            try:
                q.close()
                q.cancel_join_thread()
            except Exception:
                pass
        sock.close()
        print(f"[pipeline] fim: poses={pose_seen} enviados={frames_sent} "
              f"hands_det=L{hand_det['left']}/{hand_seen['left']} R{hand_det['right']}/{hand_seen['right']} "
              f"face_det={face_det}/{face_seen}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
