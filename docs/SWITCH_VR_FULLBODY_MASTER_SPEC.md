# PROJETO: SwitchVR-Horizon (PCVR Full-Body 6DoF + Finger Tracking via Nintendo Switch & MediaPipe)

> **INSTRUÇÃO CRÍTICA PARA O AGENTE (OPEN INTERPRETER):**
> Leia este documento integralmente antes de executar qualquer ação ou escrever código.
>
> 1. **Consulte suas memórias locais primeiro:** verifique as credenciais/configurações do GitHub do usuário, estrutura de pastas de projetos, versão da distro Linux e ambiente de build (`rustc`/`cargo`, `python3`, `devkitPro`) já existentes na máquina.
> 2. **Objetivo imediato:** alinhar a arquitetura, criar o repositório no GitHub (conforme padrão das suas memórias) e estruturar o projeto modular descrito abaixo.
> 3. **Regras inegociáveis do projeto** estão listadas na Seção 2 — **nunca** sugira Android/Linux no Switch ou parear Joy-Cons diretamente no Bluetooth do PC como arquitetura principal.
> 4. **Idioma de código/commits:** inglês ou português (conforme padrão das memórias do usuário). **Comunicação e docs:** português do Brasil, direto ao ponto.

---

## 1. Visão Geral e Contexto do Projeto

O objetivo é construir um sistema completo de **Realidade Virtual para PC (PCVR / SteamVR)** de baixo custo, reaproveitando hardware existente:

- **Headset (HMD):** O próprio tablet do **Nintendo Switch** encaixado em um óculos VR passivo (estilo Google Cardboard / VR Box para celular).
- **Controles de Mão:** Os dois **Joy-Cons destacados** (Esquerdo = mão esquerda, Direito = mão direita), fornecendo botões, analógicos, gatilhos e IMU 3DoF.
- **Rastreamento Posicional 6DoF, Corpo Inteiro (Full-Body) e Dedos:** **Uma única câmera de celular** posicionada à frente, mirando o corpo inteiro do usuário, enviando o stream de vídeo pela rede local (ou USB) para o PC.
- **Processamento Pesado:** **Host Linux com processador Intel Xeon de 32 threads**, responsável por rodar o jogo PCVR (SteamVR/OpenVR), o pipeline de Visão Computacional (MediaPipe Pose + Hands com paralelismo dedicado), a fusão de sensores e o encoding de vídeo estéreo.
- **Jogos-alvo:** *Boneworks*, *Job Simulator*, *VRChat*, *Roblox VR* (foco em jogos que podem ser jogados parado/em pé no lugar, com alta fidelidade de mãos, dedos, agachamento e corpo).

---

## 2. Regras Arquiteturais Inegociáveis (Hard Constraints)

1. **Nintendo Switch roda EXCLUSIVAMENTE no Horizon OS (CFW Atmosphère):**
   - **Proibido:** L4T Ubuntu, Android/LineageOS ou qualquer troca de sistema operacional no console.
   - Tudo no Switch deve ser homebrew nativo (`.nro` compilado com `libnx`/devkitPro e/ou sysmodule leve em C/C++).

2. **Switch como Ponte Central (Bidirecional):**
   - O PC **NÃO** deve exigir pareamento Bluetooth dos Joy-Cons.
   - Os Joy-Cons permanecem conectados ao Switch. O Switch lê:
     - O sensor IMU interno do tablet (`SevenSixAxisSensor` — STMicroelectronics LSM6DS3).
     - Os botões, analógicos e IMU do Joy-Con Esquerdo.
     - Os botões, analógicos e IMU do Joy-Con Direito.
   - O Switch empacota esses 3 fluxos de dados e envia via **UDP** na rede local para o daemon no PC ($120\text{ Hz} - 250\text{ Hz}$).
   - O PC envia o vídeo estéreo (**SBS - Side-by-Side**) em **$1280 \times 720$ @ $60\text{ FPS}$** ($640 \times 720$ por olho) para o Switch via **Wi-Fi 5 GHz local**, onde o Switch decodifica por **hardware (`FFmpeg/NVDEC` + `deko3d`)** com latência mínima.

