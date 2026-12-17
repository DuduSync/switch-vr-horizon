#!/usr/bin/env bash
# Build VirtualMotionTracker (VMT) v0.15 as a Linux SteamVR driver and register it.
#
# Crédito: receita adaptada de NewYorkImperialist/myphonevision
#   https://github.com/NewYorkImperialist/myphonevision/blob/main/tools/linux/vmt.sh
# VMT (https://github.com/gpsnmeajp/VirtualMotionTracker) é distribuído sob licença MIT
# (Copyright (c) 2020 gpsnmeajp). O código-fonte baixado mantém seus avisos de licença.
#
# VMT só publica binários Windows; com os patches abaixo o driver compila no g++ Linux.
# O pc-daemon fala com o driver inalterado via OSC 39570 (envio) e 39571 (respostas).
set -euo pipefail

VMT_COMMIT=336155b93e2049195b2bc707d959c8207b3da1ef   # VMT v0.15

BUILD_DIR="${HOME}/.local/share/swvr/vmt-linux"
STEAMVR="${HOME}/.local/share/Steam/steamapps/common/SteamVR"
REGISTER=1
CLEAN=0

die() { echo "erro: $*" >&2; exit 1; }

usage() {
    cat <<EOF
Uso: $(basename "$0") [opções]
  --build-dir <dir>   Diretório de build/instalação (default: $BUILD_DIR)
  --steamvr <dir>     Diretório do SteamVR (default: $STEAMVR)
  --no-register       Compila mas não roda vrpathreg.sh adddriver
  --clean             Apaga o diretório de build antes de compilar
  -h, --help          Mostra esta ajuda
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --build-dir) [ $# -ge 2 ] || die "--build-dir exige um caminho"; BUILD_DIR="$2"; shift 2 ;;
        --steamvr)   [ $# -ge 2 ] || die "--steamvr exige um caminho"; STEAMVR="$2"; shift 2 ;;
        --no-register) REGISTER=0; shift ;;
        --clean) CLEAN=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "opção desconhecida: $1 (use --help)" ;;
    esac
done

for tool in curl tar sed make g++ nm; do
    command -v "$tool" >/dev/null 2>&1 || die "ferramenta obrigatória não encontrada: $tool"
done

[ "$CLEAN" = 1 ] && rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR"

TARBALL="$BUILD_DIR/vmt-$VMT_COMMIT.tar.gz"
if [ ! -s "$TARBALL" ]; then
    echo ">> baixando VMT v0.15 ($VMT_COMMIT)..."
    curl -fsSL "https://codeload.github.com/gpsnmeajp/VirtualMotionTracker/tar.gz/$VMT_COMMIT" -o "$TARBALL.tmp"
    mv "$TARBALL.tmp" "$TARBALL"
fi

echo ">> extraindo e aplicando patches..."
rm -rf "$BUILD_DIR/src"
mkdir -p "$BUILD_DIR/src"
tar -xzf "$TARBALL" -C "$BUILD_DIR/src" --strip-components 1

cd "$BUILD_DIR/src/vmt_driver"
sed -i 's|#include <windows.h>||' framework.h DirectOSC.h
sed -i 's|__declspec( dllexport )|__attribute__((visibility("default")))|' dllmain.h
sed -i '/^\/\/DLLの基本処理/,/^}/d' dllmain.cpp                      # remove DllMain
sed -i 's/\* VMTDriver::Get/* Get/' dllmain.cpp                       # qualificação só do MSVC
sed -i 's/static void OSCReceiver::/static void /' CommunicationManager.h
sed -i 's/, __VA_ARGS__)/, ##__VA_ARGS__)/' Log.h                     # macros de log sem varargs
sed -i '1i #include <cstdarg>' Log.cpp
sed -i '/::CreateMutexA(nullptr, FALSE, "VMT_Mutex");/d' ServerTrackedDeviceProvider.cpp
sed -i 's/\bif (isnan(/if (std::isnan(/' TrackedDeviceServerDriver.cpp
sed -i 's|"\\\\setting.json"|"/setting.json"|' Config.cpp

O=../oscpack_1_1_0
OUT="$BUILD_DIR/src/build/vmt/bin/linux64"
mkdir -p "$OUT"

echo ">> compilando driver_vmt.so..."
g++ -std=c++17 -shared -fPIC -O2 -w -I. -I../eigen-3.3.7 -I../openvr-1.23.7/headers -I.. -I$O \
    *.cpp $O/osc/OscOutboundPacketStream.cpp $O/osc/OscReceivedElements.cpp $O/osc/OscTypes.cpp \
    $O/ip/IpEndpointName.cpp $O/ip/posix/*.cpp \
    -o "$OUT/driver_vmt.so"

# sem grep -q: saída antecipada gera SIGPIPE no nm e falha com pipefail
nm -D --defined-only "$OUT/driver_vmt.so" | grep HmdDriverFactory >/dev/null \
    || die "driver_vmt.so não exporta HmdDriverFactory"

# Instala fora de src/ para um rebuild falho não derrubar o driver já registrado.
rm -rf "$BUILD_DIR/vmt"
cp -r "$BUILD_DIR/src/build/vmt" "$BUILD_DIR/vmt"
# VMT rejeita poses até RoomMatrix existir (o VMT Manager faz isso no Windows).
echo '{"RoomMatrix":[1,0,0,0, 0,1,0,0, 0,0,1,0]}' > "$BUILD_DIR/vmt/setting.json"

SO="$BUILD_DIR/vmt/bin/linux64/driver_vmt.so"
echo ">> OK: $SO"
echo ">> sha256: $(sha256sum "$SO" | cut -d' ' -f1)"
echo ">> tamanho: $(stat -c %s "$SO") bytes"

if [ "$REGISTER" = 0 ]; then
    echo ">> registro pulado (--no-register)."
    echo "   Para registrar depois: \"$STEAMVR/bin/vrpathreg.sh\" adddriver \"$BUILD_DIR/vmt\""
    exit 0
fi

if [ ! -x "$STEAMVR/bin/vrpathreg.sh" ]; then
    echo ">> SteamVR não encontrado em: $STEAMVR"
    echo "   Instale o SteamVR e rode:"
    echo "     \"$STEAMVR/bin/vrpathreg.sh\" adddriver \"$BUILD_DIR/vmt\""
    exit 0
fi

if "$STEAMVR/bin/vrpathreg.sh" show 2>/dev/null | grep -Fq "$BUILD_DIR/vmt"; then
    echo ">> driver já registrado no SteamVR: $BUILD_DIR/vmt"
else
    "$STEAMVR/bin/vrpathreg.sh" adddriver "$BUILD_DIR/vmt"
    echo ">> driver registrado no SteamVR: $BUILD_DIR/vmt (reinicie o SteamVR)"
fi
