#!/usr/bin/env python3
"""Debug 3D do esqueleto + mãos (visão UDP JSON ou --demo) antes do SteamVR.

Uso: vision-engine/.venv/bin/python tools/visualize_3d_pose.py [--demo] [--frames N] [--headless] [--save out.png]
Teclas: A/D giram a câmera, Q sai.
"""

import argparse
import json
import math
import socket
import sys
import time

import cv2
import numpy as np

W, H = 960, 600
FOCAL = 520.0
CAM_DIST = 4.0
TARGET = np.array([0.0, 1.0, 0.0])

SKELETON_EDGES = [
    ("left_shoulder", "right_shoulder"),
    ("left_shoulder", "left_elbow"), ("left_elbow", "left_wrist"),
    ("right_shoulder", "right_elbow"), ("right_elbow", "right_wrist"),
    ("left_shoulder", "left_hip"), ("right_shoulder", "right_hip"),
    ("left_hip", "right_hip"),
    ("left_hip", "left_knee"), ("left_knee", "left_ankle"),
    ("right_hip", "right_knee"), ("right_knee", "right_ankle"),
    ("left_shoulder", "neck"), ("right_shoulder", "neck"),
]

COLORS = {
    "left_shoulder": (255, 180, 0), "left_elbow": (255, 180, 0), "left_wrist": (255, 180, 0),
    "left_hip": (255, 180, 0), "left_knee": (255, 180, 0), "left_ankle": (255, 180, 0),
    "right_shoulder": (0, 180, 255), "right_elbow": (0, 180, 255), "right_wrist": (0, 180, 255),
    "right_hip": (0, 180, 255), "right_knee": (0, 180, 255), "right_ankle": (0, 180, 255),
}


def rot_y(p, a):
    c, s = math.cos(a), math.sin(a)
    return np.array([c * p[0] + s * p[2], p[1], -s * p[0] + c * p[2]])


def rot_x(p, a):
    c, s = math.cos(a), math.sin(a)
    return np.array([p[0], c * p[1] - s * p[2], s * p[1] + c * p[2]])


def project(p, yaw, tilt=-0.22):
    """Mundo: X direita, Y cima, Z frente-negativo. Retorna (sx, sy, depth)."""
    v = np.asarray(p, dtype=float) - TARGET
    v = rot_y(v, yaw)
    v = rot_x(v, tilt)  # câmera um pouco acima olhando para baixo
    depth = CAM_DIST - v[2]
    if depth < 0.05:
        depth = 0.05
    sx = W / 2 + FOCAL * v[0] / depth
    sy = H / 2 - FOCAL * v[1] / depth
    return int(round(sx)), int(round(sy)), depth


def get_vec(d, key):
    v = d.get(key) if isinstance(d, dict) else None
    if isinstance(v, (list, tuple)) and len(v) == 3:
        try:
            return [float(v[0]), float(v[1]), float(v[2])]
        except (TypeError, ValueError):
            return None
    return None


def demo_frame(frame_id=0):
    t = frame_id / 30.0
    sw = 0.06 * math.sin(t * 1.5)
    body = {
        "left_shoulder": [0.18 + sw, 1.42, 0.0], "right_shoulder": [-0.18 + sw, 1.42, 0.0],
        "left_elbow": [0.32 + sw, 1.14, -0.12], "right_elbow": [-0.30 + sw, 1.18, -0.10],
        "left_wrist": [0.26 + sw, 0.90, -0.32 + 0.1 * math.sin(t * 2)], "right_wrist": [-0.24 + sw, 0.92, -0.36],
        "left_hip": [0.10 + sw, 0.96, 0.0], "right_hip": [-0.10 + sw, 0.96, 0.0],
        "left_knee": [0.11 + sw, 0.52, -0.02], "right_knee": [-0.11 + sw, 0.52, -0.02],
        "left_ankle": [0.12 + sw, 0.08, 0.0], "right_ankle": [-0.12 + sw, 0.08, 0.0],
    }
    grasp = 0.5 + 0.5 * math.sin(t * 2.0)
    return {
        "ts_us": time.time_ns() // 1000,
        "frame_id": frame_id,
        "head_pos": [sw, 1.62 + 0.02 * math.sin(t * 3), -0.05],
        "body": body,
        "left_hand": {
            "detected": True, "confidence": 0.94, "wrist": body["left_wrist"],
            "curl": [0.1, 0.2 * grasp, 0.8 * grasp, 0.85 * grasp, 0.9 * grasp],
        },
        "right_hand": {
            "detected": True, "confidence": 0.91, "wrist": body["right_wrist"],
            "curl": [0.0, 0.05, 0.1 + 0.7 * grasp, 0.1 + 0.7 * grasp, 0.1 + 0.7 * grasp],
        },
    }


