# Arquitetura — SwitchVR-Horizon

## Decisões fechadas (16/12/2026)

- **HMD = tablet do Switch** em óculos Cardboard. **Controles = Joy-Cons** (lidos pelo Switch, sem Bluetooth no PC).
- **Câmera = celular** (inicialmente Galaxy S25 Ultra; depois Galaxy Note 9) na mesma rede do PC.
- **Alvo:** jogos parados/sentados (VRChat, Job Simulator) com locomoção pelo analógico.
- **Plataforma:** Linux primeiro (CachyOS). Windows depois. Switch sempre em Horizon OS/Atmosphère.
- **Stack:** Rust (daemon) + Python (visão MediaPipe) + C/libnx (Switch).
- **Licença:** MIT com crédito obrigatório a Eduardo Felix (DuduSync).

## Fluxo de dados

```text
[Switch tablet (HMD) + Joy-Con L/R] --UDP 29750 (SwitchVrPacket, ~200Hz)--> [pc-daemon Rust]
[Celular (1 câmera)] --RTSP/MJPEG/USB--> [vision-engine Python] --UDP 29740 JSON--> [pc-daemon Rust]
                                                                                |
                                                                     One Euro + AHRS + fusão + IK
                                                                                |
                                                                     OSC 39570 --> VMT/SteamVR
```

### Protocolo Switch -> PC (`SwitchVrPacket`, 168 bytes, little-endian, packed)

```text
offset  size  campo
0       4     magic = 0x53575652 ("SWVR")
4       4     seq (u32)
8       8     timestamp_us (u64; no Switch e' tick monotônico, no simulador e' epoch)
16      40    hmd:       ImuData { acc[3], gyro[3], quat[4] } (f32; quat w,x,y,z)
56      40    left_imu:  ImuData
96      40    right_imu: ImuData
136     8     left_buttons (u64)
144     8     right_buttons (u64)
152     8     left_stick:  [i32; 2] (x, y)
160     8     right_stick: [i32; 2] (x, y)
```

> `timestamp_us` do Switch é tick monotônico (`armGetSystemTick`), não epoch — o daemon alinha os relógios na chegada.

### Visão (Python -> Rust, UDP 127.0.0.1:29740, JSON)

Payload mínimo (compatível com a spec, com campos extras opcionais `body` e `head_pos`):

```json
{
  "ts_us": 1734399123456789,
  "frame_id": 4201,
  "head_pos": [0.0, 1.6, 0.0],
  "pose_world": [[0.0, 0.0, 0.0, 0.99]],
  "body": {
    "left_shoulder": [x, y, z], "right_shoulder": [x, y, z],
    "left_elbow": [x, y, z], "right_elbow": [x, y, z],
    "left_wrist": [x, y, z], "right_wrist": [x, y, z],
    "left_hip": [x, y, z], "right_hip": [x, y, z],
    "left_knee": [x, y, z], "right_knee": [x, y, z],
    "left_ankle": [x, y, z], "right_ankle": [x, y, z]
  },
  "left_hand":  { "detected": true, "confidence": 0.94, "wrist": [0.22, 0.15, -0.35], "curl": [0.1,0.2,0.85,0.9,0.9] },
  "right_hand": { "detected": true, "confidence": 0.91, "wrist": [-0.25, 0.12, -0.40], "curl": [0.0,0.05,0.1,0.1,0.1] }
}
```

Posições em metros, sistema SteamVR: **Y para cima, -Z para frente, X para a direita**.

### OSC -> VMT (UDP 127.0.0.1:39570)

- `/VMT/Room/Unity`: `[i index, i enable, i timeoffset, f x, f y, f z, f qx, f qy, f qz, f qw]`
- Índices usados: 0 HMD, 1 mão esq. (Index L), 2 mão dir. (Index R), 3 quadril, 4 pé esq., 5 pé dir.

## Achados de pesquisa (16/12/2026)

