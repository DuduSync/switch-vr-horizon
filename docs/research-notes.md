# Pesquisa consolidada — links e notas

Data: 16/12/2026. Relatórios completos das pesquisas em `/tmp/opencode/research_*.md` (temporários).

## Referências diretas

- **F8LEFT/JoyConVr** — https://github.com/F8LEFT/JoyConVr — Joy-Con → VMT (Index-compat + Skeletal Input), app Android MediaPipe Pose (ombro/cotovelo/punho, 20 FPS), PhoneVR/ALVR, fallback 300 ms. Referência #1 do lado PC.
- **NewYorkImperialist/myphonevision** — https://github.com/NewYorkImperialist/myphonevision — headset de iPhone com ALVR Linux + VMT compilado como driver Linux (`tools/linux/vmt.sh`), bridge OSC. Prova o VMT no Linux.
- **oneup03/VRto3D** — https://github.com/oneup03/VRto3D — driver OpenVR/OpenXR HMD virtual no Linux/Windows com saída estéreo (`SbS`, `TaB`, frame-packed). Caminho candidato pro HMD=tablet do Switch via Sunshine+Artemis-Switch.
- **antoinebou12/Artemis-Switch** — https://github.com/antoinebou12/Artemis-Switch — fork Moonlight-Switch (NVDEC + deko3d, perfis 30-120 fps, 720p@60). Cliente final de vídeo no Switch.
- **XITRIX/Moonlight-Switch** — https://github.com/XITRIX/Moonlight-Switch — upstream (DS4 nativo só manda SixAxis no Player 1; não resolve nossos sensores).
- **Cameudis/SWOTS** — https://github.com/Cameudis/SWOTS — sysmodule Atmosphère + Tesla que lê SevenSixAxis/Handheld com detecção de placeholder `(0,0,-1)`, replay por `sampling_number`; só handheld/console, ignora Joy-Cons destacados. Melhor referência de sysmodule C.
- **Vins98/NXInput** — https://github.com/Vins98/NXInput — `.nro` libnx que manda input por UDP pro PC (cliente/servidor).
- **gpsnmeajp/VirtualMotionTracker** — https://github.com/gpsnmeajp/VirtualMotionTracker — driver OpenVR de trackers/controllers via OSC (39570). Docs: https://gpsnmeajp.github.io/VirtualMotionTrackerDocument/api/
- **gpsnmeajp/VirtualMotionTrackerDocument** — `docs/api.md` com API (Room/Driver, Skeleton Scalar/Apply, Input Button/Trigger/Joystick).
- **leeshble/WebCam-FullTracking** — https://github.com/leeshble/WebCam-FullTracking — MediaPipe Pose → OSC VMT (mapa de índices por landmark).
- **SlimeVR/SlimeVR-Server** — https://github.com/SlimeVR/SlimeVR-Server — FBT via OSC/VMC (alternativa ao VMT para corpo; Linux OK).
- **yoyobuae/joyconvr** — https://github.com/yoyobuae/joyconvr — driver OpenVR Linux 3DoF antigo; alerta do cabo flex do botão SYNC do Joy-Con.
- **PhoneVR / ALVR** — PhoneVR app Android roda com ALVR v20.8.0 (servidor Linux parcial) ou PVRServer legado (Windows-only, 1500 ms); latência ~150 ms via ALVR.

## Fase 4 — HMD tablet Switch (pesquisa 16/12/2026, ver `/tmp/opencode/research_hmd_phase4.md`)

- `VRto3D` V5.1.0: binário `vrto3d-linux64.tar.gz`; `./install.sh` registra driver e seta `forcedDriver: "vrto3d"`, `requireHmd: true`, `activateMultipleDrivers: true` em `~/.local/share/Steam/config/steamvr.vrsettings`; config em `~/.local/share/Steam/config/vrto3d/default_config.json`; `output_mode: "SbS"`; `render_width/height` por olho (640×720 p/ stream 1280×720 ou 960×1080 p/ 1080p); OSD Ctrl+Home; screenshot Ctrl+F12.
- **Limitação**: VRto3D faz HMD virtual FIXO (sem lighthouse); aceita OpenTrack UDP 4242 (`use_open_track`) ou right-stick XInput; para nosso head tracking precisaremos alimentar OpenTrack (converter IMU do Switch → pacote OpenTrack UDP) OU custom driver.
- GNOME Wayland: presenter cai para `xdg_toplevel` fullscreen (sem always-on-top garantido); `VRTO3D_PRESENTER=x11` força X11/XWayland se der problema; `gamescope` disponível para display 720p nested.
- SteamVR: instalar com `steam steam://install/250820` (app gratuito, cliente Linux oficial; precisa Steam logado). Ainda não instalado.
- Sunshine flatpak captura monitor via xdg-desktop-portal/PipeWire (token em `portal_token`), DP-1 1920×1080; VRto3D fullscreen cobre o monitor = stream SBS. Adicionar app no `apps.json` ou usar Desktop.
- Artemis-Switch v1.5.5: NRO em `sdmc:/switch/Artemis-Switch/Artemis-Switch.nro` (title redirection/full RAM); perfis 720p60/1080p60, H.264/HEVC, Video scale Fit 16:9 sem letterbox; overlay Performance/Benchmark mede latência. Latência total esperada ~30–70 ms (medir).

## Modelos MediaPipe (Tasks API 1.4.0)

- Pose full: https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task
- Hand: https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task
- Imports: `mediapipe.tasks.python.vision.PoseLandmarker` / `HandLandmarker`; `RunningMode.VIDEO`/`IMAGE`.
- World landmarks: metros, origem no quadril (pose) / centro da mão (hand); eixos x direita da imagem, y para baixo, z longe da câmera.
- Conversão OpenVR adotada: `[-x, hip_height - y, -abs(z)]` (câmera frontal ao usuário; forçar Z pro frente para evitar inversão monocular).
