# SwitchVR Camera — app Android nativo (H.264 hardware via TCP)

App Kotlin + Jetpack Compose (Material3, tema escuro) que pareia com o `phone-camera/server.py`
por QR Code (ou URL colada) e envia **vídeo H.264 codificado em hardware** (MediaCodec AVC, Surface
de entrada) pela câmera traseira via **TCP na porta 29770**, com fila **drop-oldest** (capacidade 2)
e reconexão automática.

- Pacote: `com.dudusync.swvrcamera`
- Nome: **SwitchVR Camera**
- Min SDK 26 / compile/target SDK 36
- Baseado no protocolo e no encoder/câmera de **vorlie/Android-Webcam-Bridge (MIT)** — crédito nas
  classes `AwbProtocol.kt`, `H264Encoder.kt`, `H264CameraController.kt` e `H264Streamer.kt`.

## Estrutura

- `MainActivity.kt` — UI Compose (pareamento QR/manual com CameraX+ZXing, tela principal com preview
  TextureView, status TCP/FPS/bitrate/frames/quedas, chips de FPS alvo 30/60/120).
- `PairUrl.kt` — parser da URL do QR (`https://ip:porta/cam?t=token` → host + token; aceita `ws(s)://`).
- `AwbProtocol.kt` — header de 18 bytes big-endian (`magic 0x4157`, versão 1, msg_type, flags,
  timestamp_us, payload_len) + payload; msg_type `0x02` AUTH, `0x06` VIDEO_CONFIG, `0x07` VIDEO_FRAME;
  flags `0x0001` keyframe e `0x0002` codec config.
- `H264Encoder.kt` — MediaCodec AVC hardware: Surface de entrada, Baseline (fallback config padrão),
  CBR, `KEY_I_FRAME_INTERVAL=1`, `KEY_LATENCY=1` e `KEY_LOW_LATENCY=1` (API>=30), sem B-frames.
  Cacheia SPS/PPS (BUFFER_FLAG_CODEC_CONFIG), envia packet próprio `0x0002` e **prefixa SPS/PPS em
  todo keyframe** (flags `0x0001|0x0002`). `requestSyncFrame()` via `PARAMETER_KEY_REQUEST_SYNC_FRAME`.
- `H264CameraController.kt` — Camera2 direto (traseira), sessão com Surface do encoder + Surface do
  preview (TextureView) na mesma sessão, `TEMPLATE_RECORD`, `CONTROL_AF_MODE_CONTINUOUS_VIDEO`,
  `CONTROL_AE_TARGET_FPS_RANGE` escolhido dos ranges suportados. Calcula `rotation` =
  `(SENSOR_ORIENTATION - rotação_da_tela + 360) % 360` (retrato: 90 → o PC gira 90° horário).
- `H264Streamer.kt` — TCP cliente `<host>:29770` (`tcpNoDelay`), handshake AUTH+VIDEO_CONFIG a cada
  conexão, thread escritor dedicado com fila capacidade 2 (descarta o mais antigo, nunca acumula),
  conecta/reconecta a cada 1,5s, espera keyframe após conectar e pede sync frame; estatísticas 1 Hz.
- `CameraUtil.kt` — só extração do Y plane para o leitor de QR Code (ZXing).
- `FrameSender.kt`/JPEG/MediaPipe on-device: removidos (o PC faz o MediaPipe).

## Protocolo (celular → PC, TCP 29770)

Handshake ao conectar:

1. `msg_type 0x02 AUTH`, payload JSON `{"t":"<token>"}`.
2. `msg_type 0x06 VIDEO_CONFIG`, payload JSON
   `{"codec":"h264","width":1280,"height":720,"fps":60,"capture_fps":60,"bitrate":6000000,"sensor_orientation":90,"rotation":90}`.
3. `msg_type 0x07 VIDEO_FRAME`, payload Annex-B do MediaCodec. No keyframe o payload leva
   SPS/PPS + IDR prefixados; também é enviado um packet só de codec config (`flags 0x0002`) quando
   o encoder o emite. `fps` reflete o FPS efetivo (pode ser menor que o alvo pedido na UI).

## FPS e bitrate

- Opções de FPS alvo na UI: **30, 60 e 120** (padrão 60).
- O app consulta `CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES` e escolhe o melhor range: prefere range
  fixo `(fps, fps)`, depois variável com `upper == fps`, depois range fixo acima, e por fim o maior
  range fixo suportado. Bitrate: 30fps→3 Mbps, 60fps→6 Mbps, 120fps→10 Mbps (CBR).
- No S25 (SM-S938B) 1280x720: ranges AE disponíveis `[15,15],[24,24],[15,30],[30,30],[15,60],[60,60]`
  → **60 fps estável** com range `[60,60]`, ~5.5–6 Mbps. **120 fps não é exposto** em sessão normal
  (exigiria constrained high-speed session); ao escolher 120 o app cai automaticamente para 60 fps e
  informa `fps: 60` no VIDEO_CONFIG e "aparelho limitou a 60" no status.

## Build

Requisitos: JDK 17+ (usado Java 21), Android SDK com `platforms/android-36` e `build-tools` 34+/36+.

```bash
cd phone-camera/android
ANDROID_HOME=/home/dudu/Android/Sdk ./gradlew assembleDebug --no-daemon
```

Saída: `app/build/outputs/apk/debug/app-debug.apk`.

Testes unitários do parser de URL:

```bash
ANDROID_HOME=/home/dudu/Android/Sdk ./gradlew testDebugUnitTest --no-daemon
```

Instalar no celular:

```bash
adb install -r app/build/outputs/apk/debug/app-debug.apk
# ou o APK copiado para dist/
adb install -r ../../../dist/SwitchVRCamera.apk
```

## Notas

- Dependências: Compose BOM 2024.10.01, activity-compose 1.9.3, material3, core-ktx,
  lifecycle-runtime-ktx, CameraX 1.4.0 (só para o scanner de QR), zxing core 3.5.3, coroutines.
  (OkHttp e MediaPipe Tasks não são mais usados.)
- `AndroidManifest.xml`: permissões `INTERNET`, `CAMERA`, `ACCESS_NETWORK_STATE`;
  `usesCleartextTraffic="true"`; atividade em retrato; tela ligada (`FLAG_KEEP_SCREEN_ON`).
- Preview: `TextureView` com matriz de rotação/escala (center-crop) aplicada conforme
  `rotation`/sensor; o preview fica preto/último frame enquanto o streaming estiver parado.
- Ao tocar em **Parar**, o TCP é fechado, o encoder/câmera são liberados e o preview para.
- Sem ícone adaptativo: usa um vector simples `res/drawable/ic_launcher.xml`.
