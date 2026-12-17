# phone-camera — câmera do celular com pareamento por QR Code

Servidor local no PC (aiohttp + HTTPS self-signed) que mostra um QR Code de pareamento,
serve um app de câmera para o navegador do celular e recebe frames JPEG via WebSocket,
publicando o frame mais recente na SharedMemory do `vision-engine` (`SharedFrame`).

## Dependências

Usa o venv do `vision-engine` (já tem `cv2` e `numpy`):

```bash
cd /home/dudu/Projetos/SwitchVR-Horizon
uv pip install --python vision-engine/.venv/bin/python aiohttp qrcode pillow websockets
```

(`pillow` é usado pelo `qrcode` para gerar o PNG; `websockets` é só para o teste.)

## Rodar o servidor

```bash
vision-engine/.venv/bin/python phone-camera/server.py
```

Opções:

| Flag | Default | Descrição |
|------|---------|-----------|
| `--host` | `0.0.0.0` | interface de escuta |
| `--port` | `8443` | porta HTTPS |
| `--frame-shm` | `swvr_frame_phone` | nome da SharedMemory criada |
| `--width` / `--height` | `1920` / `1080` | resolução máxima do frame publicado (redimensiona se exceder) |
| `--token` | aleatório por sessão | token do pareamento (fixo se informado) |
| `--no-qr-terminal` | desligado | não desenha o QR em ASCII no terminal |

Ao iniciar, o servidor:

- detecta o IP da LAN (rota default) e imprime;
- gera certificado self-signed em `~/.local/share/swvr/tls/` (`cert.pem`/`key.pem`) com SAN `IP:<lan>,DNS:localhost` se não existir (ou se o IP da LAN mudou);
- imprime a URL de pareamento `https://<ip>:8443/cam?t=<token>` e o QR Code no terminal;
- salva o QR em `phone-camera/pair.png` e serve em `GET /qr.png`;
- abre o dashboard em `https://<ip>:8443/` (QR, URL, status: conectado, frames, FPS, resolução, idade do último frame — atualiza a cada 1s via `/api/status`);
- cria a SharedMemory `swvr_frame_phone` e a remove no shutdown (Ctrl+C).

Endpoints: `GET /` (dashboard), `GET /qr.png`, `GET /cam?t=<token>` (app de câmera), `GET /api/status` (JSON), `WS /ws?t=<token>` (binário JPEG). Token inválido retorna HTTP 403.

## Parear o celular

1. Rode o servidor no PC (celular e PC na mesma rede Wi-Fi).
2. Abra `https://<ip>:8443/` no PC (o navegador vai avisar do certificado — é local/self-signed) ou leia o QR no terminal / `pair.png`.
3. Escaneie o QR com a câmera do celular e abra o link.
4. O navegador avisa que o certificado não é confiável: toque em **Avançado → Continuar** (é o certificado local do PC).
5. Toque em **Ligar envio** e permita o acesso à câmera. O app abre a câmera traseira (ideal 1920x1080), mostra o preview, envia JPEGs a ~18 fps (qualidade 0.75, canvas 1920x1080) e reconecta sozinho se a conexão cair. Se o buffer do WebSocket passar de 1 MB, o frame é pulado para não acumular latência.

## App Android nativo (APK) — H.264 por TCP 29770

APK pronto (debug): `dist/SwitchVRCamera.apk` (gerado a partir de `phone-camera/android/`).
O app nativo não envia mais JPEG/WebSocket: ele captura pela câmera traseira (Camera2), codifica em
**H.264 por hardware** (MediaCodec AVC, Baseline, CBR, 1280x720@60 fps ~6 Mbps no S25) e envia
pacotes AWB-like por **TCP em `<ip>:29770`** (handshake `AUTH` com `{"t":"<token>"}`, `VIDEO_CONFIG`
com `codec/width/height/fps/bitrate/rotation/sensor_orientation`, e `VIDEO_FRAME` em Annex-B com
SPS/PPS prefixado nos keyframes). Fila de envio capacidade 2 **drop-oldest**, reconexão automática
e `tcpNoDelay`. Baseado no projeto MIT vorlie/Android-Webcam-Bridge; código e detalhes em
`phone-camera/android/README.md`. O **PWA no navegador** (`cam.html`) continua no modo antigo
JPEG/WebSocket (fallback).

