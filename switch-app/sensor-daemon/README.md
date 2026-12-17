# sensor-daemon (SwitchVR-Horizon)

Homebrew libnx (`.nro`) que lê o IMU do tablet (`SevenSixAxisSensor`), os Joy-Cons
esquerdo/direito destacados (six-axis + botões + analógicos) e envia
`SwitchVrPacket` (168 bytes, little-endian, packed) via UDP a ~200 Hz para o
`pc-daemon` (porta padrão `29750`).

## Compilar

Requer devkitPro (devkitA64 + libnx + switch-tools). Exemplo sem root em
`/home/dudu/devkitpro`:

```sh
export DEVKITPRO=/home/dudu/devkitpro
export DEVKITA64=$DEVKITPRO/devkitA64
cd switch-app/sensor-daemon
make -j12
```

Gera `sensor-daemon.nro` (~264 KB). `make clean` remove `build/` e artefatos.

## Instalar e configurar

1. Copie `sensor-daemon.nro` para `sdmc:/switch/sensor-daemon.nro`.
2. Opcional: crie `sdmc:/switch/swvr.conf` com `ip porta` do PC:
   ```text
   192.168.100.100 29750
   ```
   Sem o arquivo, usa `192.168.100.100:29750`.
3. Abra pelo hbmenu. O console mostra `pkts/s` uma vez por segundo.

## Limitações conhecidas

- `.nro` roda em foreground (hbmenu): não roda junto com um jogo/streaming.
  Para rodar em paralelo ao Artemis-Switch/streaming será preciso converte-lo
  em sysmodule Atmosphère (`exefs.nsp` + `toolbox.json`).
- O quaternion do tablet vem do `SevenSixAxisSensor` (WXYZ). A libnx não expõe
  quaternion para os Joy-Cons (`direction` 3x3); `left_imu.quat`/`right_imu.quat`
  vão como identidade `(1,0,0,0)` e a fusão fica no `pc-daemon`.
- Stream placeholder do HOME (`accel ~(0,0,-1)` parado com gyro zero ou
  `|accel| < 0.10g`) é tratado como inválido e enviado como zeros/quat identidade.
