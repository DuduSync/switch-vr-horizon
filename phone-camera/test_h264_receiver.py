#!/usr/bin/env python3
"""Teste de integração do H264StreamServer (phone-camera/h264_receiver.py).

Gera um H.264 sintético com ffmpeg (testsrc2 1280x720 60fps, baseline, sem B-frames),
conecta no receiver TCP via protocolo AWB-like (AUTH + VIDEO_CONFIG + VIDEO_FRAME)
e confere frames decodificados na SharedMemory (rotação 90 -> 720x1280) e FPS.

Rode: vision-engine/.venv/bin/python phone-camera/test_h264_receiver.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time

import numpy as np

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE_DIR)
sys.path.insert(0, BASE_DIR)
sys.path.insert(0, os.path.join(ROOT, "vision-engine"))

from h264_receiver import (  # noqa: E402
    FLAG_CODEC_CONFIG, FLAG_KEYFRAME, MSG_AUTH, MSG_VIDEO_CONFIG, MSG_VIDEO_FRAME,
    H264StreamServer, build_packet,
)
from camera_ingest import SharedFrame  # noqa: E402


class DummyState:
    def __init__(self):
        self.frames = 0
        self.width = 0
        self.height = 0
        self.mode = ""

    def mark_h264(self, w, h):
        self.frames += 1
        self.width, self.height = w, h
        self.mode = "h264"


def make_h264_file(path: str, seconds: float = 2.0, fps: int = 60):
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={fps}",
        "-t", str(seconds),
        "-c:v", "libx264", "-profile:v", "baseline", "-pix_fmt", "yuv420p",
        "-preset", "ultrafast", "-tune", "zerolatency", "-g", str(fps), "-bf", "0",
        "-b:v", "3M", "-f", "h264", path,
    ]
    subprocess.run(cmd, check=True)


def split_annexb_packets(data: bytes):
    """Separa NALs em (config_bytes, [ (bytes, is_key), ... ]) para o teste."""
    import av
    # Usa o demuxer do PyAV para extrair pacotes (frames) e config via extradata.
    container = av.open(path_h264)
    stream = container.streams.video[0]
    extradata = bytes(stream.codec_context.extradata or b"")
    config = b""
    if extradata:
        # extradata em AVCC pode vir com tamanhos; para baseline simples, pega SPS/PPS
        # do primeiro pacote keyframe em Annex-B abaixo.
        pass
    packets = []
    for pkt in container.demux(stream):
        raw = bytes(pkt)
        if not raw:
            continue
        packets.append((raw, bool(pkt.is_keyframe)))
    container.close()
    # O PyAV entrega pacotes Annex-B (start code 00000001) quando o container é .h264
    if packets:
        raw0 = packets[0][0]
        # extrai SPS (nal type 7) e PPS (nal type 8) do primeiro keyframe
        parts = _nal_units(raw0)
        cfg = b"".join(p for p in parts if (p[0] & 0x1F) in (7, 8))
        config = cfg
    return config, packets


def _nal_units(data: bytes):
    out = []
    i = 0
    n = len(data)
    starts = []
    while i < n - 3:
        if data[i:i + 3] == b"\x00\x00\x01":
            starts.append(i + 3)
            i += 3
        elif data[i:i + 4] == b"\x00\x00\x00\x01":
            starts.append(i + 4)
            i += 4
        else:
            i += 1
    for idx, start in enumerate(starts):
        end = starts[idx + 1] - 3 if idx + 1 < len(starts) else n
        # evita incluir o start code do próximo
        if idx + 1 < len(starts):
            prev_end = starts[idx + 1]
            # volta até o começo do start code
            end = prev_end
            while end > start and data[end - 1] == 0:
                end -= 1
            end -= 1
        if start < end:
            out.append(data[start:end])
    return out


path_h264 = ""


async def run():
    global path_h264
    tmp = tempfile.mkdtemp(prefix="swvr_h264_")
    path_h264 = os.path.join(tmp, "test.h264")
    make_h264_file(path_h264, seconds=2.0, fps=60)
    config, packets = split_annexb_packets(open(path_h264, "rb").read())
    print(f"[test] h264={os.path.getsize(path_h264)} bytes, packets={len(packets)}, config={len(config)} bytes")

    shared = SharedFrame(name="swvr_test_h264", create=True, max_bytes=1280 * 1280 * 3)
    state = DummyState()
    server = H264StreamServer("tok", shared, state, rotate_default=90)
    await server.start("127.0.0.1", 29781)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", 29781)
        ts = time.time_ns() // 1000
        writer.write(build_packet(MSG_AUTH, 0, ts, json.dumps({"t": "tok"}).encode()))
        cfg = {"codec": "h264", "width": 1280, "height": 720, "fps": 60, "rotation": 90}
        writer.write(build_packet(MSG_VIDEO_CONFIG, 0, ts, json.dumps(cfg).encode()))
        if config:
            writer.write(build_packet(MSG_VIDEO_FRAME, FLAG_CODEC_CONFIG, ts, config))
        await writer.drain()

        t0 = time.monotonic()
        for idx, (raw, is_key) in enumerate(packets):
            flags = FLAG_KEYFRAME if is_key else 0
            writer.write(build_packet(MSG_VIDEO_FRAME, flags, time.time_ns() // 1000, raw))
            await writer.drain()
            # pacing ~60fps apenas para nao inundar o buffer do teste
            target = t0 + (idx + 1) / 60.0
            dt = target - time.monotonic()
            if dt > 0:
                await asyncio.sleep(dt)
        await asyncio.sleep(0.5)
        writer.close()
        await writer.wait_closed()

        got = shared.read()
        assert got is not None, "nenhum frame decodificado na SharedMemory"
        frame, fid, ts_us = got
        assert frame.shape == (1280, 720, 3), f"shape inesperado: {frame.shape}"
        print(f"[test] shared frame shape={frame.shape} fid={fid} state.frames={state.frames} "
              f"decoded={server.decoded} dropped={server.dropped} errors={server.decode_errors} "
              f"last_error={server.last_error}")
        assert state.frames > 50, f"poucos frames decodificados: {state.frames}"
        assert state.width == 720 and state.height == 1280
        # imagem nao pode ser toda preta (testsrc2 colorido)
        assert frame.mean() > 10.0, f"frame parece preto: mean={frame.mean()}"
        print("[test] OK: H264 aceito, decodificado, rotacionado e publicado na SharedMemory")

        # teste de token errado: servidor deve recusar e fechar
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", 29781)
        writer2.write(build_packet(MSG_AUTH, 0, 0, json.dumps({"t": "errado"}).encode()))
        await writer2.drain()
        data = await reader2.read(1)
        assert data == b"", "conexao com token errado deveria fechar"
        writer2.close()
        print("[test] OK: token errado rejeitado")
    finally:
        await server.stop()
        shared.close(unlink=True)


if __name__ == "__main__":
    asyncio.run(run())
