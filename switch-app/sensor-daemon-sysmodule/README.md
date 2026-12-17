# sensor-daemon-sysmodule (SwitchVR-Horizon)

Versão **sysmodule do Atmosphère** do `sensor-daemon`: roda em background junto
com jogos/streaming (ex.: Artemis-Switch/Moonlight), sem console/stdout. Lê o IMU
do tablet (`SevenSixAxisSensor`), os Joy-Cons destacados (`No1`/`No2`, six-axis +
botões + analógicos) e envia `SwitchVrPacket` (168 bytes, packed, little-endian)
via UDP a ~200 Hz para o `pc-daemon` (porta padrão `29750`).

## Title ID

`4200000000007E10` (homebrew, fora do usado pelo SWOTS `...7E09`).

## Compilar

Requer devkitPro (devkitA64 + libnx + switch-tools). Exemplo sem root:

```sh
export DEVKITPRO=/home/dudu/devkitpro
export DEVKITA64=$DEVKITPRO/devkitA64
export PATH=$DEVKITA64/bin:$DEVKITPRO/tools/bin:$PATH
cd switch-app/sensor-daemon-sysmodule
make -j12
```

Gera, além de `sensor-daemon-sysmodule.nsp/.nso/.npdm`:

```text
dist/atmosphere/contents/4200000000007E10/exefs.nsp
dist/atmosphere/contents/4200000000007E10/toolbox.json
```

`make clean` remove `build/`, `dist/` e os artefatos.

## Instalar no SD

Copie a pasta `dist/atmosphere/contents/4200000000007E10/` para a raiz do SD
(Atmosphère), resultando em:

```text
sdmc:/atmosphere/contents/4200000000007E10/exefs.nsp
sdmc:/atmosphere/contents/4200000000007E10/toolbox.json
```

Config opcional `sdmc:/switch/swvr.conf` com `ip porta` do PC:

```text
192.168.100.100 29750
```

Sem o arquivo, usa `192.168.100.100:29750`. A config é lida na inicialização do
módulo (boot do console).

## Testar no PC

```sh
python3 tools/udp_packet_inspector.py
```

## Avisos

- O sysmodule **roda sempre no boot** enquanto estiver em `atmosphere/contents/`.
  Para desativar/remover, apague a pasta `atmosphere/contents/4200000000007E10/`.
- Sem `consoleInit`/stdout: não há logs na tela. Use o inspetor UDP no PC.
- Não roda no Ryujinx (sysmodule exefs.nsp não é suportado lá).
- Não testado em hardware real até o momento.
