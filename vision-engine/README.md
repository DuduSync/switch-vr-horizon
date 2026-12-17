# vision-engine (Python + MediaPipe)

Pipeline de visão do SwitchVR-Horizon: captura o frame mais recente de uma
câmera/RTSP/vídeo em `SharedMemory`, roda Pose (33 landmarks) e duas mãos
(Smart Crop ROI 256x256), aplica One Euro Filter e envia JSON por UDP para o
`pc-daemon` (default `127.0.0.1:29740`).

## Instalação

```bash
cd vision-engine
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/get_models.py   # baixa models/*.task (~17 MB)
```

Requer Python 3.10+ (testado com `mediapipe 1.4.0`, `opencv-python 5.1.0`,
`numpy 2.5.5`).

## Uso

Pipeline completo (câmera `0`, RTSP/MJPEG ou arquivo de vídeo):

```bash
.venv/bin/python tracker_pipeline.py --source 0 --width 1920 --height 1080
.venv/bin/python tracker_pipeline.py --source "http://192.168.1.10:8080/video" --no-hands
.venv/bin/python tracker_pipeline.py --source /tmp/teste.mp4 --seconds 5
```

Calibração (altura do usuário -> medidas em metros):

```bash
.venv/bin/python calibration.py --body-height 1.75 --out calibration.json
```

Testes unitários (sem câmera/modelo):

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Módulos:

- `camera_ingest.py` — captura latest-frame -> `SharedFrame` (`--name`).
- `pose_worker.py` — PoseLandmarker (VIDEO, 1 pessoa) -> fila/JSON; `world_to_openvr`, `make_body`.
- `hand_roi_worker.py` — ROI a partir do punho+indicador do Pose -> HandLandmarker (IMAGE) -> `finger_curls`.
- `filters.py` — One Euro Filter (`OneEuroFilter`, `OneEuroVec3`).
- `tracker_pipeline.py` — orquestra multiprocessing (spawn), suaviza e envia UDP.
- `calibration.py` — proporções corporais e persistência JSON.

Protocolo UDP: `pose_world` é `[[x, y, z, visibility] × 33]` em metros; `body`,
`head_pos` e `wrist` em coordenadas OpenVR (Y cima, -Z frente, X direita do
usuário). A conversão assume câmera frontal não espelhada e dobra Z para
`-abs(z)`; será refinada na calibração T-Pose.

Workers standalone (debug, leem SHM/slot de um `camera_ingest.py` em execução):

```bash
.venv/bin/python pose_worker.py --shm-name <nome> --model models/pose_landmarker_full.task
.venv/bin/python hand_roi_worker.py --shm-name <nome> --pose-slot <slot> --side right --model models/hand_landmarker.task
```
