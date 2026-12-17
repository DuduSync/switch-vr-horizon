#!/usr/bin/env python3
"""Teste de integração do phone-camera/server.py (sobe servidor, envia JPEGs via WS, lê SharedMemory)."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
import cv2
import numpy as np

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR.parent / "vision-engine"))
from camera_ingest import SharedFrame  # noqa: E402

PORT = 8444
TOKEN = "token-de-teste"
SHM_NAME = "swvr_test_phone"


def make_jpeg(seed: int) -> tuple[bytes, np.ndarray]:
    w, h = 640, 480
    x = np.linspace(0, 255, w, dtype=np.uint8)
    y = np.linspace(0, 255, h, dtype=np.uint8)
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    frame[:, :, 0] = x[None, :]
    frame[:, :, 1] = y[:, None]
    frame[:, :, 2] = (seed * 25) % 256
    ok, enc = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
    assert ok
    decoded = cv2.imdecode(enc, cv2.IMREAD_COLOR)
    return enc.tobytes(), decoded


async def wait_ready(session, base: str, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            async with session.get(base + "/api/status") as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        await asyncio.sleep(0.2)
    raise RuntimeError("servidor não subiu")


async def run() -> None:
    venv_py = str(BASE_DIR.parent / "vision-engine" / ".venv" / "bin" / "python")
    proc = subprocess.Popen(
        [venv_py, str(BASE_DIR / "server.py"), "--port", str(PORT), "--token", TOKEN,
         "--frame-shm", SHM_NAME, "--no-qr-terminal"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    base = f"https://127.0.0.1:{PORT}"
    shared = None
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as session:
            await wait_ready(session, base)

            async with session.get(base + "/") as r:
                assert r.status == 200
                html = await r.text()
                assert "qr.png" in html and "api/status" in html
            async with session.get(base + "/qr.png") as r:
                assert r.status == 200
                qr = await r.read()
                assert len(qr) > 0 and qr[:8] == b"\x89PNG\r\n\x1a\n", "QR PNG inválido"
            async with session.get(base + "/cam?t=" + TOKEN) as r:
                assert r.status == 200
                cam_html = await r.text()
                assert "getUserMedia" in cam_html and "/ws?t=" in cam_html
            async with session.get(base + "/cam?t=errado") as r:
                assert r.status == 403

            # token errado no WS deve ser rejeitado
            try:
                async with session.ws_connect(f"{base}/ws?t=errado") as bad:
                    await bad.receive(timeout=2)
                raise AssertionError("WS com token errado deveria falhar")
            except aiohttp.WSServerHandshakeError as e:
                assert e.status == 403, f"esperado 403, veio {e.status}"
                print(f"[ok] token errado rejeitado no WS (HTTP {e.status})")

            last_decoded = None
            jpegs = []
            for i in range(10):
                data, dec = make_jpeg(i)
                jpegs.append(data)
                last_decoded = dec

            async with session.ws_connect(f"{base}/ws?t={TOKEN}", max_msg_size=0) as ws:
                for data in jpegs:
                    await ws.send_bytes(data)
                    await asyncio.sleep(0.02)

                # aguarda status refletir os 10 frames
                status = None
                for _ in range(50):
                    async with session.get(base + "/api/status") as r:
                        status = await r.json()
                    if status["frames"] >= 10:
                        break
                    await asyncio.sleep(0.1)
                assert status is not None and status["frames"] == 10, f"frames={status}"
                assert status["connected"] and status["clients"] == 1, status
                assert (status["width"], status["height"]) == (640, 480), status
                assert status["fps"] > 0, status
                assert status["last_frame_age_s"] is not None and status["last_frame_age_s"] < 2, status
                print(f"[ok] status: frames={status['frames']} fps={status['fps']} "
                      f"res={status['width']}x{status['height']} age={status['last_frame_age_s']}s")

                shared = SharedFrame(name=SHM_NAME, create=False)
                got = shared.read()
                assert got is not None, "SharedFrame vazia"
                frame, fid, ts_us = got
                assert frame.shape == (480, 640, 3), frame.shape
                assert fid == 10, f"frame_id={fid}"
                assert np.array_equal(frame, last_decoded), "pixels diferentes do último JPEG enviado"
                now_us = time.time_ns() // 1000
                assert 0 < now_us - ts_us < 10_000_000, "timestamp fora do esperado"
                print(f"[ok] SharedMemory {shared.name}: shape={frame.shape} fid={fid} "
                      f"pixels=OK ts_idade={(now_us - ts_us) / 1e6:.1f}ms")
                shared.close(unlink=False)
                shared = None
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        print("--- log do servidor ---")
        print(out)
        if shared is not None:
            shared.close(unlink=False)
        # garante cleanup
        try:
            s = SharedFrame(name=SHM_NAME, create=False)
            s.close(unlink=True)
        except FileNotFoundError:
            pass
        assert not Path(f"/dev/shm/{SHM_NAME}").exists(), "shm de teste não removida"
        print("[ok] cleanup: servidor encerrado e shm removida")


if __name__ == "__main__":
    asyncio.run(run())
    print("TODOS OS TESTES PASSARAM")
