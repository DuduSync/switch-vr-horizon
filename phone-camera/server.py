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
import secrets
import socket
import ssl
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import qrcode
from aiohttp import WSMsgType, web

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent / "vision-engine"))
from camera_ingest import SharedFrame  # noqa: E402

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
        self._times: deque[float] = deque(maxlen=120)

    def mark(self, w: int, h: int) -> None:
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
        if self.last_frame_mono is not None:
            age = time.monotonic() - self.last_frame_mono
        return {
            "url": self.url,
            "shm": self.shm_name,
            "connected": self.clients > 0,
            "clients": self.clients,
            "frames": self.frames,
            "fps": round(self.fps(), 1),
            "width": self.width,
            "height": self.height,
            "last_frame_age_s": None if age is None else round(age, 3),
        }


def fit_frame(frame: np.ndarray, max_w: int, max_h: int) -> np.ndarray:
    h, w = frame.shape[:2]
    if w <= max_w and h <= max_h:
        return frame
    scale = min(max_w / w, max_h / h)
    return cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)


def make_app(args, token: str, ip: str, shared: SharedFrame, state: State) -> web.Application:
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
        return web.json_response(state.status())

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
    ap.add_argument("--width", type=int, default=1920)
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--token", default=None, help="token fixo (default: aleatório por sessão)")
    ap.add_argument("--no-qr-terminal", action="store_true", help="não desenhar o QR no terminal")
    args = ap.parse_args()

    ip = lan_ip()
    token = args.token or secrets.token_urlsafe(16)
    url = f"https://{ip}:{args.port}/cam?t={token}"
    ensure_cert(ip)
    shared = open_shared_frame(args.frame_shm, args.width * args.height * 3)
    state = State(url, shared.name, args.width, args.height)
    app = make_app(args, token, ip, shared, state)

    print(f"[server] IP da LAN: {ip}")
    print(f"[server] Pareamento: {url}")
    print(f"[server] SharedMemory: {shared.name} ({args.width}x{args.height} max)")
    print(f"[server] Abra o dashboard no PC: https://{ip}:{args.port}/")
    if not args.no_qr_terminal:
        print_qr_terminal(url)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(CERT_FILE), keyfile=str(KEY_FILE))
    try:
        web.run_app(app, host=args.host, port=args.port, ssl_context=ctx, print=None, access_log=None)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
