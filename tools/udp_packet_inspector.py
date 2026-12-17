#!/usr/bin/env python3
"""Escuta UDP e inspeciona SwitchVrPacket (168 bytes, packed, little-endian)."""

import argparse
import socket
import struct
import sys
import time

MAGIC = 0x53575652
PKT_STRUCT = struct.Struct("<IIQ" + "10f" * 3 + "QQ" + "ii" * 2)
assert PKT_STRUCT.size == 168


def decode_packet(buf):
    if len(buf) != PKT_STRUCT.size:
        return None
    f = PKT_STRUCT.unpack(buf)
    if f[0] != MAGIC:
        return None
    return {
        "magic": f[0],
        "seq": f[1],
        "timestamp_us": f[2],
        "hmd": {"acc": f[3:6], "gyro": f[6:9], "quat": f[9:13]},
        "left_imu": {"acc": f[13:16], "gyro": f[16:19], "quat": f[19:23]},
        "right_imu": {"acc": f[23:26], "gyro": f[26:29], "quat": f[29:33]},
        "left_buttons": f[33],
        "right_buttons": f[34],
        "left_stick": f[35:37],
        "right_stick": f[37:39],
    }


def format_packet(p):
    q = p["hmd"]["quat"]
    a = p["hmd"]["acc"]
    g = p["hmd"]["gyro"]
    return (
        f"seq={p['seq']:10d} ts_us={p['timestamp_us']} "
        f"quat=({q[0]:+.3f},{q[1]:+.3f},{q[2]:+.3f},{q[3]:+.3f}) "
        f"acc=({a[0]:+.2f},{a[1]:+.2f},{a[2]:+.2f}) "
        f"gyro=({g[0]:+.2f},{g[1]:+.2f},{g[2]:+.2f}) "
        f"btnL=0x{p['left_buttons']:016x} btnR=0x{p['right_buttons']:016x} "
        f"stickL=({p['left_stick'][0]:+6d},{p['left_stick'][1]:+6d}) "
        f"stickR=({p['right_stick'][0]:+6d},{p['right_stick'][1]:+6d})"
    )


def selftest():
    # Monta um pacote válido e valida decode + rejeição de inválidos.
    from importlib import util
    import os
    sender_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_switch_sender.py")
    spec = util.spec_from_file_location("fake_switch_sender", sender_path)
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    raw = mod.build_packet(42, 1700000000000000, 0.5)
    p = decode_packet(raw)
    assert p is not None
    assert p["seq"] == 42 and p["timestamp_us"] == 1700000000000000
    assert decode_packet(raw[:-1]) is None
    assert decode_packet(b"\x00" * 168) is None
    bad = bytearray(raw)
    bad[0] ^= 0xFF
    assert decode_packet(bytes(bad)) is None
    print("[selftest] OK: decode 168B, rejeita tamanho errado e magic inválido")


def main():
    ap = argparse.ArgumentParser(description="Inspetor UDP de SwitchVrPacket")
    ap.add_argument("--port", type=int, default=29750)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--seconds", type=float, default=0.0, help="0 = infinito")
    ap.add_argument("--max-packets", type=int, default=0, help="0 = sem limite")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return 0

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.bind, args.port))
    sock.settimeout(0.2)

    print(f"[inspector] escutando UDP {args.bind}:{args.port} (seconds={args.seconds or 'inf'}, max={args.max_packets or 'inf'})")

    start = time.perf_counter()
    last_report = start
    total = 0
    valid = 0
    invalid = 0
    lost = 0
    last_seq = None
    last_p = None
    sec_count = 0

    try:
        while True:
            now = time.perf_counter()
            if args.seconds > 0 and now - start >= args.seconds:
                break
            if args.max_packets > 0 and total >= args.max_packets:
                break

            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                data = None
            if data is not None:
                total += 1
                sec_count += 1
                p = decode_packet(data)
                if p is None:
                    invalid += 1
                else:
                    valid += 1
                    if last_seq is not None:
                        expected = (last_seq + 1) & 0xFFFFFFFF
                        if p["seq"] != expected:
                            delta = (p["seq"] - expected) & 0xFFFFFFFF
                            lost += delta
                            if args.verbose:
                                print(f"[inspector] gap: seq {last_seq} -> {p['seq']} ({delta} perdidos) from {addr[0]}:{addr[1]}")
                    last_seq = p["seq"]
                    last_p = p
                    if args.verbose:
                        print(format_packet(p))

            now = time.perf_counter()
            if now - last_report >= 1.0:
                dt = now - last_report
                pps = sec_count / dt
                if last_p is not None:
                    q = last_p["hmd"]["quat"]
                    a = last_p["hmd"]["acc"]
                    g = last_p["hmd"]["gyro"]
                    print(
                        f"[inspector] {pps:6.1f} pkt/s | valid={valid} invalid={invalid} lost={lost} | "
                        f"seq={last_p['seq']} ts_us={last_p['timestamp_us']} | "
                        f"quat=({q[0]:+.3f},{q[1]:+.3f},{q[2]:+.3f},{q[3]:+.3f}) "
                        f"acc=({a[0]:+.2f},{a[1]:+.2f},{a[2]:+.2f}) "
                        f"gyro=({g[0]:+.2f},{g[1]:+.2f},{g[2]:+.2f}) | "
                        f"btnL=0x{last_p['left_buttons']:016x} btnR=0x{last_p['right_buttons']:016x} | "
                        f"stickL=({last_p['left_stick'][0]:+6d},{last_p['left_stick'][1]:+6d}) "
                        f"stickR=({last_p['right_stick'][0]:+6d},{last_p['right_stick'][1]:+6d})"
                    )
                else:
                    print(f"[inspector] {pps:6.1f} pkt/s | valid={valid} invalid={invalid} lost={lost} | sem pacote válido")
                last_report = now
                sec_count = 0
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()
        elapsed = time.perf_counter() - start
        print(
            f"[inspector] fim: {total} recebidos ({total / max(elapsed, 1e-6):.1f} pkt/s), "
            f"valid={valid} invalid={invalid} lost={lost} em {elapsed:.2f}s"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
