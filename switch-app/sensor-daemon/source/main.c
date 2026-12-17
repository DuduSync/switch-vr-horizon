// SwitchVR-Horizon — sensor-daemon (homebrew .nro para Nintendo Switch, libnx)
// Le IMU do tablet (SevenSixAxisSensor) + Joy-Cons destacados (SixAxisSensor Npad),
// botoes e analogicos, e envia SwitchVrPacket (168 bytes, packed, little-endian) via UDP ~200Hz.

#include <switch.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <math.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#define SWVR_MAGIC 0x53575652u // "SWVR"

#pragma pack(push, 1)
typedef struct {
    float acc[3];  // acelerometro (G)
    float gyro[3]; // giroscopio (rad/s)
    float quat[4]; // quaternion (w, x, y, z)
} ImuData;

typedef struct {
    uint32_t magic;
    uint32_t seq;
    uint64_t timestamp_us;
    ImuData hmd;
    ImuData left_imu;
    ImuData right_imu;
    uint64_t left_buttons;
    uint64_t right_buttons;
    int32_t left_stick[2];
    int32_t right_stick[2];
} SwitchVrPacket;
#pragma pack(pop)

_Static_assert(sizeof(ImuData) == 40, "ImuData deve ter 40 bytes");
_Static_assert(sizeof(SwitchVrPacket) == 168, "SwitchVrPacket deve ter 168 bytes");

//--------------------- helpers ---------------------

static inline ImuData imu_zero(void) {
    ImuData imu;
    memset(&imu, 0, sizeof(imu));
    imu.quat[0] = 1.0f;
    return imu;
}

// Sampling number wrap-safe: true se cur for mais novo que prev
static inline bool sampling_newer(u64 cur, u64 prev) {
    u64 delta = cur - prev;
    return delta != 0 && delta < (1ULL << 63);
}

static inline u64 tick_to_us(u64 tick, u64 freq) {
    return (tick / freq) * 1000000ULL + ((tick % freq) * 1000000ULL) / freq;
}

// SevenSix: unk_x18[0..2]=accel, [3..5]=gyro, [6..9]=quat XYZW (fusion da libnx/hid)
static ImuData seven_six_to_imu(const HidSevenSixAxisSensorState *s) {
    const float *v = s->unk_x18;
    float ax = v[0], ay = v[1], az = v[2];
    float gx = v[3], gy = v[4], gz = v[5];
    float qx = v[6], qy = v[7], qz = v[8], qw = v[9];

    float anorm = sqrtf(ax * ax + ay * ay + az * az);
    float gnorm = sqrtf(gx * gx + gy * gy + gz * gz);

    // Placeholder do HOME / stream zerado: accel ~(0,0,-1) com gyro zero ou norma < 0.10g
    bool placeholder =
        anorm < 0.10f ||
        (fabsf(ax) <= 1e-4f && fabsf(ay) <= 1e-4f && fabsf(az + 1.0f) <= 1e-4f && gnorm <= 1e-4f);
    if (placeholder)
        return imu_zero();

    ImuData imu;
    imu.acc[0] = ax; imu.acc[1] = ay; imu.acc[2] = az;
    imu.gyro[0] = gx; imu.gyro[1] = gy; imu.gyro[2] = gz;

    float qn = sqrtf(qw * qw + qx * qx + qy * qy + qz * qz);
    if (qn > 1e-6f) {
        imu.quat[0] = qw / qn;
        imu.quat[1] = qx / qn;
        imu.quat[2] = qy / qn;
        imu.quat[3] = qz / qn;
    } else {
        imu.quat[0] = 1.0f;
        imu.quat[1] = imu.quat[2] = imu.quat[3] = 0.0f;
    }
    return imu;
}

