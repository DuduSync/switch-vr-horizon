# SwitchVR Camera — app Android nativo

App Kotlin + Jetpack Compose (Material3, tema escuro) que pareia com o `phone-camera/server.py`
por QR Code (ou URL colada) e envia frames JPEG da câmera traseira via WebSocket.

- Pacote: `com.dudusync.swvrcamera`
- Nome: **SwitchVR Camera**
- Min SDK 26 / compile/target SDK 36

## Estrutura

- `app/src/main/java/com/dudusync/swvrcamera/MainActivity.kt` — UI Compose (tela principal, status, pareamento manual, preview + scanner QR).
- `PairUrl.kt` — parser da URL do QR (`https://ip:porta/cam?t=token` → `wss://ip:porta/ws?t=token`; aceita `ws(s)://.../ws?t=` direto).
- `FrameSender.kt` — cliente WebSocket OkHttp com reconexão automática e TLS permissivo (certificado self-signed do servidor local).
- `CameraUtil.kt` — YUV_420_888 → NV21 → JPEG (YuvImage, qualidade 75) e extração do Y plane para o ZXing decodificar o QR Code.

Fluxo: escanear QR (CameraX + zxing core, sem MLKit) → salva URL em SharedPreferences → preview da câmera traseira
(ImageAnalysis `KEEP_ONLY_LATEST`, alvo 1920x1080, rotação de saída ligada) → **Ligar envio** converte para JPEG no
executor de fundo e envia pelo WebSocket; frames são pulados se o envio anterior não terminou ou se `ws.queueSize() >= 1 MB`.

## Build

Requisitos: JDK 17+ (usado Java 21), Android SDK com `platforms/android-36` e `build-tools` 34+/36+.

```bash
cd phone-camera/android
ANDROID_HOME=/home/dudu/Android/Sdk ./gradlew assembleDebug --no-daemon
```

(O `local.properties` com `sdk.dir=/home/dudu/Android/Sdk` também é aceito; ele é ignorado no git.)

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

- Dependências: Compose BOM 2024.10.01, activity-compose 1.9.3, material3, core-ktx, lifecycle-runtime-ktx, OkHttp 4.12.0, CameraX 1.4.0, zxing core 3.5.3, coroutines.
- `AndroidManifest.xml`: permissões `INTERNET`, `CAMERA`, `ACCESS_NETWORK_STATE`; `usesCleartextTraffic="true"`; atividade em retrato.
- Sem ícone adaptativo: usa um vector simples `res/drawable/ic_launcher.xml`.
- TLS: `TrustManager` que aceita qualquer certificado + `hostnameVerifier` true — aceitável apenas por ser servidor local na LAN.