def draw(frame, yaw, fps, source):
    img = np.zeros((H, W, 3), dtype=np.uint8)
    img[:] = (24, 24, 30)
    # chão grid sutil
    for gx in range(-3, 4):
        pts = [project([gx * 0.5, 0.0, gz * 0.5], yaw) for gz in range(-3, 4)]
        for a, b in zip(pts, pts[1:]):
            cv2.line(img, a[:2], b[:2], (45, 45, 55), 1)
    for gz in range(-3, 4):
        pts = [project([gx * 0.5, 0.0, gz * 0.5], yaw) for gx in range(-3, 4)]
        for a, b in zip(pts, pts[1:]):
            cv2.line(img, a[:2], b[:2], (45, 45, 55), 1)

    body = frame.get("body") or {}
    if not isinstance(body, dict):
        body = {}
    pts = {}
    for k, v in body.items():
        vec = get_vec(body, k)
        if vec is not None:
            pts[k] = project(vec, yaw)

    head_pos = get_vec(frame, "head_pos")
    if head_pos is not None:
        # "neck" como midpoint dos ombros, ou ponto abaixo da cabeça
        if "left_shoulder" in pts and "right_shoulder" in pts:
            ls, rs = get_vec(body, "left_shoulder"), get_vec(body, "right_shoulder")
            pts["neck"] = project([(ls[0] + rs[0]) / 2, (ls[1] + rs[1]) / 2, (ls[2] + rs[2]) / 2], yaw)

    for a, b in SKELETON_EDGES:
        if a in pts and b in pts:
            cv2.line(img, pts[a][:2], pts[b][:2], (190, 190, 200), 2)
    if "neck" in pts and head_pos is not None:
        hp = project(head_pos, yaw)
        cv2.line(img, pts["neck"][:2], hp[:2], (190, 190, 200), 2)
    for k, (sx, sy, _) in pts.items():
        if k == "neck":
            continue
        color = COLORS.get(k, (200, 200, 200))
        cv2.circle(img, (sx, sy), 5, color, -1)
        cv2.putText(img, k, (sx + 6, sy - 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35, color, 1, cv2.LINE_AA)
    if head_pos is not None:
        hp = project(head_pos, yaw)
        cv2.circle(img, hp[:2], 10, (0, 255, 120), 2)
        cv2.putText(img, "head", (hp[0] + 12, hp[1]), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 120), 1, cv2.LINE_AA)

    # Mãos: wrist + 5 barras de curl
    for side, color in (("left_hand", (255, 120, 255)), ("right_hand", (120, 255, 255))):
        h = frame.get(side)
        if not isinstance(h, dict):
            continue
        wrist = get_vec(h, "wrist")
        detected = bool(h.get("detected", False))
        conf = float(h.get("confidence", 0.0) or 0.0)
        if wrist is not None:
            wx, wy, _ = project(wrist, yaw)
            cv2.circle(img, (wx, wy), 8 if detected else 5, color if detected else (110, 110, 110), -1 if detected else 1)
            curl = h.get("curl")
            if isinstance(curl, list):
                bx, by = wx + 14, wy - 46
                cv2.putText(img, f"{side} {conf:.2f}", (bx, by - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1, cv2.LINE_AA)
                for i, c in enumerate(curl[:5]):
                    try:
                        cv = max(0.0, min(1.0, float(c)))
                    except (TypeError, ValueError):
                        cv = 0.0
                    x0 = bx + i * 12
                    y0, y1 = by, by + 36
                    cv2.rectangle(img, (x0, y0), (x0 + 8, y1), (60, 60, 70), 1)
                    fill = int(round(36 * cv))
                    col = (int(255 * cv), int(255 * (1 - cv)), 80)
                    cv2.rectangle(img, (x0 + 1, y1 - fill), (x0 + 7, y1 - 1), col, -1)

    cv2.putText(img, f"src={source}  fps={fps:5.1f}  yaw={math.degrees(yaw):6.1f}deg  frame={frame.get('frame_id', '-')}",
                (10, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (230, 230, 230), 1, cv2.LINE_AA)
    cv2.putText(img, "A/D: girar  Q: sair", (10, H - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (150, 150, 160), 1, cv2.LINE_AA)
    return img


def main():
    ap = argparse.ArgumentParser(description="Debug 3D do esqueleto + mãos (visão UDP JSON / demo)")
    ap.add_argument("--port", type=int, default=29740)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--demo", action="store_true", help="gera dados sintéticos sem rede")
    ap.add_argument("--frames", type=int, default=0, help="roda N frames e sai (0 = infinito)")
    ap.add_argument("--headless", action="store_true", help="não abre janela")
    ap.add_argument("--save", default="", help="salva último frame em PNG")
    args = ap.parse_args()

    sock = None
    if not args.demo:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((args.bind, args.port))
        sock.setblocking(False)
        print(f"[viz3d] escutando UDP {args.bind}:{args.port}")
    else:
        print("[viz3d] modo demo")

    show = not args.headless
    show_failed = False
    yaw = 0.0
    frame = None
    demo_id = 0
    n = 0
    fps = 0.0
    last_frame_t = time.perf_counter()
    last_update = time.perf_counter()
    last = None

    try:
        while True:
            if args.frames > 0 and n >= args.frames:
                break

            if sock is not None:
                got = None
                while True:
                    try:
                        data, _ = sock.recvfrom(65536)
                    except BlockingIOError:
                        break
                    except OSError:
                        break
                    try:
                        got = json.loads(data.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                if got is not None:
                    frame = got
            else:
                frame = demo_frame(demo_id)
                demo_id += 1

            now = time.perf_counter()
            if frame is not None:
                if frame is not last:
                    dt = now - last_frame_t
                    if dt > 0:
                        fps = 0.85 * fps + 0.15 * (1.0 / dt) if fps > 0 else 1.0 / dt
                    last_frame_t = now
                    last = frame
                img = draw(frame, yaw, fps, "demo" if args.demo else "udp")
                n += 1
            else:
                img = np.zeros((H, W, 3), dtype=np.uint8)
                img[:] = (24, 24, 30)
                cv2.putText(img, f"aguardando visao UDP {args.bind}:{args.port}...",
                            (20, H // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (200, 200, 200), 1, cv2.LINE_AA)
                n += 1

            if show and not show_failed:
                try:
                    cv2.imshow("SwitchVR-Horizon - 3D Pose Debug", img)
                    key = cv2.waitKey(1) & 0xFF
                    if key == ord("q"):
                        break
                    if key in (ord("a"), ord("A")):
                        yaw += 0.1
                    if key in (ord("d"), ord("D")):
                        yaw -= 0.1
                except cv2.error as e:
                    show_failed = True
                    print(f"[viz3d] imshow indisponível (sem display?): {e} — continuando sem janela", file=sys.stderr)

            if args.demo:
                time.sleep(1.0 / 30.0)
            else:
                time.sleep(0.01)
    except KeyboardInterrupt:
        pass
    finally:
        if sock is not None:
            sock.close()
        if args.save and img is not None:
            ok = cv2.imwrite(args.save, img)
            print(f"[viz3d] salvo {args.save} ({'ok' if ok else 'falhou'})")
        if not args.headless and not show_failed:
            try:
                cv2.destroyAllWindows()
            except cv2.error:
                pass
        print(f"[viz3d] fim: {n} frames, {fps:.1f} fps")
    return 0


if __name__ == "__main__":
    sys.exit(main())