Instalar no celular (depuração USB ativa):

```bash
adb install -r dist/SwitchVRCamera.apk
```

Fluxo de pareamento (mesma URL do QR, `https://ip:porta/cam?t=token`):

1. Rode `server.py` no PC (que também abre o receiver H.264 TCP na porta 29770) e deixe celular e PC na mesma rede Wi-Fi.
2. Abra o app **SwitchVR Camera**, toque em **Escanear QR do PC** e aponte para o QR exibido no terminal, no dashboard ou em `pair.png`. (Alternativa: **Colar URL manualmente**.)
3. Conceda a permissão de câmera. A tela principal mostra o preview da câmera traseira, o host pareado (SharedPreferences), o cartão de status (TCP conectado, FPS, bitrate, frames, quedas) e chips de FPS alvo **30/60/120** (padrão 60; 120 cai para 60 se o aparelho não suportar).
4. Toque em **Iniciar streaming H264**. O app conecta TCP em `<ip>:29770`, envia AUTH+VIDEO_CONFIG e os frames H.264; **Parar** encerra socket/câmera/encoder.

Notas e limitações:

- O app é local na LAN (`usesCleartextTraffic`); a URL do QR só fornece host e token (a porta da URL não é usada no stream H.264, que é sempre 29770).
- A câmera traseira opera em paisagem (1280x720) e o app envia `rotation: 90` (retrato) para o PC girar a imagem; em paisagem `rotation: 0`.
- Mantém a tela ligada (`FLAG_KEEP_SCREEN_ON`); para transmitir o app precisa ficar em primeiro plano.
- No S25, 1280x720@60 fps estável (~5.5-6 Mbps); 120 fps não é exposto pelos ranges AE da sessão normal (exigiria constrained high-speed session).

## Consumir no tracker_pipeline

O servidor escreve no mesmo formato do `camera_ingest.py`:

- SharedMemory: `swvr_frame_phone` (configurável com `--frame-shm`);
- header `"<IIQQ"` (width, height, frame_id, ts_us) em 64 bytes + pixels BGR crus (`height*width*3` bytes).

Leitura direta:

```python
from camera_ingest import SharedFrame
shm = SharedFrame(name="swvr_frame_phone", create=False)
got = shm.read()          # -> (frame_bgr HxWx3, frame_id, ts_us) ou None
```

O `tracker_pipeline` já consome essa SharedMemory com a flag `--frame-shm`:

```bash
cd vision-engine
.venv/bin/python tracker_pipeline.py --frame-shm swvr_frame_phone
```

(ou use a leitura direta acima em um script próprio).

## Teste

```bash
vision-engine/.venv/bin/python phone-camera/test_server.py
```

Sobe o servidor na porta 8444, envia 10 JPEGs sintéticos via WS, confere `/api/status`, lê a SharedMemory via `SharedFrame.read()` (shape e pixels) e valida rejeição de token errado e cleanup.

## Limitações

- O navegador só libera `getUserMedia` em contexto seguro (HTTPS) — use sempre o link `https://...` do QR e aceite o aviso do certificado self-signed.
- O certificado é local: trocar de PC/rede gera aviso novamente (o servidor recria o cert se o IP da LAN mudar).
- A câmera só funciona com a tela do celular ligada e o navegador em primeiro plano.
- Latência e taxa dependem do Wi-Fi (encode JPEG no celular + decode no PC); ~15-20 fps é o alvo prático.
- Um único frame mais recente é publicado (sem fila); frames antigos são descartados.