3. **Host de Desenvolvimento e Execução: Linux.**
   - Toda a stack do PC (daemon de rede/fusão, pipeline de visão computacional, ponte SteamVR) deve ser nativa para **Linux**.

4. **Câmera Única (Single-Camera Monocular Full-Body):**
   - O rastreamento corporal (cabeça/tronco/agachamento, ombros, cotovelos, punhos, quadris, joelhos, tornozelos) e de mãos/dedos individuais deve ser feito usando **apenas 1 celular** mirando o usuário.

5. **Performance First:**
   - O daemon de ingestão UDP, fusão de sensores e bridge OSC/SteamVR deve ser escrito preferencialmente em **Rust** (baixa latência, zero GC pauses, ótimo paralelismo).
   - O módulo de visão computacional (MediaPipe) pode rodar em Python (`mediapipe` + `opencv` + `multiprocessing` + `SharedMemory`) na Fase 1 para velocidade de iteração, com porta aberta para migração futura para C++ (`MediaPipe C++ API` / `ONNX Runtime`).

---

## 3. Fluxo de Dados Completo (End-to-End Pipeline)

```text
[ Celular (1 Câmera) ] ──(RTSP / WebRTC / MJPEG ou USB adb reverse)──┐
                                                                      ▼
[ Nintendo Switch (Horizon OS) ]                          [ PC Host Linux (Xeon 32t) ]
 ├─ Tablet IMU (SevenSixAxisSensor) ──┐                   ├─ 1. Decoder de Vídeo do Celular
 ├─ Joy-Con L (IMU + Botões + Stick) ─┼─(UDP 200Hz)──────>├─ 2. Worker Pool MediaPipe (4-8 threads)
 └─ Joy-Con R (IMU + Botões + Stick) ─┘                   │     ├─ Proc A: Pose Landmarker (33 pts 3D)
                                                          │     ├─ Proc B: Hand Landmarker L (Smart Crop ROI)
                                                          │     └─ Proc C: Hand Landmarker R (Smart Crop ROI)
                                                          ├─ 3. Daemon em Rust (Sensor Fusion Engine)
                                                          │     ├─ One Euro Filter (anti-jitter)
                                                          │     ├─ Madgwick/Mahony AHRS (orientação IMU)
                                                          │     ├─ Fusão IMU 200Hz + Pose/Hands 30-60Hz
                                                          │     ├─ IK / Fallback quando ocluído (>300ms)
                                                          │     └─ Emulação de Dedos (curl/splay)
                                                          ├─ 4. Ponte OpenVR / SteamVR
                                                          │     ├─ OSC -> VirtualMotionTracker (VMT)
                                                          │     └─ OSC -> SlimeVR Server (Full-Body VRChat)
                                                          ▼
                                                    [ SteamVR / Jogo PCVR ]
                                                          │ (SBS 1280x720 @ 60fps via NVENC/VAAPI)
                                                          ▼
[ Nintendo Switch (Horizon OS) ] <──(Sunshine/Apollo)── [ Encoder ]
 └─ Artemis-Switch / Moonlight-Switch (NVDEC + deko3d)
```

---

## 4. Repositórios de Referência (Pesquisa Prévia Consolidada)

O agente deve estudar/clonar seletivamente ou consultar o código destes repositórios como base técnica:

### 4.1. Lado do PC — Visão Computacional + Joy-Cons + SteamVR

