#!/usr/bin/env python3
"""Simulador do Switch: envia SwitchVrPacket (168 bytes, packed, little-endian) via UDP."""

import argparse
import math
import socket
import struct
import sys
import time

MAGIC = 0x53575652  # "SWVR"
IMU_STRUCT = struct.Struct("<10f")  # acc[3], gyro[3], quat[4] (w,x,y,z)
PKT_STRUCT = struct.Struct("<IIQ" + "10f" * 3 + "QQ" + "ii" * 2)
assert PKT_STRUCT.size == 168, f"tamanho inesperado: {PKT_STRUCT.size}"
assert IMU_STRUCT.size == 40


def quat_mul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def quat_conj(q):
    return (q[0], -q[1], -q[2], -q[3])


def quat_normalize(q):
    n = math.sqrt(sum(c * c for c in q)) or 1.0
    return tuple(c / n for c in q)


def quat_rotate(q, v):
    qv = (0.0, v[0], v[1], v[2])
    r = quat_mul(quat_mul(q, qv), quat_conj(q))
    return (r[1], r[2], r[3])


def quat_from_yaw_pitch(yaw, pitch, roll=0.0):
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    qy = (cy, 0.0, sy, 0.0)
    qx = (cp, sp, 0.0, 0.0)
    qz = (cr, 0.0, 0.0, sr)
    return quat_normalize(quat_mul(quat_mul(qy, qx), qz))


def gravity_sensor_frame(q):
    """Aceleração de gravidade (1g, mundo +Y) expressa no frame do sensor."""
    return quat_rotate(quat_conj(q), (0.0, 1.0, 0.0))


def build_packet(seq, ts_us, t):
    # Cabeça balançando suavemente: yaw e pitch senoidais; gyro ~ derivada.
    wy, wp = 2 * math.pi * 0.20, 2 * math.pi * 0.31
    yaw = 0.55 * math.sin(wy * t)
    pitch = 0.35 * math.sin(wp * t)
    yaw_dot = 0.55 * wy * math.cos(wy * t)
    pitch_dot = 0.35 * wp * math.cos(wp * t)
    q_hmd = quat_from_yaw_pitch(yaw, pitch)
    acc_hmd = gravity_sensor_frame(q_hmd)
    gyro_hmd = (pitch_dot, yaw_dot, 0.0)
    hmd = (*acc_hmd, *gyro_hmd, *q_hmd)

    # Joy-Cons com pequena oscilação.
    q_l = quat_from_yaw_pitch(0.08 * math.sin(1.9 * t), 0.06 * math.sin(2.3 * t))
    q_r = quat_from_yaw_pitch(-0.08 * math.sin(1.7 * t), 0.06 * math.sin(2.1 * t))
    left_imu = (
        *gravity_sensor_frame(q_l),
        0.10 * math.cos(1.9 * t), 0.12 * math.cos(2.3 * t), 0.02 * math.sin(t),
        *q_l,
    )
    right_imu = (
        *gravity_sensor_frame(q_r),
        -0.10 * math.cos(1.7 * t), 0.12 * math.cos(2.1 * t), -0.02 * math.sin(t),
        *q_r,
    )

    # Botões alternando bits; sticks variando.
    left_buttons = 1 << (int(t * 2.0) % 32)
    right_buttons = 1 << ((int(t * 2.0) + 8) % 32)
    left_stick = (int(30000 * math.sin(1.3 * t)), int(30000 * math.cos(0.9 * t)))
    right_stick = (int(30000 * math.cos(1.1 * t)), int(30000 * math.sin(0.7 * t)))

    return PKT_STRUCT.pack(
        MAGIC, seq & 0xFFFFFFFF, ts_us,
        *hmd, *left_imu, *right_imu,
        left_buttons, right_buttons,
        *left_stick, *right_stick,
    )


def selftest():
    q = quat_from_yaw_pitch(0.4, -0.2)
    assert abs(math.sqrt(sum(c * c for c in q)) - 1.0) < 1e-6
    g = gravity_sensor_frame(q)
    assert abs(math.sqrt(sum(c * c for c in g)) - 1.0) < 1e-5
    # Rotação identidade -> gravidade em +Y.
    assert gravity_sensor_frame((1.0, 0.0, 0.0, 0.0))[1] > 0.999

    pk = build_packet(7, 1700000000123456, 1.25)
    assert len(pk) == 168
    fields = PKT_STRUCT.unpack(pk)
    assert fields[0] == MAGIC and fields[1] == 7 and fields[2] == 1700000000123456
    # quat do HMD normalizado
    qw, qx, qy, qz = fields[9:13]
    assert abs(math.sqrt(qw*qw + qx*qx + qy*qy + qz*qz) - 1.0) < 1e-5
    # pacotes consecutivos mudam (movimento sintético)
    assert build_packet(8, 1700000000128456, 1.255) != pk
    # magic no fio em little-endian = "RVWS"
    assert pk[0:4] == b"RVWS"
    print("[selftest] OK: struct 168 bytes, magic, quat normalizado, snapshot consistente")


def main():
    ap = argparse.ArgumentParser(description="Simulador UDP do Switch (SwitchVrPacket 168B)")
    ap.add_argument("--ip", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=29750)
    ap.add_argument("--rate", type=float, default=200.0, help="Hz (default 200)")
    ap.add_argument("--duration", type=float, default=0.0, help="segundos (0 = infinito)")
    ap.add_argument("--seq-start", type=int, default=0)
    ap.add_argument("--selftest", action="store_true", help="roda asserts e sai sem rede")
    args = ap.parse_args()

    if args.selftest:
        selftest()
        return 0

    assert args.rate > 0
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dest = (args.ip, args.port)
    period = 1.0 / args.rate
    t0 = time.perf_counter()
    t_start_wall = time.time()
    seq = args.seq_start
    sent = 0
    last_report = t0 - 1.0
    last_report_count = 0

    print(f"[fake-switch] -> {args.ip}:{args.port} rate={args.rate:g}Hz duration={args.duration or 'inf'}s")
    try:
        while True:
            now = time.perf_counter()
            elapsed = now - t0
            if args.duration > 0 and elapsed >= args.duration:
                break
            # timestamp_us = epoch em microssegundos
            ts_us = time.time_ns() // 1000
            simul_t = elapsed
            sock.sendto(build_packet(seq, ts_us, simul_t), dest)
            seq = (seq + 1) & 0xFFFFFFFF
            sent += 1

            if now - last_report >= 1.0:
                dt = now - last_report
                rate_real = (sent - last_report_count) / dt
                print(f"[fake-switch] t={elapsed:5.1f}s seq={seq - 1} rate={rate_real:6.1f} pkt/s sent={sent}")
                last_report = now
                last_report_count = sent

            # dorme até o próximo tick (compensa drift até o alvo)
            target = t0 + (sent) * period
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -0.25:
                # muito atrasado: ressincroniza para não acumular
                t0 = time.perf_counter() - sent * period
    except KeyboardInterrupt:
        pass
    finally:
        total_t = time.perf_counter() - t0
        sock.close()
        print(f"[fake-switch] fim: {sent} pacotes em {total_t:.2f}s ({sent / max(total_t, 1e-6):.1f} pkt/s), seq={seq - 1}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
