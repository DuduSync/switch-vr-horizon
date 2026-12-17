# Guia de instalação e operação (Linux)

Passo-a-passo para ligar a stack completa neste PC. O que já está pronto na máquina:
- `pc-daemon/target/release/pc-daemon` (Rust) — corrigir/compilar com `cd pc-daemon && cargo build --release`.
- `vision-engine/.venv` com MediaPipe 1.4.0, OpenCV 5.1, aiohttp, qrcode; modelos em `vision-engine/models/`.
- `devkitPro` local em `~/devkitpro` (para recompilar Switch: `switch-app/`).
- `~/.local/share/swvr/vmt-linux/vmt/` — driver VMT Linux compilado (`tools/linux/build_vmt_linux.sh`).
- `~/.local/share/swvr/vrto3d/vrto3d-linux64/` — release V5.1.0 do VRto3D (extraída).
- `dist/switch/` — kit para copiar no SD (Artemis-Switch v1.5.5, sensor-daemon.nro, sysmodule, swvr.conf).

## 1. SteamVR (instalado e testado em 16/12/2026)

SteamVR (app 250820) foi instalado em `~/.local/share/Steam/steamapps/common/SteamVR`
pelo cliente Steam logado (`DuduSync`). Se precisar reinstalar:

```bash
steam steam://install/250820
# confirme:
ls ~/.local/share/Steam/steamapps/common/SteamVR/bin/vrpathreg.sh
```

Teste real já feito: `steam -applaunch 250820` subiu `vrserver` com HMD `vrto3d.VRto3D-1234`,
`vrto3d` renderizou (`vk_renderer: repack pipeline ready`) e o driver `vmt` registrou
os devices `VMT_0..VMT_57` (VMT_1/VMT_2 ativados pelos inputs do daemon).

## 2. VMT Linux + VRto3D

Já feito nesta máquina (16/12/2026):
- VMT compilado e registrado (`vrpathreg.sh show` lista `vmt : ~/.local/share/swvr/vmt-linux/vmt`).
- VRto3D instalado em `SteamVR/drivers/vrto3d` + `vrto3d_ctrl`; `steamvr.vrsettings` com
  `forceDriver: "vrto3d"`, `requireHmd: true`, `activateMultipleDrivers: true`.
- `~/.local/share/Steam/config/vrto3d/default_config.json` ajustado:
  `output_mode "SbS"`, `render_width 960`, `render_height 1080`, `hmd_height 1.6`,
  `use_open_track true`, `open_track_port 4242`, `async_enable false`.

Se for reinstalar:
```bash
cd ~/Projetos/SwitchVR-Horizon
tools/linux/build_vmt_linux.sh   # compila e registra via vrpathreg.sh em <SteamVR>
cd ~/.local/share/swvr/vrto3d/vrto3d-linux64 && ./install.sh --steam "$HOME/.local/share/Steam"
```

- VRto3D grava `forcedDriver: "vrto3d"` e `requireHmd: true` em `~/.local/share/Steam/config/steamvr.vrsettings`.
- No 1º launch do SteamVR gera `~/.local/share/Steam/config/vrto3d/default_config.json`.
  Ajuste (ou use o OSD `Ctrl+Home`):
  - `"output_mode": "SbS"`
  - `"render_width": 960, "render_height": 1080` (SBS 1920x1080; ou `640x720` p/ stream 1280x720)
  - `"display_index": 0`
  - `"use_open_track": true, "open_track_port": 4242`
  - `"async_enable": false`
- Se o fullscreen Wayland do GNOME atrapalhar: `VRTO3D_PRESENTER=x11 steam -applaunch 250820`.
- VMT: verificar que `~/.local/share/swvr/vmt-linux/vmt` foi registrado (`vrpathreg.sh`). O driver IEEE
  solicita RoomMatrix — `setting.json` já tem a identidade.

## 3. Sunshine (flatpak) -> Artemis-Switch