| Repositório | Link | Papel no Projeto / O que aproveitar |
| :--- | :--- | :--- |
| **`F8LEFT/JoyConVr`** | `https://github.com/F8LEFT/JoyConVr` | **Referência #1.** Converte Joy-Cons em controles Valve Index no SteamVR via **OSC -> VMT**. Já usa MediaPipe Pose Lite enviando ombro/cotovelo/punho via UDP (porta `29740`). **Copiar:** fallback suave após $>300\text{ ms}$ sem detecção e matemática de orientação da palma. |
| **`yoyobuae/joyconvr`** | `https://github.com/yoyobuae/joyconvr` | Driver OpenVR minimalista nativo para **Linux** (C++). Ótima referência de fusão IMU + rastreamento óptico (AprilTag) e integração SteamVR no Linux. |
| **`gpsnmeajp/VirtualMotionTracker`** | `https://github.com/gpsnmeajp/VirtualMotionTracker` | Driver pronto para SteamVR que aceita posição, rotação, botões e eixos via protocolo **OSC** (UDP). Permite desenvolver todo o cérebro em **Rust/Python** sem escrever C++ OpenVR na Fase 1. |
| **`SlimeVR/SlimeVR-Server`** | `https://github.com/SlimeVR/SlimeVR-Server` | Referência para trackers de corpo inteiro (Full-Body Tracking no VRChat via OSC/VMT). |
| **`LogicCuteGuy/JoyconInputOpenVR`** | `https://github.com/LogicCuteGuy/JoyconInputOpenVR` | Mapeamento de botões/analógicos do Joy-Con emulando Valve Index e calibração de deadzone/drift. |

### 4.2. Lado do Switch (Horizon OS) — Vídeo e Sensores

| Repositório | Link | Papel no Projeto / O que aproveitar |
| :--- | :--- | :--- |
| **`antoinebou12/Artemis-Switch`** | `https://github.com/antoinebou12/Artemis-Switch` | Fork moderno do `Moonlight-Switch` com **hardware decode `FFmpeg/NVDEC` + `deko3d`**, perfis 30/40/60/90/120 FPS, FSR/RCAS e stats de latência. Não reinventar streaming de vídeo. |
| **`XITRIX/Moonlight-Switch`** | `https://github.com/XITRIX/Moonlight-Switch` | Base upstream. **Pegadinha:** o protocolo DS4 nativo do Moonlight só envia SixAxis pro Player 1 — por isso criaremos o nosso canal UDP paralelo. |
| **`Cameudis/SWOTS`** | `https://github.com/Cameudis/SWOTS` | Overlay Tesla/Atmosphère que lê diretamente o **`SevenSixAxisSensor`** interno do tablet (LSM6DS3) com quaternion fundido. **Pegadinha crítica:** evita o bug do placeholder `(0, 0, -1)` no modo Handheld sem jogo rodando. |
| **`Moehammered/switch-remote-play`** | `https://github.com/Moehammered/switch-remote-play` | Código curto e didático em `libnx`/SDL2 com leitura de gyro e múltiplos controles. |
| **`luizpestana/raylib-nx`** | `https://github.com/luizpestana/raylib-nx` | Exemplo de distorção de lente estéreo (*barrel distortion*) compilando em `libnx`, caso queira corrigir distorção direto no Switch. |

### 4.3. Streaming VR no PC

- **`alvr-org/ALVR`** (`https://github.com/alvr-org/ALVR`) & **`PhoneVR-Developers/PhoneVR`**: referência de encoding VR e integração com SteamVR no Linux.

---

## 5. Especificação de Protocolos & Estruturas de Dados

### 5.1. Pacote Binário UDP: Switch $\rightarrow$ PC (`SwitchVrPacket`)

- **Porta padrão:** `UDP 29750` (configurável via `.toml`/env).
- **Frequência alvo:** $200\text{ Hz}$ ($\Delta t = 5\text{ ms}$).
- **Tamanho:** $\approx 168\text{ bytes}$ por pacote ($\approx 33.6\text{ KB/s}$ — desprezível para Wi-Fi 5 GHz).

#### Definição em C (`switch-app/sensor-daemon`, `libnx`)

