# VMT Linux (driver SteamVR)

`build_vmt_linux.sh` baixa o VirtualMotionTracker v0.15 (commit fixo
`336155b93e2049195b2bc707d959c8207b3da1ef`), aplica os patches para Linux e
compila `driver_vmt.so` com g++. O VMT é MIT (c) 2020 gpsnmeajp; a receita de
patches foi adaptada de `NewYorkImperialist/myphonevision` (`tools/linux/vmt.sh`).

## Uso

```bash
tools/linux/build_vmt_linux.sh                 # compila e registra no SteamVR, se existir
tools/linux/build_vmt_linux.sh --no-register   # só compila
tools/linux/build_vmt_linux.sh --build-dir /outro/dir --steamvr /outro/SteamVR
tools/linux/build_vmt_linux.sh --clean         # apaga o build antes de recompilar
```

Requisitos: `curl`, `tar`, `sed`, `make`, `g++`, `nm` (binutils).

## Onde fica

- Driver: `~/.local/share/swvr/vmt-linux/vmt/bin/linux64/driver_vmt.so`
- Config: `~/.local/share/swvr/vmt-linux/vmt/setting.json`
  (matriz de sala identidade; o VMT rejeita poses sem ela)

Registro manual no SteamVR (se instalado depois):

```bash
~/.local/share/Steam/steamapps/common/SteamVR/bin/vrpathreg.sh \
  adddriver ~/.local/share/swvr/vmt-linux/vmt
```

Reinicie o SteamVR após registrar.

## Comunicação com o pc-daemon

O pc-daemon fala com o driver pela rede local, sem bibliotecas extras:

- **OSC UDP porta 39570** (daemon → driver): poses dos trackers
  (`/VMT/Room/Unity` etc.) e `ping`.
- **OSC UDP porta 39571** (driver → daemon): respostas, incluindo o reply do ping.

O driver aparece no SteamVR como trackers virtuais assim que recebe poses válidas.