- Sunshine já roda em flatpak capturando `DP-1` via portal/PipeWire (token em
  `~/.var/app/dev.lizardbyte.app.Sunshine/config/sunshine/portal_token`).
- App `SteamVR (VRto3D SBS)` já adicionado ao `apps.json` local (reinicia o Sunshine para carregar).
- No Switch: copie `dist/switch/*` para o SD, abra `switch/Artemis-Switch/Artemis-Switch.nro` pelo hbmenu
  (title redirection/full RAM), conecte no PC e use perfil 16:9 720p60 (`Fit`, low latency).
- O stream mostra a janela SBS do VRto3D; 640x720 por olho no 720p.

## 4. Rodar a stack no PC

```bash
cd ~/Projetos/SwitchVR-Horizon

# (a) daemon: Switch UDP 29750 + visao UDP 29740 -> VMT 39570 + OpenTrack 4242
SWVR_OPENTRACK_BASE_Y=1.6 ./pc-daemon/target/release/pc-daemon

# (b) camera do celular com QR (outro terminal)
vision-engine/.venv/bin/python phone-camera/server.py
# escaneie o QR; no app toque "Ligar envio"

# (c) vision engine consumindo o frame do celular (outro terminal)
cd vision-engine
.venv/bin/python tracker_pipeline.py --frame-shm swvr_frame_phone \
  --model-pose models/pose_landmarker_full.task --model-face models/face_landmarker.task \
  --delegate gpu --face-delegate cpu --pose-fps 30 --hand-fps 15 --face-fps 15 \
  --publish-overlay swvr_frame_overlay --show
```

> GPU: o MediaPipe 1.4 aceita `--delegate gpu` no Linux via LiteRT WebGPU/Vulkan (RTX 5060).
> Pose+maos rodam na GPU (1 worker de maos pros 2 lados) e o rosto na CPU; com os rate limits
> acima o stack fica em ~15% de GPU e <1 core de CPU. Use `--delegate cpu` para forcar CPU.

Alternativa sem celular (webcam ou vídeo): `tracker_pipeline.py --source 0` (ou URL RTSP).
Teste offline sem celular/Switch: `python3 tools/synthetic_camera.py --image foto.png --shm swvr_frame_test --fps 60`
e depois `tracker_pipeline.py --frame-shm swvr_frame_test ...`.
Sem Switch físico: `python3 tools/fake_switch_sender.py --ip 127.0.0.1 --port 29750`.

No Switch (teste manual): rode `switch/sensor-daemon.nro` pelo hbmenu; ou use o sysmodule
(`atmosphere/contents/4200000000007E10/`) que roda em background junto com o Artemis.

## 5. Diagnóstico

- `python3 tools/udp_packet_inspector.py` — pacotes do Switch (200 Hz, perdas por `seq`).
- `vision-engine/.venv/bin/python tools/visualize_3d_pose.py` — esqueleto/maos 3D do JSON da visao.
- `SWVR_DRY_RUN=1` no daemon desliga envios OSC/OpenTrack; `SWVR_STATS_SECS=1` imprime 1x/s.
- Testes: `cd pc-daemon && cargo test` (24), `cd vision-engine && .venv/bin/python -m unittest discover -s tests` (17),
  `vision-engine/.venv/bin/python phone-camera/test_server.py`.

## 6. Ajustes que provavelmente vamos calibrar no hardware real

- Sinais/orientacao do IMU (Yaw do AHRS vs VRto3D): se girar invertido, trocar sinal em `pc-daemon/src/opentrack.rs`
  (`send_hmd`) e/ou calibrar offset na T-Pose.
- Eixos X/Z da visao: `world_to_openvr` em `vision-engine/pose_worker.py` (camera frontal, Z forçado `-abs(z)`).
- Botoes/analogicos: mapa em `pc-daemon/src/input.rs` (Index-compatible: Trigger 0=ZL/ZR, Grip=L/R, A/B, System, Thumb).
- Altura base do HMD (`SWVR_OPENTRACK_BASE_Y`) casa com `hmd_height` do VRto3D.