```c
#pragma pack(push, 1)
typedef struct {
    float acc[3];       // Acelerômetro (G)
    float gyro[3];      // Giroscópio (rad/s)
    float quat[4];      // Quaternion (w, x, y, z) - se disponível pela libnx
} ImuData;              // 40 bytes

typedef struct {
    uint32_t magic;         // 0x53575652 ("SWVR")
    uint32_t seq;           // Contador incremental para detectar perda/ordem
    uint64_t timestamp_us;  // armGetSystemTick() -> microssegundos
    ImuData  hmd;           // SevenSixAxisSensor (Tablet LSM6DS3)
    ImuData  left_imu;      // Joy-Con L (HidNpadIdType_No1)
    ImuData  right_imu;     // Joy-Con R (HidNpadIdType_No2)
    uint64_t left_buttons;  // Bitmask padGetButtons()
    uint64_t right_buttons; // Bitmask padGetButtons()
    int32_t  left_stick[2]; // X, Y (-32768 a 32767)
    int32_t  right_stick[2];// X, Y (-32768 a 32767)
} SwitchVrPacket;           // 168 bytes
#pragma pack(pop)
```

#### Definição Equivalente em Rust (`pc-daemon/src/protocol.rs`)

```rust
#[repr(C, packed)]
#[derive(Copy, Clone, Debug)]
pub struct ImuData {
    pub acc: [f32; 3],
    pub gyro: [f32; 3],
    pub quat: [f32; 4],
}

#[repr(C, packed)]
#[derive(Copy, Clone, Debug)]
pub struct SwitchVrPacket {
    pub magic: u32,
    pub seq: u32,
    pub timestamp_us: u64,
    pub hmd: ImuData,
    pub left_imu: ImuData,
    pub right_imu: ImuData,
    pub left_buttons: u64,
    pub right_buttons: u64,
    pub left_stick: [i32; 2],
    pub right_stick: [i32; 2],
}
```

> **Referência de inicialização `libnx`:**
> Para o tablet (`SevenSixAxisSensor`), consultar `Cameudis/SWOTS`:
> 1. `hidInitializeSevenSixAxisSensor()`
> 2. `hidStartSevenSixAxisSensor()`
> 3. `hidGetSevenSixAxisSensorStates(&state, 1)`
>
> Para os Joy-Cons destacados (`HidNpadIdType_No1` e `HidNpadIdType_No2`):
> 1. `hidGetSixAxisSensorHandles(&handle, 1, id, HidNpadStyleTag_NpadJoyLeft/Right)`
> 2. `hidStartSixAxisSensor(handle)`
> 3. `hidGetSixAxisSensorStates(handle, &state, 1)`

### 5.2. Pacote UDP: Vision Engine (Python) $\rightarrow$ PC Daemon (Rust)

- **Porta padrão:** `UDP 127.0.0.1:29740` (compatível conceitualmente com o `F8LEFT/JoyConVr`).
- **Formato:** `JSON` na Fase 1 (fácil de debugar) ou `MessagePack`/`bincode` na Fase 2.
- **Payload mínimo:**

```json
{
  "ts_us": 1734399123456789,
  "frame_id": 4201,
  "pose_world": [
    [0.0, 0.0, 0.0, 0.99]
  ],
  "left_hand": {
    "detected": true,
    "confidence": 0.94,
    "wrist": [0.22, 0.15, -0.35],
    "curl": [0.1, 0.2, 0.85, 0.9, 0.9]
  },
  "right_hand": {
    "detected": true,
    "confidence": 0.91,
    "wrist": [-0.25, 0.12, -0.40],
    "curl": [0.0, 0.05, 0.1, 0.1, 0.1]
  }
}
```
*(Onde `curl` é um array normalizado `[thumb, index, middle, ring, pinky]` no intervalo $[0.0, 1.0]$).*

### 5.3. Mapa OSC para VirtualMotionTracker (VMT) / SteamVR

O `pc-daemon` envia pacotes OSC para `127.0.0.1:39570` (porta padrão do VMT):

| Índice VMT | Função | Endereço OSC Principal |
| :--- | :--- | :--- |
| `0` | HMD / Cabeça (se usar VMT como tracker) | `/VMT/Room/Unity` `[i, enable, timeoffset, x, y, z, qx, qy, qz, qw]` |
| `1` | Controle Esquerdo (Index L) | `/VMT/Room/Unity` + `/VMT/Input/Button` + `/VMT/Input/Joystick` |
| `2` | Controle Direito (Index R) | `/VMT/Room/Unity` + `/VMT/Input/Button` + `/VMT/Input/Joystick` |
| `3` | Quadril (Hip / Waist) | `/VMT/Room/Unity` |
| `4` | Pé Esquerdo (Left Foot) | `/VMT/Room/Unity` |
| `5` | Pé Direito (Right Foot) | `/VMT/Room/Unity` |

