#!/usr/bin/env python3
"""Captura de camera (webcam/RTSP/MJPEG/arquivo) sempre descartando frames antigos,
publicando o frame mais recente em SharedMemory para os workers MediaPipe.

IPC:
- SharedFrame: header "<IIQQ" (width, height, frame_id, ts_us) em 64 bytes + pixels BGR crus.
- PoseSlot:   header "<I" (tamanho do JSON) em 64 bytes + JSON UTF-8 (ultima pose do worker).
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import threading
import time
from multiprocessing import shared_memory

import cv2
import numpy as np

if "OPENCV_FFMPEG_CAPTURE_OPTIONS" not in os.environ:
    # Baixa latencia para RTSP/MJPEG e evita buffer acumulado.
    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay|threads;1"

HEADER_FMT = "<IIQQ"  # width, height, frame_id, ts_us
HEADER_SIZE = 64
POSE_HEADER_FMT = "<I"
POSE_HEADER_SIZE = 64
POSE_MAX_BYTES = 256 * 1024


def set_pdeathsig():
    """Garante que workers multiprocessing morram junto com o processo pai (Linux)."""
    try:
        import ctypes
        import signal as _signal
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, _signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:
        pass


class SharedFrame:
    def __init__(self, name: str | None = None, create: bool = False, max_bytes: int = 1920 * 1080 * 3):
        if create:
            if name is None:
                name = f"swvr_frame_{os.getpid()}"
            self.shm = shared_memory.SharedMemory(name=name, create=True, size=max_bytes + HEADER_SIZE)
            self.shm.buf[:HEADER_SIZE] = bytes(HEADER_SIZE)
            self.capacity = max_bytes
        else:
            # track=False: quem anexou nao e dono; nao deixa o resource_tracker
            # desvincular a SharedMemory quando este processo sair.
            try:
                self.shm = shared_memory.SharedMemory(name=name, track=False)
            except TypeError:
                self.shm = shared_memory.SharedMemory(name=name)
            self.capacity = len(self.shm.buf) - HEADER_SIZE
        self.name = self.shm.name
        self._writer_fid = 0

    def write(self, frame_bgr: np.ndarray, ts_us: int) -> int:
        h, w = frame_bgr.shape[:2]
        data = np.ascontiguousarray(frame_bgr).reshape(-1)
        n = data.nbytes
        if n > self.capacity:
            raise ValueError(f"frame {w}x{h} ({n} bytes) maior que a shared memory ({self.capacity})")
        self._writer_fid += 1
        fid = self._writer_fid
        # seqlock simples: zera frame_id, copia pixels, publica header
        struct.pack_into(HEADER_FMT, self.shm.buf, 0, 0, 0, 0, 0)
        self.shm.buf[HEADER_SIZE:HEADER_SIZE + n] = data.tobytes()
        struct.pack_into(HEADER_FMT, self.shm.buf, 0, w, h, fid, ts_us)
        return fid

    def read(self, retries: int = 3):
        for _ in range(retries):
            w, h, fid, ts_us = struct.unpack_from(HEADER_FMT, self.shm.buf, 0)
            if fid == 0 or w == 0 or h == 0:
                time.sleep(0.001)
                continue
            n = w * h * 3
            if n > self.capacity:
                return None
            raw = bytes(self.shm.buf[HEADER_SIZE:HEADER_SIZE + n])
            w2, h2, fid2, ts2 = struct.unpack_from(HEADER_FMT, self.shm.buf, 0)
            if fid == fid2 and w == w2 and h == h2:
                frame = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
                return frame, fid, ts2
        return None

    def close(self, unlink: bool = False):
        try:
            self.shm.close()
        finally:
            if unlink:
                try:
                    self.shm.unlink()
                except FileNotFoundError:
                    pass


class PoseSlot:
    """Slot de ultima pose (JSON) compartilhado entre o pipeline e os workers de mao."""

    def __init__(self, name: str | None = None, create: bool = False):
        if create:
            name = name or f"swvr_pose_{os.getpid()}"
            self.shm = shared_memory.SharedMemory(name=name, create=True, size=POSE_HEADER_SIZE + POSE_MAX_BYTES)
            self.shm.buf[:POSE_HEADER_SIZE] = bytes(POSE_HEADER_SIZE)
        else:
            try:
                self.shm = shared_memory.SharedMemory(name=name, track=False)
            except TypeError:
                self.shm = shared_memory.SharedMemory(name=name)
        self.name = self.shm.name

    def write(self, message: dict):
        data = json.dumps(message, separators=(",", ":")).encode("utf-8")
        if len(data) > POSE_MAX_BYTES:
            raise ValueError("pose JSON maior que o slot")
        struct.pack_into(POSE_HEADER_FMT, self.shm.buf, 0, 0)
        self.shm.buf[POSE_HEADER_SIZE:POSE_HEADER_SIZE + len(data)] = data
        struct.pack_into(POSE_HEADER_FMT, self.shm.buf, 0, len(data))

    def read(self) -> dict | None:
        (n,) = struct.unpack_from(POSE_HEADER_FMT, self.shm.buf, 0)
        if n == 0 or n > POSE_MAX_BYTES:
            return None
        data = bytes(self.shm.buf[POSE_HEADER_SIZE:POSE_HEADER_SIZE + n])
        try:
            return json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def close(self, unlink: bool = False):
        try:
            self.shm.close()
        finally:
            if unlink:
                try:
                    self.shm.unlink()
                except FileNotFoundError:
                    pass


class LatestFrameCapture(threading.Thread):
    """Thread leitora: descarta frames antigos e escreve o mais recente na SharedMemory."""

    def __init__(self, source, width: int = 1920, height: int = 1080, shared_name: str | None = None):
        super().__init__(daemon=True, name="camera-ingest")
        self.source = source
        self.req_width = int(width)
        self.req_height = int(height)
        self.shared = SharedFrame(name=shared_name, create=True, max_bytes=int(width) * int(height) * 3)
        self.shared_name = self.shared.name
        self.running = True
        self.frames = 0
        self.fps = 0.0
        self.last_error: str | None = None
        self.cap = None
        self._open()

    def _open(self):
        src = self.source
        if isinstance(src, str) and src.isdigit():
            src = int(src)
        backend = cv2.CAP_FFMPEG if isinstance(src, str) else cv2.CAP_ANY
        cap = cv2.VideoCapture(src, backend)
        if isinstance(src, int):
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        else:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.req_width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.req_height)
        self.cap = cap
        if not cap.isOpened():
            self.last_error = f"nao abriu fonte {self.source!r}"
            raise RuntimeError(self.last_error)

    def run(self):
        last_t = time.monotonic()
        win_frames = 0
        while self.running:
            if self.cap is None or not self.cap.isOpened():
                time.sleep(0.5)
                try:
                    self._open()
                except RuntimeError:
                    continue
            ok, frame = self.cap.read()
            if not ok or frame is None:
                self.last_error = "falha ao ler frame; reabrindo fonte"
                if isinstance(self.source, str) and not self.source.isdigit() and not os.path.exists(self.source):
                    try:
                        self.cap.release()
                    except Exception:
                        pass
                    self.cap = None
                    time.sleep(0.5)
                else:
                    time.sleep(0.01)
                continue
            h, w = frame.shape[:2]
            max_bytes = self.shared.capacity
            if w * h * 3 > max_bytes:
                scale = (max_bytes / 3 / (w * h)) ** 0.5
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            ts_us = time.time_ns() // 1000
            self.shared.write(frame, ts_us)
            self.frames += 1
            win_frames += 1
            now = time.monotonic()
            if now - last_t >= 1.0:
                self.fps = win_frames / (now - last_t)
                win_frames = 0
                last_t = now

    def stop(self):
        self.running = False
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass

    def close(self, unlink: bool = True):
        self.stop()
        self.shared.close(unlink=unlink)


def main():
    ap = argparse.ArgumentParser(description="Captura latest-frame (webcam/RTSP/arquivo) -> SharedMemory")
    ap.add_argument("--source", default="0", help="indice da webcam, URL RTSP/MJPEG ou caminho de video")
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--name", default=None, help="nome da SharedMemory (default swvr_frame_<pid>)")
    ap.add_argument("--show", action="store_true", help="mostra preview local")
    args = ap.parse_args()

    cap = LatestFrameCapture(args.source, args.width, args.height, shared_name=args.name)
    cap.start()
    print(f"[camera_ingest] fonte={args.source} shm={cap.shared_name} (Ctrl+C para sair)")
    try:
        while True:
            time.sleep(1.0)
            print(f"[camera_ingest] fps={cap.fps:.1f} frames={cap.frames} erro={cap.last_error}")
            if args.show:
                got = cap.shared.read()
                if got:
                    frame = got[0]
                    cv2.imshow("camera_ingest", frame)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break
    except KeyboardInterrupt:
        pass
    finally:
        cap.close(unlink=True)
        if args.show:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
