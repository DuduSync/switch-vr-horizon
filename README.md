# SwitchVR-Horizon

PCVR de baixo custo no Linux: **Nintendo Switch (Atmosphère/Horizon OS)** como HMD + ponte dos Joy-Cons, **um celular** como câmera (MediaPipe Pose + Hands), daemon em **Rust** e bridge **OSC/VMT** para o SteamVR.

> Autor: Eduardo Felix ([DuduSync](https://github.com/DuduSync)). Se usar ou se inspirar no projeto, dê o crédito (veja [LICENSE](LICENSE)).

## Ideia

- **HMD:** tablet do Switch preso em um óculos VR passivo (Cardboard), recebendo vídeo estéreo SBS.
- **Mãos:** Joy-Cons destacados lidos pelo próprio Switch (IMU + botões + analógicos) e enviados por UDP (200 Hz) ao PC — sem parear Joy-Con no Bluetooth do PC.
- **Corpo/dedos:** 1 câmera de celular na rede local (RTSP/MJPEG/USB) processada no PC com MediaPipe (Pose 33 pontos + Hand Landmarker em ROI por mão).
- **PC (Linux):** daemon Rust faz fusão IMU + visão, One Euro Filter, AHRS, fallback de oclusão e envia OSC para o VirtualMotionTracker (VMT) / SteamVR.
- **Switch:** continua no Horizon OS/Atmosphère — nunca L4T/Android.

Foco inicial: jogos **parados/sentados** (VRChat, Job Simulator) com locomoção pelo analógico do Joy-Con.

## Status

- **Fase 0** (estrutura/docs) e **Fase 1** (daemon Rust, vision-engine Python, sensor-daemon Switch NRO + sysmodule Atmosphère) implementadas e testadas onde possível.
- **Fases 2–4**: bridge OpenTrack UDP 4242 para o VRto3D, script do VMT Linux (`tools/linux/build_vmt_linux.sh`), sysmodule para rodar junto do Artemis-Switch, pesquisa e configs do caminho SteamVR+VRto3D+Sunshine+Artemis em [`docs/`](docs/).
- **Fase 5 (v1)**: `phone-camera/` — app de câmera no navegador do celular com **pareamento por QR Code**, HTTPS self-signed e envio JPEG via WebSocket direto para a SharedMemory do vision-engine.

Especificação completa em [`docs/SWITCH_VR_FULLBODY_MASTER_SPEC.md`](docs/SWITCH_VR_FULLBODY_MASTER_SPEC.md), decisões/arquitetura em [`docs/architecture.md`](docs/architecture.md) e pesquisa em [`docs/research-notes.md`](docs/research-notes.md).

## Estrutura

```text
switch-vr-horizon/
├── docs/                       # arquitetura, spec mestre, pesquisa
├── switch-app/
│   ├── sensor-daemon/          # .nro libnx (hbmenu) — IMUs + UDP 200Hz
│   └── sensor-daemon-sysmodule/# sysmodule Atmosphère (roda junto com Artemis)
├── pc-daemon/                  # Rust: protocolo, filtros, fusão, OSC VMT, OpenTrack
├── vision-engine/              # Python: captura + MediaPipe Pose/Hands + UDP JSON
├── phone-camera/               # câmera do celular via navegador + QR Code (HTTPS/WSS)
└── tools/                      # simulador Switch, inspetor UDP, debug 3D, VMT Linux
```

## Requisitos (Linux)

- Rust (`cargo`/`rustc`)
- Python 3.11+ com `mediapipe`, `opencv-python`, `numpy` (veja `vision-engine/requirements.txt`)
- devkitPro (`DEVKITPRO`) com `switch-dev` para compilar o homebrew do Switch
- SteamVR + VirtualMotionTracker (VMT) para o teste final

## Início rápido (Fase 1)

```bash
# 1. daemon Rust (escuta Switch UDP 29750 e visão UDP 29740; envia OSC VMT 39570)
cd pc-daemon && cargo run --release

# 2. simulador de Switch (sem console)
python3 tools/fake_switch_sender.py --ip 127.0.0.1 --port 29750

# 3. inspecionar pacotes
python3 tools/udp_packet_inspector.py

# 4. vision engine (com câmera/webcam/RTSP)
cd vision-engine
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 scripts/get_models.py
python3 tracker_pipeline.py --source 0
```

## Kit para o SD do Switch

```bash
scripts/prepare_sd_kit.sh   # gera dist/switch/ (ignorado pelo git) com Artemis-Switch, sensor-daemon(.nro/sysmodule) e swvr.conf
```

Ver `docs/architecture.md` e `docs/research-notes.md` para o passo-a-passo de SteamVR + VRto3D + Sunshine + Artemis-Switch.

## Licença

MIT — uso livre com **crédito obrigatório ao autor** Eduardo Felix (DuduSync). Veja [`LICENSE`](LICENSE).
