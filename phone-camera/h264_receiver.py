#!/usr/bin/env python3
"""Recebe stream H.264 do app Android via TCP e publica frames BGR na SharedMemory
do vision-engine, com decode em thread separada (PyAV).

Robustez:
- apenas UMA sessao ativa (conexao nova derruba a antiga e reinicia o decoder)
- ignora frames nao-keyframe ate o primeiro keyframe (evita "derretida" apos queda)
- em erro de decode, reseta o decoder e espera o proximo keyframe
- fila drop-oldest pequena + metricas (kbps de entrada, drops, erros)

Protocolo (AWB-like, big-endian):
  header 18 bytes: magic u16 0x4157 | version u8 1 | msg_type u8 | flags u16 |
                   timestamp_us u64 | payload_len u32
  msg_type: 0x02 AUTH (JSON {"t": token}), 0x06 VIDEO_CONFIG (JSON width/height/
            fps/rotation/...), 0x07 VIDEO_FRAME (payload H.264 Annex-B)
  flags frame: 0x0001 keyframe, 0x0002 codec config (SPS/PPS)
"""

from __future__ import annotations

import asyncio
import json
import queue
import struct
import threading
import time

import cv2
import numpy as np

cv2.setNumThreads(1)

MAGIC = 0x4157
VERSION = 1
HEADER_FMT = ">HBBHQI"
HEADER_LEN = struct.calcsize(HEADER_FMT)
MSG_AUTH = 0x02
MSG_VIDEO_CONFIG = 0x06
MSG_VIDEO_FRAME = 0x07
FLAG_KEYFRAME = 0x0001
FLAG_CODEC_CONFIG = 0x0002
FLAG_RESET = -1
MAX_PAYLOAD = 8 * 1024 * 1024


def parse_header(hdr: bytes):
    magic, version, msg_type, flags, ts_us, plen = struct.unpack(HEADER_FMT, hdr)
    if magic != MAGIC:
        raise ValueError(f"magic invalido: 0x{magic:04x}")
    if version != VERSION:
        raise ValueError(f"versao nao suportada: {version}")
    if plen > MAX_PAYLOAD:
        raise ValueError(f"payload grande demais: {plen}")
    return msg_type, flags, ts_us, plen


def build_packet(msg_type: int, flags: int, ts_us: int, payload: bytes) -> bytes:
    return struct.pack(HEADER_FMT, MAGIC, VERSION, msg_type, flags, ts_us, len(payload)) + payload