---

## 6. Arquitetura Matemática & Visão Computacional (Xeon 32 Threads)

### 6.1. Ingestão do Vídeo do Celular

- **Opções recomendadas (sem criar app Android do zero na Fase 1):**
  - **Via Wi-Fi 5 GHz:** **IP Webcam** ou **Larix Broadcaster** transmitindo `1080p @ 30fps` ou `720p @ 60fps` via RTSP/MJPEG.
  - **Via Cabo USB (Zero Wi-Fi congestion):** `adb reverse tcp:8080 tcp:8080` (latência de transporte $< 5\text{ ms}$).
- **Regra de Buffer:** *Drop old frames!* Sempre processar **apenas o frame mais recente** (`cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)` ou thread leitora dedicada sobrescrevendo um buffer compartilhado).

### 6.2. Smart Crop ROI (Solução para Dedos com 1 Câmera)

Com 1 câmera olhando o corpo inteiro em `1080p`, cada mão ocupa cerca de $50 \times 50$ a $90 \times 90$ pixels.
Para obter detecção precisa de dedos sem rodar o modelo pesado na imagem inteira:

1. O **Pose Landmarker** entrega a posição normalizada do punho ($w$) e do dedo indicador/médio ($m$) no frame.
2. Calcula-se o centro $c$ e o tamanho da caixa quadrada $s$ com margem de segurança:
   $$c = w + 0.35 (m - w), \quad s = \text{clamp}\left(2.6 \cdot \|m - w\|_2,\ 160,\ 384\right)$$
3. Recorta-se o ROI quadrado `frame[y1:y2, x1:x2]` na resolução **original** (`1080p`), redimensiona-se para `256x256` e envia-se ao **Hand Landmarker** dedicado daquela mão.

### 6.3. Cálculo de Flexão dos Dedos (*Finger Curl*)

Para cada dedo (usando os 3 vetores de falange $\vec{v}_1, \vec{v}_2, \vec{v}_3$ dos 21 landmarks do MediaPipe):

$$\theta_i = \arccos\left(\frac{\vec{v}_i \cdot \vec{v}_{i+1}}{\|\vec{v}_i\| \, \|\vec{v}_{i+1}\|}\right)$$

$$\text{curl} = \text{clamp}\left(\frac{\theta_1 + \theta_2}{\theta_{\max}},\ 0.0,\ 1.0\right)$$

Onde $\theta_{\max} \approx 2.6\text{ rad}$ ($\approx 150^\circ$) para indicador/médio/anelar/mínimo e $\theta_{\max} \approx 1.8\text{ rad}$ para o polegar.

### 6.4. One Euro Filter ($1\text{€}$ Filter — Anti-Jitter)

Aplicado em cada coordenada $(x, y, z)$ e `curl` dos dedos. Suaviza movimentos lentos (zero tremor parado) e responde instantaneamente em movimentos rápidos:

$$\hat{x}_t = \alpha x_t + (1 - \alpha)\hat{x}_{t-1}, \quad \alpha = \frac{1}{1 + \frac{\tau}{\Delta t}}, \quad \tau = \frac{1}{2\pi f_c}$$

$$f_c = f_{c,\min} + \beta \left|\hat{\dot{x}}_t\right|$$

- **Valores iniciais recomendados:**
  - Posição corporal (`Pose`): $f_{c,\min} = 1.2\text{ Hz}$, $\beta = 0.04$
  - Posição das mãos (`Hands`): $f_{c,\min} = 1.8\text{ Hz}$, $\beta = 0.08$
  - `curl` dos dedos: $f_{c,\min} = 2.0\text{ Hz}$, $\beta = 0.15$

### 6.5. Paralelismo no Xeon (32 Threads)