// Joy-Con: libnx expoe acceleration/angular_velocity/direction (matriz 3x3), sem quaternion.
// Mantemos quat identidade; o pc-daemon funde via accel/gyro.
static ImuData npad_to_imu(const HidSixAxisSensorState *s) {
    ImuData imu;
    imu.acc[0] = s->acceleration.x;
    imu.acc[1] = s->acceleration.y;
    imu.acc[2] = s->acceleration.z;
    imu.gyro[0] = s->angular_velocity.x;
    imu.gyro[1] = s->angular_velocity.y;
    imu.gyro[2] = s->angular_velocity.z;
    imu.quat[0] = 1.0f;
    imu.quat[1] = imu.quat[2] = imu.quat[3] = 0.0f;
    return imu;
}

static void load_config(char *ip_out, size_t ip_size, uint16_t *port_out) {
    strncpy(ip_out, "192.168.100.100", ip_size - 1);
    ip_out[ip_size - 1] = '\0';
    *port_out = 29750;

    FILE *f = fopen("sdmc:/switch/swvr.conf", "r");
    if (!f)
        return;

    char line[128];
    if (fgets(line, sizeof(line), f)) {
        char ip[64];
        int port = 0;
        if (sscanf(line, "%63s %d", ip, &port) == 2 && port > 0 && port <= 65535) {
            struct in_addr tmp;
            if (inet_pton(AF_INET, ip, &tmp) == 1) {
                snprintf(ip_out, ip_size, "%s", ip);
                *port_out = (uint16_t)port;
            }
        }
    }
    fclose(f);
}

static void print_rc(const char *what, Result rc) {
    printf("%-22s rc=0x%08X %s\n", what, (unsigned)rc, R_SUCCEEDED(rc) ? "OK" : "FAIL");
    consoleUpdate(NULL);
}

static bool start_sixaxis_handle(HidSixAxisSensorHandle *h, HidNpadIdType id, HidNpadStyleTag style, Result *rc_out) {
    Result rc = hidGetSixAxisSensorHandles(h, 1, id, style);
    if (R_FAILED(rc)) {
        *rc_out = rc;
        return false;
    }
    rc = hidStartSixAxisSensor(*h);
    *rc_out = rc;
    return R_SUCCEEDED(rc);
}

// Arrays de estados ficam em BSS (evita ~6KB de stack no thread principal).
static HidSevenSixAxisSensorState g_hmd_states[0x21];
static HidSixAxisSensorState g_left_states[17];
static HidSixAxisSensorState g_right_states[17];

//--------------------- main ---------------------

