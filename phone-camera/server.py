#!/usr/bin/env python3
"""Servidor de pareamento/câmera do celular para o SwitchVR-Horizon.

Serve HTTPS (self-signed) com dashboard + QR Code, e recebe frames JPEG pelo
WebSocket `/ws?t=<token>`, decodifica e publica o frame mais recente na
SharedMemory `swvr_frame_phone` (SharedFrame do vision-engine).

Uso: python phone-camera/server.py
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np

cv2.setNumThreads(1)
import qrcode
from aiohttp import WSMsgType, web

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent / "vision-engine"))
from camera_ingest import SharedFrame  # noqa: E402
from calibration import Calibration  # noqa: E402
from filters import OneEuroFilter, OneEuroVec3  # noqa: E402
from hand_roi_worker import finger_curls  # noqa: E402
from h264_receiver import H264StreamServer  # noqa: E402
from pose_worker import BODY_JOINTS, make_body  # noqa: E402

TLS_DIR = Path.home() / ".local" / "share" / "swvr" / "tls"
CERT_FILE = TLS_DIR / "cert.pem"
KEY_FILE = TLS_DIR / "key.pem"
PAIR_PNG = BASE_DIR / "pair.png"


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def cert_has_ip(cert: Path, ip: str) -> bool:
    try:
        out = subprocess.check_output(
            ["openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"],
            stderr=subprocess.DEVNULL, text=True,
        )
        return f"IP Address:{ip}" in out
    except (OSError, subprocess.CalledProcessError):
        return False


def ensure_cert(ip: str) -> None:
    if CERT_FILE.exists() and KEY_FILE.exists() and cert_has_ip(CERT_FILE, ip):
        return
    TLS_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(KEY_FILE), "-out", str(CERT_FILE),
            "-days", "3650", "-subj", "/CN=switchvr",
            "-addext", f"subjectAltName=IP:{ip},DNS:localhost",
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print(f"[tls] certificado self-signed gerado em {CERT_FILE}")


def make_qr_png(url: str) -> bytes:
    img = qrcode.make(url, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    PAIR_PNG.write_bytes(data)
    return data


def print_qr_terminal(url: str) -> None:
    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception as e:  # terminal sem suporte
        print(f"[qr] nao foi possivel desenhar no terminal: {e}")


class State:
    def __init__(self, url: str, shm_name: str, max_w: int, max_h: int):
        self.url = url
        self.shm_name = shm_name
        self.max_w = max_w
        self.max_h = max_h
        self.frames = 0
        self.width = 0
        self.height = 0
        self.last_frame_mono: float | None = None
        self.session_frames = 0
        self.clients = 0
        self.mode = "camera"
        self.udp_rejected = 0
        self._times: deque[float] = deque(maxlen=180)

    def mark(self, w: int, h: int) -> None:
        self.frames += 1
        self.width, self.height = w, h
        now = time.monotonic()
        self.last_frame_mono = now
        self._times.append(now)

    def mark_landmarks(self) -> None:
        self.mode = "landmarks"
        self.frames += 1
        now = time.monotonic()
        self.last_frame_mono = now
        self._times.append(now)

    def mark_h264(self, w: int, h: int) -> None:
        self.mode = "h264"
        self.frames += 1
        self.width, self.height = w, h
        now = time.monotonic()
        self.last_frame_mono = now
        self._times.append(now)

    def fps(self) -> float:
        now = time.monotonic()
        while self._times and now - self._times[0] > 2.0:
            self._times.popleft()
        if len(self._times) < 2:
            return 0.0
        span = self._times[-1] - self._times[0]
        return (len(self._times) - 1) / span if span > 0 else 0.0

    def status(self) -> dict:
        age = None
        recent = False
        if self.last_frame_mono is not None:
            age = time.monotonic() - self.last_frame_mono
            recent = age < 2.0
        return {
            "url": self.url,
            "shm": self.shm_name,
            "mode": self.mode,
            "connected": self.clients > 0 or recent,
            "clients": self.clients,
            "frames": self.frames,
            "fps": round(self.fps(), 1),
            "width": self.width,
            "height": self.height,
            "last_frame_age_s": None if age is None else round(age, 3),
            "udp_rejected": self.udp_rejected,
        }


def fit_frame(frame: np.ndarray, max_w: int, max_h: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if w <= max_w and h <= max_h:
        return frame
    scale = min(max_w / w, max_h / h)
    return cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)


class PreviewHub:
    """Codifica JPEG da previa (overlay do MediaPipe ou frame cru) numa thread unica
    (~20 fps) e serve o ultimo JPEG cacheado pros clientes do dashboard, sem
    bloquear o event loop do H264/WebSocket."""

    def __init__(self, shared: SharedFrame, fps: float = 25.0):
        self.shared = shared
        self.interval = 1.0 / max(1.0, fps)
        self._jpeg: bytes | None = None
        self._seq = 0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._overlay: SharedFrame | None = None
        self._thread = threading.Thread(target=self._loop, name="preview-hub", daemon=True)
        self._thread.start()

    def _get_overlay(self):
        if self._overlay is None:
            try:
                self._overlay = SharedFrame(name="swvr_frame_overlay", create=False)
            except FileNotFoundError:
                self._overlay = None
        return self._overlay

    def _read_frame(self):
        ov = self._get_overlay()
        if ov is not None:
            try:
                got = ov.read()
                if got is not None:
                    return got[0]
            except Exception:
                try:
                    ov.close(unlink=False)
                except Exception:
                    pass
                self._overlay = None
        got = self.shared.read()
        return got[0] if got is not None else None

    def _loop(self):
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                frame = self._read_frame()
                if frame is not None:
                    ok, enc = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    if ok:
                        with self._lock:
                            self._jpeg = enc.tobytes()
                            self._seq += 1
            except Exception:
                pass
            dt = time.monotonic() - t0
            time.sleep(max(0.005, self.interval - dt))

    def snapshot(self):
        with self._lock:
            return self._jpeg, self._seq

    def stop(self):
        self._stop.set()
        if self._overlay is not None:
            try:
                self._overlay.close(unlink=False)
            except Exception:
                pass


class LandmarkForwarder:
    """Recebe landmarks do app Android (MediaPipe on-device) por UDP, aplica One Euro
    e encaminha o JSON de visao pro pc-daemon (UDP 29740) e pro viewer 3D (29741)."""

    def __init__(self, token: str, state: State, args):
        body_height = float(getattr(args, "body_height", 1.75))
        self.token = token
        self.state = state
        self.calib = Calibration.from_body_height(body_height)
        self.body_height = body_height
        self.daemon_addr = (args.daemon_host, args.daemon_port)
        self.viewer_addr = ("127.0.0.1", args.viewer_port) if args.viewer_port else None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.body_filters = {k: OneEuroVec3(1.2, 0.04) for k in BODY_JOINTS if not k.endswith("_wrist")}
        self.wrist_filters = {"left": OneEuroVec3(1.8, 0.08), "right": OneEuroVec3(1.8, 0.08)}
        self.head_filter = OneEuroVec3(1.2, 0.04)
        self.curl_filters = {
            "left": [OneEuroFilter(2.0, 0.15) for _ in range(5)],
            "right": [OneEuroFilter(2.0, 0.15) for _ in range(5)],
        }
        self.last_wrist = {"left": [0.0, 0.0, 0.0], "right": [0.0, 0.0, 0.0]}
        self.hand_streak = {"left": 0, "right": 0}
        self.hand_confirm = max(1, int(getattr(args, "hand_confirm", 2)))
        self.dropped = 0
        self.sent = 0

    def _build_payload(self, msg: dict, t: float) -> dict | None:
        pose_norm = msg.get("pose_norm") or []
        pose_world = msg.get("pose_world") or []
        if len(pose_norm) < 33 or len(pose_world) < 33:
            return None
        converted = make_body(pose_world, pose_norm, hip_height=self.calib.hip_height)
        raw_body = converted["body"]
        raw_head = converted["head_pos"]
        body_out = {}
        for key in BODY_JOINTS:
            val = raw_body.get(key)
            if val is None:
                body_out[key] = None
            elif key.endswith("_wrist"):
                side = "left" if key.startswith("left") else "right"
                body_out[key] = self.wrist_filters[side].filter(val, t)
            else:
                body_out[key] = self.body_filters[key].filter(val, t)
        head_out = self.head_filter.filter(raw_head, t) if raw_head else None
        pose_world_out = []
        for i, p in enumerate(pose_world):
            vis = float(pose_norm[i][3]) if i < len(pose_norm) and len(pose_norm[i]) >= 4 else 1.0
            pose_world_out.append([float(p[0]), float(p[1]), float(p[2]), vis])

        hands_out = {}
        for side, key in (("left", "left_hand"), ("right", "right_hand")):
            hm = msg.get(side) or {}
            raw_det = bool(hm.get("detected")) and len(hm.get("world") or []) >= 21
            if raw_det:
                self.hand_streak[side] += 1
            else:
                self.hand_streak[side] = 0
            wrist = body_out.get(f"{side}_wrist")
            if wrist is None:
                wrist = self.last_wrist[side]
            else:
                self.last_wrist[side] = wrist
            if raw_det and self.hand_streak[side] >= self.hand_confirm:
                raw_curl = finger_curls(hm.get("world"))
                curl = [self.curl_filters[side][i].filter(float(raw_curl[i]), t) for i in range(5)]
                hands_out[key] = {
                    "detected": True,
                    "confidence": float(hm.get("confidence", 0.0)),
                    "wrist": list(wrist),
                    "curl": curl,
                    "roi": hm.get("roi"),
                }
            else:
                hands_out[key] = {
                    "detected": False,
                    "confidence": 0.0,
                    "wrist": list(wrist),
                    "curl": [0.0] * 5,
                    "roi": hm.get("roi") if raw_det else None,
                }
        return {
            "ts_us": int(msg.get("ts_us") or time.time_ns() // 1000),
            "frame_id": int(msg.get("frame_id", self.state.frames)),
            "head_pos": head_out,
            "pose_world": pose_world_out,
            "pose_norm": [[float(v) for v in lm[:4]] for lm in pose_norm],
            "body": body_out,
            "left_hand": hands_out["left_hand"],
            "right_hand": hands_out["right_hand"],
        }

    def handle(self, data: bytes) -> None:
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.state.udp_rejected += 1
            return
        if not isinstance(msg, dict) or msg.get("t") != self.token:
            self.state.udp_rejected += 1
            return
        t = time.monotonic()
        payload = self._build_payload(msg, t)
        if payload is None:
            self.state.udp_rejected += 1
            return
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        try:
            self.sock.sendto(raw, self.daemon_addr)
            if self.viewer_addr is not None:
                self.sock.sendto(raw, self.viewer_addr)
            self.sent += 1
        except OSError:
            self.dropped += 1
        self.state.mark_landmarks()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class LandmarkProtocol(asyncio.DatagramProtocol):
    def __init__(self, forwarder: LandmarkForwarder):
        self.forwarder = forwarder

    def datagram_received(self, data: bytes, addr) -> None:
        self.forwarder.handle(data)


def make_app(args, token: str, ip: str, shared: SharedFrame, state: State,
             h264_server=None, preview_hub: PreviewHub | None = None) -> web.Application:
    index_html = (BASE_DIR / "static" / "index.html").read_text(encoding="utf-8")
    cam_html = (BASE_DIR / "static" / "cam.html").read_text(encoding="utf-8")
    qr_png = make_qr_png(state.url)

    async def handle_index(request: web.Request) -> web.Response:
        return web.Response(text=index_html, content_type="text/html", charset="utf-8")

    async def handle_qr(request: web.Request) -> web.Response:
        return web.Response(body=qr_png, content_type="image/png")

    async def handle_cam(request: web.Request) -> web.Response:
        if request.query.get("t") != token:
            return web.Response(status=403, text="Token inválido. Escaneie o QR Code no PC.", content_type="text/plain")
        return web.Response(text=cam_html, content_type="text/html", charset="utf-8")

    async def handle_status(request: web.Request) -> web.Response:
        st = state.status()
        if h264_server is not None:
            st.update(h264_server.status_extra())
        return web.json_response(st)

    async def handle_preview_jpg(request: web.Request) -> web.Response:
        frame, _seq = preview_hub.snapshot()
        if frame is None:
            return web.Response(status=503, text="sem frame ainda")
        return web.Response(body=frame, content_type="image/jpeg",
                            headers={"Cache-Control": "no-store"})

    async def handle_preview_mjpg(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=frame",
            "Cache-Control": "no-store",
        })
        await resp.prepare(request)
        last_seq = -1
        try:
            while True:
                frame, seq = preview_hub.snapshot()
                if frame is not None and seq != last_seq:
                    last_seq = seq
                    try:
                        await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                    except (ConnectionError, asyncio.CancelledError):
                        break
                await asyncio.sleep(0.015)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp

    async def handle_ws(request: web.Request) -> web.StreamResponse:
        if request.query.get("t") != token:
            return web.Response(status=403, text="token invalido")
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024)
        await ws.prepare(request)
        state.clients += 1
        print(f"[ws] celular conectado ({state.clients} cliente(s))")
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    data = msg.data
                    if not data:
                        continue
                    frame = await asyncio.get_running_loop().run_in_executor(
                        None, cv2.imdecode, np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR
                    )
                    if frame is None:
                        continue
                    frame = fit_frame(frame, args.width, args.height)
                    capacity = shared.capacity
                    if frame.nbytes > capacity:
                        h, w = frame.shape[:2]
                        scale = (capacity / 3 / (w * h)) ** 0.5
                        frame = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
                    ts_us = time.time_ns() // 1000
                    shared.write(frame, ts_us)
                    state.mark(frame.shape[1], frame.shape[0])
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        finally:
            state.clients = max(0, state.clients - 1)
            print(f"[ws] celular desconectado ({state.clients} cliente(s))")
        return ws

    async def on_cleanup(app: web.Application) -> None:
        shared.close(unlink=True)
        print(f"[shm] {shared.name} removida")

    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/qr.png", handle_qr)
    app.router.add_get("/cam", handle_cam)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/preview.jpg", handle_preview_jpg)
    app.router.add_get("/preview.mjpg", handle_preview_mjpg)
    app.router.add_get("/ws", handle_ws)
    app.on_cleanup.append(on_cleanup)
    return app


def open_shared_frame(name: str, max_bytes: int) -> SharedFrame:
    try:
        return SharedFrame(name=name, create=True, max_bytes=max_bytes)
    except FileExistsError:
        # shm órfã de execução anterior: remove e recria
        stale = SharedFrame(name=name, create=False)
        stale.close(unlink=True)
        return SharedFrame(name=name, create=True, max_bytes=max_bytes)


def main() -> None:
    ap = argparse.ArgumentParser(description="Servidor de câmera do celular via QR + WebSocket -> SharedMemory")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--frame-shm", default="swvr_frame_phone")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=1280)
    ap.add_argument("--token", default=None, help="token fixo (default: aleatório por sessão)")
    ap.add_argument("--no-qr-terminal", action="store_true", help="não desenhar o QR no terminal")
    ap.add_argument("--udp-port", type=int, default=29760, help="porta UDP que recebe landmarks do app Android")
    ap.add_argument("--daemon-host", default="127.0.0.1")
    ap.add_argument("--daemon-port", type=int, default=29740, help="UDP do pc-daemon (JSON de visao)")
    ap.add_argument("--viewer-port", type=int, default=29741, help="UDP de copia pro visualizador 3D (0 desliga)")
    ap.add_argument("--h264-port", type=int, default=29770, help="TCP do stream H.264 do app Android (0 desliga)")
    ap.add_argument("--h264-rotation", type=int, default=90, help="rotacao default do H264 em graus (0/90/180/270)")
    ap.add_argument("--h264-decimate", type=int, default=1,
                    help="divide o stream por N (ex.: 2 em 120fps -> 60Hz)")
    ap.add_argument("--h264-denoise-pair", action="store_true",
                    help="com decimate=2: media de 2 frames (anti-ruido) em vez de descartar 1")
    ap.add_argument("--body-height", type=float, default=1.75)
    ap.add_argument("--hand-confirm", type=int, default=2, help="frames consecutivos p/ confirmar mao (anti-falso-positivo)")
    args = ap.parse_args()

    ip = lan_ip()
    token = args.token or secrets.token_urlsafe(16)
    url = f"https://{ip}:{args.port}/cam?t={token}"
    ensure_cert(ip)
    shared = open_shared_frame(args.frame_shm, args.width * args.height * 3)
    state = State(url, shared.name, args.width, args.height)
    preview_hub = PreviewHub(shared)
    forwarder = LandmarkForwarder(token, state, args)
    h264_server = (H264StreamServer(token, shared, state, rotate_default=args.h264_rotation,
                                    decimate=args.h264_decimate, denoise_pair=args.h264_denoise_pair)
                   if args.h264_port else None)
    app = make_app(args, token, ip, shared, state, h264_server=h264_server, preview_hub=preview_hub)

    print(f"[server] IP da LAN: {ip}")
    print(f"[server] Pareamento: {url}")
    print(f"[server] SharedMemory: {shared.name} ({args.width}x{args.height} max)")
    print(f"[server] Abra o dashboard no PC: https://{ip}:{args.port}/")
    if not args.no_qr_terminal:
        print_qr_terminal(url)

    async def run_all() -> None:
        loop = asyncio.get_running_loop()
        try:
            udp_transport, _ = await loop.create_datagram_endpoint(
                lambda: LandmarkProtocol(forwarder), local_addr=(args.host, args.udp_port)
            )
            print(f"[udp] landmarks em {args.host}:{args.udp_port} -> daemon {args.daemon_host}:{args.daemon_port}"
                  + (f" + viewer {args.viewer_port}" if args.viewer_port else ""))
        except OSError as e:
            udp_transport = None
            print(f"[udp] AVISO: nao consegui abrir UDP {args.udp_port}: {e}", file=sys.stderr)
        if h264_server is not None:
            try:
                await h264_server.start(args.host, args.h264_port)
            except OSError as e:
                print(f"[h264] AVISO: nao consegui abrir TCP {args.h264_port}: {e}", file=sys.stderr)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(CERT_FILE), keyfile=str(KEY_FILE))
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, args.host, args.port, ssl_context=ctx)
        await site.start()
        try:
            await asyncio.Event().wait()
        finally:
            if udp_transport is not None:
                udp_transport.close()
            if h264_server is not None:
                await h264_server.stop()
            preview_hub.stop()
            forwarder.close()
            await runner.cleanup()

    try:
        asyncio.run(run_all())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