Distribuição recomendada de *affinity* / workers para não competir com o jogo VR:

- **Worker 1 (`CPU 0`):** Ingestão de vídeo do celular (decode + escrita em `SharedMemory`).
- **Worker 2 (`CPU 1-2`):** `MediaPipe Pose Landmarker (Full/Heavy)` — 33 landmarks 3D.
- **Worker 3 (`CPU 3`):** `MediaPipe Hand Landmarker Left` (Smart Crop ROI).
- **Worker 4 (`CPU 4`):** `MediaPipe Hand Landmarker Right` (Smart Crop ROI).
- **Worker 5 (`CPU 5`):** `pc-daemon` em Rust (UDP 200Hz + AHRS + Fusão + OSC).
- **Threads 6–31:** Totalmente livres para SteamVR, jogo PCVR, encoding NVENC/VAAPI e OS.

### 6.6. Mitigação de Erros, Oclusão e Falsa Detecção

1. **Threshold de Visibilidade:** ignorar landmarks com `visibility < 0.5` ou `presence < 0.5`.
2. **Velocity Clamping (Anti-Teleporte):** se um punho saltar mais de $d_{\max} = 0.25\text{ m}$ em um único frame de câmera ($\Delta t \approx 33\text{ ms}$), descartar o outlier.
3. **Sensor Fusion (IMU $200\text{ Hz}$ + Visão $30-60\text{ Hz}$):**
   - **Rotação** da cabeça e mãos: **sempre** do IMU do Switch/Joy-Con (latência zero, imune a oclusão).
   - **Posição $(x, y, z)$**: do MediaPipe, suavizada e travada ao comprimento real do braço (`arm_length`) obtido na calibração.
4. **Fallback Cinemático ($>300\text{ ms}$):** se uma mão sumir da câmera por mais de $300\text{ ms}$, interpolar suavemente (*lerp*) para uma posição de descanso relativa ao ombro/tronco.
5. **Calibração T-Pose / A-Pose (3 segundos):** grava `eye_height`, `arm_length`, `shoulder_width` e o `yaw` inicial de referência do Switch e dos dois Joy-Cons.

---

## 7. Estrutura de Diretórios do Repositório

```text
switch-vr-horizon/
├── README.md
├── docs/
│   ├── architecture.md
│   └── SWITCH_VR_FULLBODY_MASTER_SPEC.md
├── switch-app/                  # Homebrew Horizon OS (C / libnx / devkitPro)
│   ├── sensor-daemon/           # .nro mínimo UDP 200Hz (SevenSixAxis + Joy-Con L/R)
│   │   ├── Makefile
│   │   └── source/
│   │       └── main.c
│   └── artemis-fork-notes.md    # Notas para integração futura com Artemis-Switch
├── pc-daemon/                   # Cérebro em Rust (baixa latência)
│   ├── Cargo.toml
│   └── src/
│       ├── main.rs
│       ├── protocol.rs          # Struct SwitchVrPacket (repr C, packed)
│       ├── filters.rs           # One Euro Filter + Madgwick/Mahony AHRS
│       ├── fusion.rs            # Fusão IMU + MediaPipe Pose/Hands + IK Fallback
│       └── osc_vmt.rs           # Emissor OSC para VirtualMotionTracker / SlimeVR
├── vision-engine/               # Pipeline MediaPipe (Python -> opcional C++/ONNX)
│   ├── requirements.txt
│   ├── camera_ingest.py         # Captura RTSP/USB sem buffer (latest frame only)
│   ├── pose_worker.py           # MediaPipe Pose Landmarker (33 pts 3D)
│   ├── hand_roi_worker.py       # Smart Crop ROI + MediaPipe Hand Landmarker (21 pts x 2)
│   ├── filters.py               # One Euro Filter em Python
│   ├── tracker_pipeline.py      # Orquestrador multiprocessing + SharedMemory + UDP pro Rust
│   └── calibration.py           # T-Pose / escala em metros
└── tools/
    ├── fake_switch_sender.py    # Simulador UDP de SwitchVrPacket para testar sem console
    ├── udp_packet_inspector.py  # Visualizador rápido dos pacotes do Switch
    └── visualize_3d_pose.py     # Debug 3D do esqueleto + mãos antes de ligar no SteamVR
```

