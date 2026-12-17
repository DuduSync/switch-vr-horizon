#!/usr/bin/env python3
"""Worker MediaPipe Pose Landmarker (Tasks API, VIDEO mode) lendo o frame mais
recente da SharedMemory e publicando 33 landmarks normalizados + world em JSON.

O import do mediapipe e' lazy (dentro do loop do worker) para os testes das
funcoes puras rodarem sem carregar o modelo.
"""

from __future__ import annotations

import argparse
import queue
import sys
import time
from pathlib import Path

import cv2

from camera_ingest import SharedFrame

# Indices MediaPipe Pose dos pontos usados no corpo.
BODY_JOINTS = {
    "left_shoulder": 11,
    "right_shoulder": 12,
    "left_elbow": 13,
    "right_elbow": 14,
    "left_wrist": 15,
    "right_wrist": 16,
    "left_hip": 23,
    "right_hip": 24,
    "left_knee": 25,
    "right_knee": 26,
    "left_ankle": 27,
    "right_ankle": 28,
}
EMPTY_BODY = {k: None for k in BODY_JOINTS}
DEFAULT_HIP_HEIGHT = 0.95


def world_to_openvr(p_m, hip_height: float = DEFAULT_HIP_HEIGHT) -> list[float]:
    """Converte ponto do MediaPipe Pose world (metros, origem no centro dos
    quadris) para OpenVR/SteamVR (Y cima, -Z frente, X direita do usuario).

    A camera e' frontal ao usuario (olhando o corpo de frente): o X da imagem
    aponta para a esquerda do usuario, por isso negamos x. O Y do MediaPipe
    aponta para baixo, entao `hip_height - y` eleva o quadril para a altura
    informada. O Z monocular e' ambiguo; dobramos para o semi-espaco frontal
    (`-abs(z)`). A convencao sera refinada na calibracao T-Pose e caso a
    camera seja traseira/espelhada.
    """
    x, y, z = float(p_m[0]), float(p_m[1]), float(p_m[2])
    return [-x, hip_height - y, -abs(z)]


def _vis(pose_norm, idx: int, default: float = 1.0) -> float:
    if pose_norm and idx < len(pose_norm) and len(pose_norm[idx]) >= 4:
        return float(pose_norm[idx][3])
    return default


def make_body(pose_world, pose_norm, visibility_min: float = 0.5,
              hip_height: float = DEFAULT_HIP_HEIGHT) -> dict:
    """Monta `{"body": {...}, "head_pos": [...]}` em coordenadas OpenVR.

    Landmarks com visibility < visibility_min viram None no body.
    head_pos = media dos olhos (2, 5) em world; fallback nariz (0).
    """
    body = dict(EMPTY_BODY)
    head_pos = None
    if not pose_world or len(pose_world) < 33:
        return {"body": body, "head_pos": head_pos}
    for key, idx in BODY_JOINTS.items():
        if _vis(pose_norm, idx) >= visibility_min and idx < len(pose_world):
            body[key] = world_to_openvr(pose_world[idx], hip_height)
    eyes = [2, 5]
    if all(_vis(pose_norm, i) >= visibility_min for i in eyes):
        ex = (float(pose_world[2][0]) + float(pose_world[5][0])) / 2.0
        ey = (float(pose_world[2][1]) + float(pose_world[5][1])) / 2.0
        ez = (float(pose_world[2][2]) + float(pose_world[5][2])) / 2.0
        head_pos = world_to_openvr((ex, ey, ez), hip_height)
    else:
        head_pos = world_to_openvr(pose_world[0], hip_height)
    return {"body": body, "head_pos": head_pos}


def _to_norm(lm) -> list[float]:
    return [float(lm.x), float(lm.y), float(lm.z), float(getattr(lm, "visibility", 1.0))]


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


