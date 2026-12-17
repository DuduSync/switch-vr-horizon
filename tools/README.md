# tools/ — Ferramentas de teste e debug

## `fake_switch_sender.py`

Simula o Switch enviando `SwitchVrPacket` (168 bytes, little-endian, packed, magic `0x53575652`) via UDP a 200 Hz.

```bash
# selftest (sem rede)
python3 tools/fake_switch_sender.py --selftest

# enviar para o daemon em 127.0.0.1:29750 por 10s
python3 tools/fake_switch_sender.py --ip 127.0.0.1 --port 29750 --rate 200 --duration 10

# infinito, começando seq em 1000
python3 tools/fake_switch_sender.py --seq-start 1000
```

## `udp_packet_inspector.py`

Escuta UDP e decodifica os pacotes do Switch; imprime resumo 1x/segundo (pkts/s, perdidos via `seq`, quat/acc/gyro, botões, sticks). Conta inválidos (magic/tamanho).

```bash
python3 tools/udp_packet_inspector.py --selftest

# escutar 0.0.0.0:29750 por 10s
python3 tools/udp_packet_inspector.py --seconds 10

# porta/bind específicos + verbose (cada pacote)
python3 tools/udp_packet_inspector.py --bind 127.0.0.1 --port 29799 --verbose
```

## `visualize_3d_pose.py`

Debug 3D do esqueleto + mãos antes do SteamVR. Escuta o JSON de visão em UDP `127.0.0.1:29741` (o `phone-camera/server.py` encaminha uma cópia para essa porta; ou use `--demo` sem rede). Requer `cv2` e `numpy` (`vision-engine/.venv/bin/python`).

```bash
# demo headless salvando o último frame
vision-engine/.venv/bin/python tools/visualize_3d_pose.py --demo --frames 5 --headless --save /tmp/opencode/viz_test.png

# escutando o vision-engine de verdade (janela interativa: A/D giram, Q sai)
vision-engine/.venv/bin/python tools/visualize_3d_pose.py --port 29740

# escutar 60 frames headless
vision-engine/.venv/bin/python tools/visualize_3d_pose.py --frames 60 --headless --save /tmp/opencode/viz.png
```

Campos lidos: `head_pos`, `body` (dict de pontos `[x,y,z]`), `left_hand`/`right_hand` (`detected`, `confidence`, `wrist`, `curl[5]`). Sistema: X direita, Y cima, Z frente-negativo.