---

## 8. Troubleshooting Rápido (Problemas Clássicos)

| Sintoma | Causa Mais Provável | Correção |
| :--- | :--- | :--- |
| Tablet retorna `(0, 0, -1)` travado | Bug de leitura do modo Handheld sem jogo rodando | Usar `SevenSixAxisSensor` conforme `Cameudis/SWOTS` |
| Avatar girando devagar (Yaw Drift) | Drift normal de giroscópio MEMS sem magnetômetro | Botão de **recenter** rápido (ex: segurar `Minus + Plus` por 1s) ou fusão suave com direção do torso do MediaPipe |
| Mão "teletransporta" ou estica | Falsa detecção do MediaPipe em oclusão | Ativar *velocity clamping* + trava de `arm_length` (IK clamp) |
| Latência de vídeo subindo com o tempo | Buffer acumulado no OpenCV/RTSP | Usar thread leitora descartando frames antigos + `adb reverse` via USB se possível |
| Dedos não detectam bem | Resolução baixa da mão no frame de corpo inteiro | Garantir `1080p` no celular + **Smart Crop ROI** (`256x256`) |

---

## 9. Roteiro de Execução Passo a Passo (Para o Agente)

- **Fase 0 — Alinhamento e Setup (AGORA):**
  1. Consultar memórias locais (GitHub, distro Linux, ferramentas já instaladas).
  2. Criar o repositório `switch-vr-horizon` no GitHub e a estrutura de pastas da Seção 7.
  3. Verificar se `rustc`/`cargo`, `python3`, `pip` e `devkitPro` (`switch-dev`) estão disponíveis.

- **Fase 1 — Vision Engine Standalone (PC + Celular/Webcam):**
  1. Criar `camera_ingest.py` com suporte a RTSP/MJPEG (celular) e índice de webcam (`--source 0`).
  2. Implementar `pose_worker.py` + `hand_roi_worker.py` (Smart Crop ROI) + `One Euro Filter` em `multiprocessing`.
  3. Enviar JSON via UDP para `127.0.0.1:29740` e validar com `visualize_3d_pose.py` mostrando FPS, confiança e uso de CPU.

- **Fase 2 — Daemon Rust (`pc-daemon`) + Simulador:**
  1. Implementar parser `SwitchVrPacket`, filtros (`One Euro` + fusão) e emissor OSC pro **VMT / SlimeVR**.
  2. Validar todo o fluxo até o SteamVR/VMT usando `tools/fake_switch_sender.py` antes de compilar no Switch.

- **Fase 3 — Homebrew Switch (`switch-app/sensor-daemon`):**
  1. Compilar um `.nro` em `libnx` lendo `SevenSixAxisSensor` + Joy-Con L + Joy-Con R.
  2. Transmitir `SwitchVrPacket` via UDP a $200\text{ Hz}$ para o IP do PC Linux.

- **Fase 4 — Integração de Vídeo & Calibração Final:**
  1. Subir **Sunshine** no PC Linux + **Artemis-Switch** no Switch ($1280 \times 720$ @ $60\text{ fps}$ SBS).
  2. Ajustar calibração T-Pose, offsets dos Joy-Cons e fallback de oclusão ($>300\text{ ms}$).
  3. Testar em SteamVR Home $\rightarrow$ VRChat / Job Simulator / Boneworks.

---

## 10. Primeira Tarefa Solicitada ao Agente

Após ler este arquivo e consultar suas memórias locais:

1. Confirme os dados do ambiente (distro Linux, se `cargo`, `python3`, `devkitPro` estão instalados, e qual conta/organização do GitHub usar).
2. Crie o repositório no GitHub e inicialize a estrutura de pastas da Seção 7.
3. Apresente um resumo curto do plano para a **Fase 1 (Vision Engine Multi-Thread)** antes de começar a codar.