class H264StreamServer:
    """TCP server: cada conexão manda AUTH+VIDEO_CONFIG+H264; decode em thread."""

    def __init__(self, token: str, shared, state, rotate_default: int = 90,
                 decimate: int = 1, denoise_pair: bool = False):
        self.token = token
        self.shared = shared
        self.state = state
        self.rotate_default = rotate_default
        self.decimate = max(1, int(decimate))
        self.denoise_pair = bool(denoise_pair)
        self.server: asyncio.AbstractServer | None = None
        self.clients = 0
        self.session = 0
        # Fila curta para baixa latencia (4 frames = ~66ms); se encher, NUNCA
        # descarta um P-frame solto: reseta o decoder, pede keyframe ao celular
        # (byte 'K' pelo TCP) e so retoma no proximo keyframe.
        self._frames_q: queue.Queue = queue.Queue(maxsize=4)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.key_requests = 0
        self._last_key_req_t = 0.0
        self._stop = threading.Event()
        self._decode_thread: threading.Thread | None = None
        self._rotation: int = rotate_default
        self._active_writer: asyncio.StreamWriter | None = None
        self._active_session = 0
        self.dropped = 0
        self.decoded = 0
        self.decode_errors = 0
        self.waiting_key = True
        self.last_error: str | None = None
        self.in_kbps = 0.0
        self._bytes_window = 0
        self._window_t = time.monotonic()
        self._in_count = 0
        self._pending: np.ndarray | None = None
        self._start_decode_thread()

    def _start_decode_thread(self):
        self._decode_thread = threading.Thread(target=self._decode_loop, name="h264-decode", daemon=True)
        self._decode_thread.start()

    def _rotate(self, frame_bgr: np.ndarray) -> np.ndarray:
        rot = self._rotation % 360
        if rot == 90:
            return cv2.rotate(frame_bgr, cv2.ROTATE_90_CLOCKWISE)
        if rot == 180:
            return cv2.rotate(frame_bgr, cv2.ROTATE_180)
        if rot == 270:
            return cv2.rotate(frame_bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
        return frame_bgr

    def _fit(self, frame_bgr: np.ndarray) -> np.ndarray:
        cap = self.shared.capacity
        h, w = frame_bgr.shape[:2]
        if w * h * 3 <= cap:
            return frame_bgr
        scale = (cap / 3 / (w * h)) ** 0.5
        return cv2.resize(frame_bgr, (max(1, int(w * scale)), max(1, int(h * scale))),
                          interpolation=cv2.INTER_AREA)

    def _decode_loop(self):
        try:
            import av
        except Exception as e:  # pragma: no cover
            self.last_error = f"PyAV indisponivel: {e}"
            print(f"[h264] ERRO: {self.last_error}", flush=True)
            return
        decoder = None
        current_session = -1
        wait_key = True
        pending: np.ndarray | None = None
        while not self._stop.is_set():
            try:
                item = self._frames_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                continue
            session, flags, payload, ts_us = item
            if flags == FLAG_RESET or session != current_session:
                decoder = None
                pending = None
                wait_key = True
                current_session = session
                self.waiting_key = True
                if flags == FLAG_RESET:
                    continue
            if payload is None:
                continue
            is_key = bool(flags & FLAG_KEYFRAME)
            is_config = bool(flags & FLAG_CODEC_CONFIG)
            if self.decimate >= 2:
                pass
            if wait_key and not is_key:
                # Ainda esperando keyframe para (re)iniciar decode limpo.
                self.dropped += 1
                continue
            if decoder is None:
                try:
                    decoder = av.CodecContext.create("h264", "r")
                    # 1 thread: evita buffering de quadros do decoder multi-thread (menor latencia)
                    decoder.thread_count = 1
                except Exception as e:
                    self.last_error = f"decoder init: {e}"
                    self.decode_errors += 1
                    continue
            try:
                pkt = av.Packet(payload)
                frames = decoder.decode(pkt)
                if is_key:
                    wait_key = False
                    self.waiting_key = False
                if not frames:
                    continue
                frame = frames[-1]
                bgr = frame.to_ndarray(format="bgr24")
            except Exception as e:
                self.decode_errors += 1
                self.last_error = str(e)[:200]
                decoder = None
                wait_key = True
                self.waiting_key = True
                pending = None
                self.request_keyframe("erro decode")
                continue
            bgr = self._rotate(np.ascontiguousarray(bgr))
            bgr = self._fit(bgr)
            # "dividir por 2" + anti-ruido opcional
            if self.decimate >= 2:
                self._in_count += 1
                if self._pending is None:
                    self._pending = bgr.astype(np.float32)
                    if self.denoise_pair and self.decimate == 2:
                        continue
                    if not self.denoise_pair:
                        self._pending = None
                        if (self._in_count % self.decimate) != 0:
                            continue
                else:
                    if self.denoise_pair:
                        acc = self._pending + bgr.astype(np.float32)
                        self._pending = None
                        bgr = (acc * 0.5).astype(np.uint8)
                    else:
                        self._pending = None
                    if not self.denoise_pair and (self._in_count % self.decimate) != 0:
                        continue
            data_ts = int(ts_us) if ts_us else (time.time_ns() // 1000)
            self.shared.write(bgr, data_ts)
            self.decoded += 1
            h, w = bgr.shape[:2]
            self.state.mark_h264(w, h)

    def _write_key_request(self):
        w = self._active_writer
        if w is not None:
            try:
                w.write(b"K")
            except Exception:
                pass

    def request_keyframe(self, reason: str = ""):
        """Pede ao app um keyframe novo (byte 'K' no TCP reverso), com rate-limit."""
        now = time.monotonic()
        if now - self._last_key_req_t < 0.05:
            return
        self._last_key_req_t = now
        self.key_requests += 1
        loop = self._loop
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(self._write_key_request)
            except RuntimeError:
                pass
        if reason:
            print(f"[h264] keyframe solicitado ({reason})", flush=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        peer = writer.get_extra_info("peername")
        authorized = False
        my_session = 0
        self.clients += 1
        print(f"[h264] cliente conectado {peer}", flush=True)
        try:
            while not self._stop.is_set():
                hdr = await reader.readexactly(HEADER_LEN)
                msg_type, flags, ts_us, plen = parse_header(hdr)
                payload = await reader.readexactly(plen) if plen else b""
                if msg_type == MSG_AUTH:
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except ValueError:
                        msg = {}
                    if msg.get("t") != self.token:
                        print(f"[h264] auth invalido de {peer}", flush=True)
                        break
                    authorized = True
                    # Uma sessao ativa: derruba a anterior e reinicia o decoder.
                    prev = self._active_writer
                    if prev is not None:
                        try:
                            prev.close()
                        except Exception:
                            pass
                    self.session += 1
                    my_session = self.session
                    self._active_session = my_session
                    self._active_writer = writer
                    self._drain_queue()
                    try:
                        self._frames_q.put_nowait((my_session, FLAG_RESET, None, ts_us))
                    except queue.Full:
                        pass
                    print(f"[h264] auth ok de {peer} (sessao {my_session})", flush=True)
                    self.request_keyframe("nova sessao")
                    continue
                if not authorized:
                    continue
                if my_session != self._active_session:
                    # conexao antiga depois que outra assumiu
                    break
                if msg_type == MSG_VIDEO_CONFIG:
                    try:
                        cfg = json.loads(payload.decode("utf-8"))
                    except ValueError:
                        cfg = {}
                    rot = cfg.get("rotation")
                    if isinstance(rot, (int, float)):
                        self._rotation = int(rot) % 360
                    self._drain_queue()
                    try:
                        self._frames_q.put_nowait((my_session, FLAG_RESET, None, ts_us))
                    except queue.Full:
                        pass
                    print(f"[h264] config {cfg} rot={self._rotation}", flush=True)
                    continue
                if msg_type == MSG_VIDEO_FRAME:
                    # mede bitrate de entrada
                    self._bytes_window += len(payload)
                    now = time.monotonic()
                    if now - self._window_t >= 1.0:
                        self.in_kbps = self._bytes_window * 8.0 / 1000.0 / (now - self._window_t)
                        self._bytes_window = 0
                        self._window_t = now
                    try:
                        self._frames_q.put_nowait((my_session, flags, payload, ts_us))
                    except queue.Full:
                        # Fila cheia: descarta o backlog (evita delay acumulado),
                        # reseta o decoder, pede keyframe novo ao celular e mantem
                        # so o frame atual se ele ja for keyframe.
                        n = 0
                        while True:
                            try:
                                self._frames_q.get_nowait()
                                n += 1
                            except queue.Empty:
                                break
                        self.dropped += n + 1
                        self.request_keyframe("fila cheia")
                        try:
                            self._frames_q.put_nowait((my_session, FLAG_RESET, None, ts_us))
                        except queue.Full:
                            pass
                        if flags & FLAG_KEYFRAME:
                            try:
                                self._frames_q.put_nowait((my_session, flags, payload, ts_us))
                            except queue.Full:
                                pass
        except (asyncio.IncompleteReadError, ConnectionError, ValueError) as e:
            print(f"[h264] conexao {peer} encerrada: {e}", flush=True)
        finally:
            self.clients = max(0, self.clients - 1)
            if self._active_writer is writer:
                self._active_writer = None
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass
            print(f"[h264] cliente desconectado {peer}", flush=True)

    def _drain_queue(self):
        while True:
            try:
                self._frames_q.get_nowait()
            except queue.Empty:
                break

    def status_extra(self) -> dict:
        return {
            "h264_session": self.session,
            "h264_kbps": round(self.in_kbps, 1),
            "h264_decoded": self.decoded,
            "h264_dropped": self.dropped,
            "h264_decode_errors": self.decode_errors,
            "h264_waiting_key": self.waiting_key,
            "h264_last_error": self.last_error,
            "h264_rotation": self._rotation,
            "h264_queue": self._frames_q.qsize(),
            "h264_key_requests": self.key_requests,
        }

    async def start(self, host: str, port: int):
        self._loop = asyncio.get_running_loop()
        self.server = await asyncio.start_server(self._handle, host, port)
        print(f"[h264] TCP em {host}:{port} (H.264 hardware do celular -> PyAV -> SharedMemory)", flush=True)

    async def stop(self):
        self._stop.set()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