def _run_pose_worker(shared_name: str, model_path: str, out_queue, stats=None,
                     hip_height: float = DEFAULT_HIP_HEIGHT, cpu_num_threads: int | None = None,
                     delegate: str = "gpu", max_fps: float = 30.0):
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision

    shared = SharedFrame(name=shared_name, create=False)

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
        return vision.PoseLandmarkerOptions(
            base_options=base_opts,
            running_mode=vision.RunningMode.VIDEO,
            num_poses=1,
        )

    last_fid = 0
    last_ts_ms = -1
    last_proc_t = 0.0
    landmarker = None
    try:
        if delegate == "gpu":
            try:
                landmarker = vision.PoseLandmarker.create_from_options(_make_options(True))
            except Exception as e:
                print(f"[pose_worker] GPU delegate indisponivel ({e}); fallback CPU", flush=True)
        if landmarker is None:
            landmarker = vision.PoseLandmarker.create_from_options(_make_options(False))
        with landmarker:
            while True:
                got = shared.read()
                if got is None:
                    time.sleep(0.002)
                    continue
                frame, fid, ts_us = got
                if fid == last_fid:
                    time.sleep(0.001)
                    continue
                last_fid = fid
                if max_fps and max_fps > 0:
                    now_t = time.monotonic()
                    if now_t - last_proc_t < (1.0 / max_fps) - 0.002:
                        time.sleep(0.001)
                        continue
                    last_proc_t = now_t
                h, w = frame.shape[:2]
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_img = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                ts_ms = max(int(time.monotonic() * 1000), last_ts_ms + 1)
                last_ts_ms = ts_ms
                t0 = time.perf_counter()
                result = landmarker.detect_for_video(mp_img, ts_ms)
                infer_ms = (time.perf_counter() - t0) * 1000.0

                pose_norm = None
                pose_world = None
                body = dict(EMPTY_BODY)
                head_pos = None
                if result.pose_landmarks and result.pose_world_landmarks:
                    pose_norm = [_to_norm(lm) for lm in result.pose_landmarks[0]]
                    pose_world = [[float(lm.x), float(lm.y), float(lm.z)]
                                  for lm in result.pose_world_landmarks[0]]
                    converted = make_body(pose_world, pose_norm, hip_height=hip_height)
                    body = converted["body"]
                    head_pos = converted["head_pos"]

                msg = {
                    "frame_id": fid,
                    "ts_us": int(ts_us),
                    "width": int(w),
                    "height": int(h),
                    "pose_norm": pose_norm,
                    "pose_world": pose_world,
                    "body": body,
                    "head_pos": head_pos,
                    "infer_ms": infer_ms,
                }
                _bump(stats, 0)
                _put_latest(out_queue, msg, stats)
    finally:
        shared.close(unlink=False)


def pose_worker_process(shared_name: str, model_path: str, out_queue, stats=None,
                        hip_height: float = DEFAULT_HIP_HEIGHT, cpu_num_threads: int | None = None,
                        delegate: str = "gpu", max_fps: float = 30.0):
    """Entrypoint multiprocessing do worker de pose."""
    from camera_ingest import set_pdeathsig
    set_pdeathsig()
    cv2.setNumThreads(1)
    _run_pose_worker(shared_name, model_path, out_queue, stats=stats, hip_height=hip_height,
                     cpu_num_threads=cpu_num_threads, delegate=delegate, max_fps=max_fps)


def main() -> int:
    ap = argparse.ArgumentParser(description="MediaPipe Pose worker (SharedMemory -> fila)")
    ap.add_argument("--shm-name", required=True, help="nome da SharedFrame criada pelo camera_ingest")
    ap.add_argument("--model", default="models/pose_landmarker_full.task")
    ap.add_argument("--seconds", type=float, default=0.0, help="tempo de execucao (0 = infinito)")
    args = ap.parse_args()

    if not Path(args.model).exists():
        print(f"[erro] modelo nao encontrado: {args.model}. Rode: .venv/bin/python scripts/get_models.py",
              file=sys.stderr)
        return 1

    import multiprocessing as mp
    ctx = mp.get_context("spawn")
    q = ctx.Queue(maxsize=8)
    stats = ctx.Array("Q", [0, 0])
    proc = ctx.Process(target=pose_worker_process,
                       args=(args.shm_name, args.model, q, stats), daemon=True)
    proc.start()
    print(f"[pose_worker] shm={args.shm_name} model={args.model} (Ctrl+C para sair)")
    start = time.monotonic()
    last_t = start
    last_n = 0
    detected = 0
    try:
        while proc.is_alive():
            now = time.monotonic()
            if args.seconds > 0 and now - start >= args.seconds:
                break
            try:
                msg = q.get(timeout=0.5)
            except queue.Empty:
                if now - last_t >= 1.0:
                    print(f"[pose_worker] fps=0.0 detect=frames={last_n} drops={stats[1]}")
                    last_t = now
                continue
            last_n += 1
            if msg.get("pose_world"):
                detected += 1
            if now - last_t >= 1.0:
                fps = (last_n - 0) / (now - last_t)
                print(f"[pose_worker] fps={fps:.1f} detect={detected}/{last_n} "
                      f"infer_ms={msg['infer_ms']:.1f} drops={stats[1]}")
                detected = 0
                last_t = now
                last_n = 0
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.join(timeout=2)
        print(f"[pose_worker] fim: frames={stats[0]} drops={stats[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