int main(int argc, char **argv) {
    (void)argc;
    (void)argv;

    consoleInit(NULL);
    printf("SwitchVR sensor-daemon\n");
    printf("iniciando...\n");
    consoleUpdate(NULL);

    Result rc_sockinit = socketInitializeDefault();
    print_rc("socketInitialize", rc_sockinit);

    char server_ip[64];
    uint16_t server_port;
    load_config(server_ip, sizeof(server_ip), &server_port);

    int sock = -1;
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    if (R_SUCCEEDED(rc_sockinit)) {
        sock = socket(AF_INET, SOCK_DGRAM, 0);
        addr.sin_family = AF_INET;
        addr.sin_port = htons(server_port);
        if (inet_pton(AF_INET, server_ip, &addr.sin_addr) != 1) {
            addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        }
    }
    printf("UDP -> %s:%u sock=%d\n", server_ip, (unsigned)server_port, sock);
    consoleUpdate(NULL);

    // Npad + sete-six: cada etapa imprime o Result e nao derruba o daemon.
    hidInitializeNpad();
    printf("hidInitializeNpad     ok\n");

    Result rc = hidSetSupportedNpadStyleSet(HidNpadStyleSet_NpadStandard);
    print_rc("SetNpadStyleSet", rc);

    HidNpadIdType supported_ids[2] = { HidNpadIdType_No1, HidNpadIdType_No2 };
    rc = hidSetSupportedNpadIdType(supported_ids, 2);
    print_rc("SetSupportedNpadId", rc);

    // IMU do tablet (SevenSix)
    Result rc_ss_init = hidInitializeSevenSixAxisSensor();
    print_rc("SevenSix init", rc_ss_init);
    bool hmd_ok = R_SUCCEEDED(rc_ss_init);
    if (hmd_ok) {
        Result rc_ss_start = hidStartSevenSixAxisSensor();
        print_rc("SevenSix start", rc_ss_start);
        if (R_FAILED(rc_ss_start)) {
            hidFinalizeSevenSixAxisSensor();
            hmd_ok = false;
        }
    }

    // Joy-Cons destacados (No1/JoyLeft, No2/JoyRight)
    PadState left_pad, right_pad;
    padInitialize(&left_pad, HidNpadIdType_No1);
    padInitialize(&right_pad, HidNpadIdType_No2);

    HidSixAxisSensorHandle left_handle = {0}, right_handle = {0};
    Result rc_l = 0, rc_r = 0;
    bool left_ok = start_sixaxis_handle(&left_handle, HidNpadIdType_No1, HidNpadStyleTag_NpadJoyLeft, &rc_l);
    print_rc("JoyL sixaxis", rc_l);
    bool right_ok = start_sixaxis_handle(&right_handle, HidNpadIdType_No2, HidNpadStyleTag_NpadJoyRight, &rc_r);
    print_rc("JoyR sixaxis", rc_r);

    printf("HMD=%s L=%s R=%s\n", hmd_ok ? "on" : "off", left_ok ? "on" : "off", right_ok ? "on" : "off");
    printf("daemon rodando (HOME para sair)\n");
    consoleUpdate(NULL);

    ImuData hmd_cur = imu_zero();
    ImuData left_cur = imu_zero();
    ImuData right_cur = imu_zero();

    u64 hmd_last = 0, left_last = 0, right_last = 0;
    bool hmd_has = false, left_has = false, right_has = false;

    uint32_t seq = 0;
    u64 pkts_total = 0, pkts_sec = 0;
    u64 last_log_tick = armGetSystemTick();
    u64 last_retry_tick = last_log_tick;
    u64 tick_freq = armGetSystemTickFreq();
    u64 period_ticks = tick_freq / 200; // 200 Hz
    u64 next_tick = armGetSystemTick() + period_ticks;

    while (appletMainLoop()) {
        padUpdate(&left_pad);
        padUpdate(&right_pad);

        uint64_t left_buttons = padGetButtons(&left_pad);
        uint64_t right_buttons = padGetButtons(&right_pad);
        // JoyLeft usa analog_stick_l (sticks[0]); JoyRight usa analog_stick_r (sticks[1]).
        HidAnalogStickState ls = padGetStickPos(&left_pad, 0);
        if (ls.x == 0 && ls.y == 0) ls = padGetStickPos(&left_pad, 1);
        HidAnalogStickState rs = padGetStickPos(&right_pad, 1);
        if (rs.x == 0 && rs.y == 0) rs = padGetStickPos(&right_pad, 0);

        // Retenta handles de Joy-Con a cada ~1s se falharam
        u64 now_tick = armGetSystemTick();
        if ((!left_ok || !right_ok) && (now_tick - last_retry_tick) >= tick_freq) {
            last_retry_tick = now_tick;
            if (!left_ok) {
                Result retry_rc = 0;
                left_ok = start_sixaxis_handle(&left_handle, HidNpadIdType_No1, HidNpadStyleTag_NpadJoyLeft, &retry_rc);
                if (left_ok) print_rc("JoyL sixaxis retry", retry_rc);
            }
            if (!right_ok) {
                Result retry_rc = 0;
                right_ok = start_sixaxis_handle(&right_handle, HidNpadIdType_No2, HidNpadStyleTag_NpadJoyRight, &retry_rc);
                if (right_ok) print_rc("JoyR sixaxis retry", retry_rc);
            }
        }

        // Drena os LIFOs em ordem cronologica (libnx devolve newest-first) e guarda
        // sempre o estado mais novo visto desde a ultima iteracao.
        if (hmd_ok) {
            size_t total = 0;
            if (R_SUCCEEDED(hidGetSevenSixAxisSensorStates(g_hmd_states, 0x21, &total))) {
                if (total > 0x21) total = 0x21;
                for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                    u64 sn = g_hmd_states[i].sampling_number;
                    if (!hmd_has || sampling_newer(sn, hmd_last)) {
                        hmd_cur = seven_six_to_imu(&g_hmd_states[i]);
                        hmd_last = sn;
                        hmd_has = true;
                    }
                }
            }
        }

        if (left_ok) {
            size_t total = hidGetSixAxisSensorStates(left_handle, g_left_states, 17);
            if (total > 17) total = 17;
            for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                u64 sn = g_left_states[i].sampling_number;
                if (!left_has || sampling_newer(sn, left_last)) {
                    left_cur = npad_to_imu(&g_left_states[i]);
                    left_last = sn;
                    left_has = true;
                }
            }
        }

        if (right_ok) {
            size_t total = hidGetSixAxisSensorStates(right_handle, g_right_states, 17);
            if (total > 17) total = 17;
            for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                u64 sn = g_right_states[i].sampling_number;
                if (!right_has || sampling_newer(sn, right_last)) {
                    right_cur = npad_to_imu(&g_right_states[i]);
                    right_last = sn;
                    right_has = true;
                }
            }
        }

        // Envia 1 pacote a 200 Hz (estado mais recente; segura o ultimo IMU entre amostras).
        SwitchVrPacket pkt;
        memset(&pkt, 0, sizeof(pkt));
        pkt.magic = SWVR_MAGIC;
        pkt.seq = seq++;
        pkt.timestamp_us = tick_to_us(armGetSystemTick(), tick_freq);
        pkt.hmd = hmd_cur;
        pkt.left_imu = left_cur;
        pkt.right_imu = right_cur;
        pkt.left_buttons = left_buttons;
        pkt.right_buttons = right_buttons;
        pkt.left_stick[0] = ls.x;
        pkt.left_stick[1] = ls.y;
        pkt.right_stick[0] = rs.x;
        pkt.right_stick[1] = rs.y;

        if (sock >= 0)
            sendto(sock, &pkt, sizeof(pkt), 0, (struct sockaddr *)&addr, sizeof(addr));
        pkts_total++;
        pkts_sec++;

        // Log 1x por segundo sem travar o loop
        if ((now_tick - last_log_tick) >= tick_freq) {
            last_log_tick = now_tick;
            printf("pkts/s=%llu total=%llu hmd=%s L=%s R=%s\n",
                   (unsigned long long)pkts_sec, (unsigned long long)pkts_total,
                   hmd_ok ? "on" : "off", left_ok ? "on" : "off", right_ok ? "on" : "off");
            printf("acc=%.2f,%.2f,%.2f gyro=%.2f,%.2f,%.2f\n",
                   hmd_cur.acc[0], hmd_cur.acc[1], hmd_cur.acc[2],
                   hmd_cur.gyro[0], hmd_cur.gyro[1], hmd_cur.gyro[2]);
            pkts_sec = 0;
            consoleUpdate(NULL);
        }

        // Pacing 200 Hz
        u64 after = armGetSystemTick();
        next_tick += period_ticks;
        if (next_tick > after) {
            u64 ns = (next_tick - after) * (1000000000ULL / tick_freq);
            if (ns > 0) svcSleepThread(ns);
        } else {
            next_tick = after;
        }
    }

    if (sock >= 0)
        close(sock);
    if (left_ok)
        hidStopSixAxisSensor(left_handle);
    if (right_ok)
        hidStopSixAxisSensor(right_handle);
    if (hmd_ok) {
        hidStopSevenSixAxisSensor();
        hidFinalizeSevenSixAxisSensor();
    }
    hidExit();
    if (R_SUCCEEDED(rc_sockinit))
        socketExit();
    consoleExit(NULL);
    return 0;
}