- **VMT no Linux**: o VMT só publica binário Windows, mas compila como driver `.so` no Linux com poucos patches — ver `NewYorkImperialist/myphonevision` `tools/linux/vmt.sh` (VMT v0.15 `336155b`, g++ shared, `vrpathreg.sh adddriver`, `setting.json` com `RoomMatrix` identidade). Fica como referência para instalar o VMT no PC Linux.
- **OSC VMT (porta 39570)**: `/VMT/Room/Driver` (OpenVR right-handed) `int index, int enable(0 off/1 tracker/2 L ctrl/3 R ctrl/5 L Index/6 R Index), float timeoffset, x,y,z, qx,qy,qz,qw`. Skeleton: `/VMT/Skeleton/Scalar index, boneSet(0 RootAndWrist,1 Thumb,2 Index,3 Middle,4 Ring,5 Pinky), value(0 fechado..1 aberto), int 0, int 0` + `/VMT/Skeleton/Apply index, float 0` (obrigatório). Inputs Index-compatible: Button 0 System, 1 A, 3 B; Trigger 0 Trigger, 1 Grip, 2 Grip Force, 3..6 Finger Index..Pinky; Joystick 0 Trackpad, 1 Thumb. Rotas: `/VMT/Input/Button`, `/VMT/Input/Trigger`, `/VMT/Input/Joystick` (+ `/Touch`, `/Click`).
- **Caminho do HMD (proposta)**: `oneup03/VRto3D` funciona como driver OpenVR de HMD no Linux e renderiza em `output_mode: "SbS"` numa janela/projeção; `Sunshine` captura e manda pro `Artemis-Switch` (NVDEC/deko3d) exibindo 2×640×720. Sem reprojeção local no Switch (custo: latência; foco em jogos parados/sentados). SteamVR ainda não está instalado no PC.
- **Alternativa comprovada no Linux**: `myphonevision` usa ALVR v21 (servidor Linux) + iPhone com cliente próprio e VMT compilado no Linux — mostra que o ecossistema VMT/ALVR funciona no Linux; e o PhoneVR/ALVR app Android é caminho mais curto se precisarmos validar fusão com HMD de celular antes.
- **Switch libnx**: IMU do tablet/console = `SevenSixAxisSensor` (quaternion XYZW em `unk_x18[6..9]` do estado; LIFO 33, ~200 Hz); placeholder `(0,0,-1)` existe no stream Handheld no HOME (detectar). Joy-Cons destacados = `hidGetSixAxisSensorHandles` com `HidNpadIdType_No1`/`NpadJoyLeft` e `No2`/`NpadJoyRight` (LIFO 17; pacotes BT de 15 ms com 3 amostras a ~200 Hz → dedupe por `sampling_number`). Não existe `HidNpadStyleTag_NpadConsole` na libnx 4.12 (o sensor do console é o SevenSix).
- **devkitPro sem root**: `pkg.devkitpro.org` responde com User-Agent de navegador; pacotes `.pkg.tar.zst` extraíveis em `~/devkitpro` com `--strip-components=2` (opt/devkitpro/...). `DEVKITPRO`/`DEVKITA64` são relocáveis.

## Roadmap de UI/UX (depois que o pipeline funcionar manualmente)

- App desktop (Linux) com interface polida e configuração guiada (fontes, modelos, calibração, status, botões de iniciar/parar).
- App de celular para a câmera com **pareamento por QR Code**: o app do PC mostra o QR; o celular escaneia, descobre IP/porta e vincula a câmera automaticamente.
- Por enquanto: CLI/scripts manuais; não investir em UI antes da Fase 1-2 funcionar.

## Implementado além do MVP inicial (16/12/2026)

- **pc-daemon**: bridge OpenTrack UDP (`opentrack.rs`, 48 bytes, 100 Hz) envia rotacao do HMD (quaternion→YPR) e posicao da visao em delta XYZ para o VRto3D (`use_open_track: true`, porta 4242). Env: `SWVR_OPENTRACK=0`, `SWVR_OPENTRACK_POS=0`, `SWVR_OPENTRACK_BASE_Y=1.6`.
- **switch-app/sensor-daemon-sysmodule**: sysmodule Atmosphère (Title ID `4200000000007E10`, `exefs.nsp` + `toolbox.json` em `dist/atmosphere/contents/...`) para rodar em background junto com o Artemis-Switch; compilado com devkitPro local.
- **phone-camera**: servidor HTTPS+aiohttp no PC (`phone-camera/server.py`) com QR Code de pareamento, dashboard e app de camera no navegador do celular; frames JPEG via WebSocket → SharedFrame `swvr_frame_phone`; `tracker_pipeline.py --frame-shm swvr_frame_phone` consome direto.
- **VMT Linux**: `tools/linux/build_vmt_linux.sh` baixa/patcheia/compila o VMT v0.15 como `.so` (`~/.local/share/swvr/vmt-linux/vmt/bin/linux64/driver_vmt.so`) e registra via `vrpathreg.sh` quando o SteamVR existir.
- **VRto3D**: release V5.1.0 baixada/extraida em `~/.local/share/swvr/vrto3d/vrto3d-linux64/`; falta SteamVR instalado (requer login Steam no cliente).
- **Flags:** `SWVR_OPENTRACK*` no daemon; `--frame-shm` no tracker_pipeline; `SWVR_VMT_ADDR`; portas 29750 (Switch), 29740 (visao), 39570 (VMT), 4242 (OpenTrack).

## Furos conhecidos e plano de ataque

1. **Driver de HMD + vídeo SBS:** a spec não define quem cria o HMD virtual no SteamVR nem como o SBS chega ao Switch. Caminhos: driver OpenVR Linux custom + stream SBS (Artemis-Switch/Moonlight ou pipe próprio) ou usar S25+ALVR/PhoneVR só para validar a fusão antes. Ver `docs/` conforme pesquisa evoluir.
2. **`.nro` não roda junto com o Artemis-Switch (foreground):** o sensor-daemon deve virar sysmodule Atmosphère (exefs.nsp) ou ser embutido em um fork do Artemis. Na Fase 3 o mesmo código é testado como `.nro` (hbmenu/Ryujinx).
3. **IMU do tablet com Joy-Cons soltos (tabletop):** validar `HidNpadStyleTag_NpadConsole`; não assumir o sensor Handheld do SWOTS (que ignora Joy-Cons destacados).
4. **Latência motion-to-photon:** sem reprojeção local no Switch, o IMU da cabeça atravessa o Wi-Fi duas vezes. Mitigar com foco em jogos parados/sentados + recenter; medir cedo.
5. **Visão monocular:** Z do MediaPipe inverte sinal (corrigir como no JoyConVr, dobrando para frente do tronco); mão pequena no frame → Smart Crop ROI 256x256; sem visão das costas.
