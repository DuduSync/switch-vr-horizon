// SwitchVR-Horizon — sensor-daemon sysmodule do Atmosphere (libnx, exefs.nsp)
// Mesmo comportamento do sensor-daemon.nro (IMU tablet SevenSix + Joy-Cons destacados
// + botoes/sticks -> SwitchVrPacket 168 bytes via UDP ~200Hz), mas roda em background
// como sysmodule (AppletType_None), sem console/stdout.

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

//--------------------- configuracao de sysmodule ---------------------
u32 __nx_applet_type = AppletType_None;
u32 __nx_fs_num_sessions = 1;
u32 __nx_fsdev_direntry_cache_size = 1;

// Heap fixo no .bss (sysmodule nao tem o heap grande de applet).
#define INNER_HEAP_SIZE (2 * 1024 * 1024)
alignas(0x1000) static char nx_inner_heap[INNER_HEAP_SIZE];

void __libnx_initheap(void) {
    extern char *fake_heap_start;
    extern char *fake_heap_end;
    fake_heap_start = nx_inner_heap;
    fake_heap_end = nx_inner_heap + INNER_HEAP_SIZE;
}

void __appInit(void) {
    Result rc = smInitialize();
    if (R_FAILED(rc))
        fatalThrow(MAKERESULT(Module_HomebrewLoader, 1));

    rc = setsysInitialize();
    if (R_SUCCEEDED(rc)) {
        SetSysFirmwareVersion fw;
        if (R_SUCCEEDED(setsysGetFirmwareVersion(&fw)))
            hosversionSet(MAKEHOSVERSION(fw.major, fw.minor, fw.micro));
        setsysExit();
    }

    rc = fsInitialize();
    if (R_FAILED(rc))
        fatalThrow(MAKERESULT(Module_HomebrewLoader, 2));
    fsdevMountSdmc();

    rc = hidInitialize();
    if (R_FAILED(rc))
        fatalThrow(MAKERESULT(Module_HomebrewLoader, 3));
}

void __appExit(void) {
    socketExit();
    hidExit();
    fsExit();
    smExit();
}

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

static inline u64 tick_to_us(u64 tick) {
    u64 freq = armGetSystemTickFreq();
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

static bool start_sixaxis_handle(HidSixAxisSensorHandle *h, HidNpadIdType id, HidNpadStyleTag style) {
    if (R_FAILED(hidGetSixAxisSensorHandles(h, 1, id, style)))
        return false;
    if (R_FAILED(hidStartSixAxisSensor(*h)))
        return false;
    return true;
}

//--------------------- main ---------------------

int main(int argc, char **argv) {
    (void)argc;
    (void)argv;

    socketInitializeDefault();

    char server_ip[64];
    uint16_t server_port;
    load_config(server_ip, sizeof(server_ip), &server_port);

    int sock = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(server_port);
    inet_pton(AF_INET, server_ip, &addr.sin_addr);

    // IMU do tablet (SevenSix)
    bool hmd_ok = R_SUCCEEDED(hidInitializeSevenSixAxisSensor());
    if (hmd_ok && R_FAILED(hidStartSevenSixAxisSensor())) {
        hidFinalizeSevenSixAxisSensor();
        hmd_ok = false;
    }

    // Joy-Cons destacados (No1/JoyLeft, No2/JoyRight)
    hidInitializeNpad();
    hidSetSupportedNpadStyleSet(HidNpadStyleSet_NpadStandard);
    HidNpadIdType supported_ids[2] = { HidNpadIdType_No1, HidNpadIdType_No2 };
    hidSetSupportedNpadIdType(supported_ids, 2);

    PadState left_pad, right_pad;
    padInitialize(&left_pad, HidNpadIdType_No1);
    padInitialize(&right_pad, HidNpadIdType_No2);

    HidSixAxisSensorHandle left_handle = {0}, right_handle = {0};
    bool left_ok = start_sixaxis_handle(&left_handle, HidNpadIdType_No1, HidNpadStyleTag_NpadJoyLeft);
    bool right_ok = start_sixaxis_handle(&right_handle, HidNpadIdType_No2, HidNpadStyleTag_NpadJoyRight);

    ImuData hmd_cur = imu_zero();
    ImuData left_cur = imu_zero();
    ImuData right_cur = imu_zero();

    u64 hmd_last = 0, left_last = 0, right_last = 0;
    bool hmd_has = false, left_has = false, right_has = false;

    uint32_t seq = 0;
    u64 last_retry_tick = armGetSystemTick();
    u64 tick_freq = armGetSystemTickFreq();
    u64 period_ticks = tick_freq / 200; // 200 Hz
    u64 next_tick = armGetSystemTick() + period_ticks;

    HidSevenSixAxisSensorState hmd_states[0x21];
    HidSixAxisSensorState l_states[17];
    HidSixAxisSensorState r_states[17];

    for (;;) {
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
            if (!left_ok)
                left_ok = start_sixaxis_handle(&left_handle, HidNpadIdType_No1, HidNpadStyleTag_NpadJoyLeft);
            if (!right_ok)
                right_ok = start_sixaxis_handle(&right_handle, HidNpadIdType_No2, HidNpadStyleTag_NpadJoyRight);
        }

        // Drena os LIFOs em ordem cronologica (libnx devolve newest-first) e guarda
        // sempre o estado mais novo visto desde a ultima iteracao.
        if (hmd_ok) {
            size_t total = 0;
            if (R_SUCCEEDED(hidGetSevenSixAxisSensorStates(hmd_states, 0x21, &total))) {
                for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                    u64 sn = hmd_states[i].sampling_number;
                    if (!hmd_has || sampling_newer(sn, hmd_last)) {
                        hmd_cur = seven_six_to_imu(&hmd_states[i]);
                        hmd_last = sn;
                        hmd_has = true;
                    }
                }
            }
        }

        if (left_ok) {
            size_t total = hidGetSixAxisSensorStates(left_handle, l_states, 17);
            for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                u64 sn = l_states[i].sampling_number;
                if (!left_has || sampling_newer(sn, left_last)) {
                    left_cur = npad_to_imu(&l_states[i]);
                    left_last = sn;
                    left_has = true;
                }
            }
        }

        if (right_ok) {
            size_t total = hidGetSixAxisSensorStates(right_handle, r_states, 17);
            for (ssize_t i = (ssize_t)total - 1; i >= 0; i--) {
                u64 sn = r_states[i].sampling_number;
                if (!right_has || sampling_newer(sn, right_last)) {
                    right_cur = npad_to_imu(&r_states[i]);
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
        pkt.timestamp_us = tick_to_us(armGetSystemTick());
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
    return 0;
}
