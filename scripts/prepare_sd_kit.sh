#!/usr/bin/env bash
# Monta o kit pronto para copiar na raiz do SD do Switch em dist/switch/.
# Uso: scripts/prepare_sd_kit.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST="$ROOT/dist/switch"
ARTEMIS_VERSION="v1.5.5"
ARTEMIS_URL="https://github.com/antoinebou12/Artemis-Switch/releases/download/${ARTEMIS_VERSION}/Artemis-Switch.nro"
ARTEMIS_SHA_URL="${ARTEMIS_URL}.sha256"

mkdir -p "$DIST/switch/Artemis-Switch" \
         "$DIST/atmosphere/contents/4200000000007E10"

# 1. Artemis-Switch (streaming do PC com NVDEC + deko3d)
if [ ! -f "$DIST/switch/Artemis-Switch/Artemis-Switch.nro" ]; then
    echo "[sd] baixando Artemis-Switch ${ARTEMIS_VERSION}..."
    curl -fL --retry 3 -o "$DIST/switch/Artemis-Switch/Artemis-Switch.nro" "$ARTEMIS_URL"
    curl -fsL -o "$DIST/switch/Artemis-Switch/Artemis-Switch.nro.sha256" "$ARTEMIS_SHA_URL" || true
fi
if [ -f "$DIST/switch/Artemis-Switch/Artemis-Switch.nro.sha256" ]; then
    expected="$(awk '{print $1}' "$DIST/switch/Artemis-Switch/Artemis-Switch.nro.sha256" 2>/dev/null || true)"
    actual="$(sha256sum "$DIST/switch/Artemis-Switch/Artemis-Switch.nro" | awk '{print $1}')"
    if [ -n "$expected" ] && [ "$expected" != "$actual" ]; then
        echo "[sd] ERRO: sha256 do Artemis-Switch nao confere (esperado $expected, obtido $actual)" >&2
        exit 1
    fi
fi

# 2. sensor-daemon NRO (teste manual pelo hbmenu)
if [ ! -f "$ROOT/switch-app/sensor-daemon/sensor-daemon.nro" ]; then
    echo "[sd] sensor-daemon.nro nao compilado; compile com switch-app/sensor-daemon (Makefile + devkitPro)" >&2
    exit 1
fi
cp "$ROOT/switch-app/sensor-daemon/sensor-daemon.nro" "$DIST/switch/sensor-daemon.nro"

# 3. sysmodule Atmosphere (roda em background junto com o Artemis)
MOD_DIR="$ROOT/switch-app/sensor-daemon-sysmodule/dist/atmosphere/contents/4200000000007E10"
if [ ! -f "$MOD_DIR/exefs.nsp" ]; then
    echo "[sd] sysmodule nao compilado; compile switch-app/sensor-daemon-sysmodule antes" >&2
    exit 1
fi
cp "$MOD_DIR/exefs.nsp" "$MOD_DIR/toolbox.json" "$DIST/atmosphere/contents/4200000000007E10/"

# 4. config do sensor-daemon (IP do PC)
cat > "$DIST/switch/swvr.conf" <<'EOF'
192.168.100.100 29750
EOF

# 5. instrucoes
cat > "$DIST/LEIA-ME.txt" <<'EOF'
Kit SwitchVR-Horizon para o SD do Switch (Atmosphere)
=====================================================
Copie as pastas `switch/` e `atmosphere/` para a raiz do SD (sdmc:/).

CAMERA DO CELULAR (por enquanto):
  No PC: vision-engine/.venv/bin/python phone-camera/server.py
  Escaneie o QR com o celular (aceite o certificado local) e toque em "Ligar envio".

SENSORES NO SWITCH - OPCAO A (teste manual, sensor-daemon.nro):
  1. Abra o hbmenu e rode sdmc:/switch/sensor-daemon.nro.
  2. Confira `sdmc:/switch/swvr.conf` (IP do PC, padrao 192.168.100.100 29750).
  3. No PC: pc-daemon/target/release/pc-daemon (escuta UDP 29750).

SENSORES NO SWITCH - OPCAO B (jogando via Artemis-Switch):
  O sysmodule em atmosphere/contents/4200000000007E10/ roda sozinho no boot
  junto com o Artemis-Switch. Reinicie o console depois de copiar.
  (Para remover: apague a pasta 4200000000007E10 do SD.)

STREAMING PC -> SWITCH:
  1. PC: Sunshine (flatpak) captura o monitor com a janela SBS do VRto3D.
  2. No Switch: abra o Artemis-Switch (title redirection / full RAM),
     conecte no PC e use perfil 16:9 720p60 (Fit) low latency.
EOF

echo "[sd] kit pronto em $DIST"
find "$DIST" -maxdepth 4 -type f -printf '  %P (%s bytes)\n' | sort
