#!/usr/bin/env bash
# Prepara este PC (Fedora ou Ubuntu/Debian) para rodar a coleta e a edição dos cortes do Corte de Mestre.
# O YouTube bloqueia o download nos servidores do GitHub; aqui o GitHub Actions usa a sua internet.
#
# Uso:  bash preparar-pc.sh <TOKEN>
# O TOKEN aparece em GitHub → Cortes-gitactions → Settings → Actions → Runners → New self-hosted runner,
# na linha "./config.sh --url ... --token XXXXX". Ele vale por 1 hora e só serve para registrar este PC.
set -euo pipefail

TOKEN="${1:-}"
REPO_URL="https://github.com/marcelojacint/Cortes-gitactions"
DIR="$HOME/actions-runner-cortes"

if [ -z "$TOKEN" ]; then
  echo "Falta o token. Uso: bash preparar-pc.sh <TOKEN>"
  echo "Pegue em: $REPO_URL/settings/actions/runners/new"
  exit 1
fi

# lê a lista inteira antes de procurar: "| grep -q" fecha o pipe cedo e, com pipefail, dá falso negativo
tem_x264() { command -v ffmpeg >/dev/null && [[ "$(ffmpeg -hide_banner -encoders 2>/dev/null)" == *libx264* ]]; }

echo "== 1/3 Programas do sistema (pede a sua senha do sudo) =="
if command -v dnf >/dev/null; then
  # Fedora
  sudo dnf install -y git curl tar python3 python3-pip rsms-inter-fonts dejavu-sans-fonts \
    nss atk at-spi2-atk libdrm libxkbcommon libXcomposite libXdamage libXrandr mesa-libgbm pango alsa-lib cups-libs
  if ! tem_x264; then
    # o ffmpeg do Fedora (ffmpeg-free) não tem o codificador H.264 (libx264); o completo vem do RPM Fusion
    echo "-- Ativando o RPM Fusion (free) para o ffmpeg completo, com H.264"
    sudo dnf install -y "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm"
    if rpm -q ffmpeg-free >/dev/null 2>&1; then
      sudo dnf swap -y ffmpeg-free ffmpeg --allowerasing
    else
      sudo dnf install -y ffmpeg --allowerasing
    fi
  fi
elif command -v apt-get >/dev/null; then
  # Ubuntu / Debian
  sudo apt-get update -qq
  sudo apt-get install -y ffmpeg fonts-inter fonts-dejavu-core python3-venv python3-pip git curl tar \
    libnss3 libatk-bridge2.0-0 libgbm1 libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 libpango-1.0-0
  sudo apt-get install -y libasound2t64 2>/dev/null || sudo apt-get install -y libasound2 || true
else
  echo "Não reconheci o gerenciador de pacotes (nem dnf nem apt). Instale ffmpeg (com libx264), python3 e git."
  exit 1
fi
tem_x264 || { echo "O ffmpeg instalado não tem libx264. Pare aqui e avise o Claude."; exit 1; }
python3 -m venv --help >/dev/null || { echo "Falta o módulo venv do Python."; exit 1; }

echo "== 2/3 Runner do GitHub em $DIR =="
mkdir -p "$DIR"
cd "$DIR"
if [ ! -f ./config.sh ]; then
  # versão mais nova do runner, sem "| grep -m1" (fecha o pipe cedo e o curl falha com erro 23)
  VERSAO=""
  URL_FINAL=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/actions/runner/releases/latest || true)
  if [[ "$URL_FINAL" =~ /tag/v([0-9][0-9.]*)$ ]]; then
    VERSAO="${BASH_REMATCH[1]}"
  else
    JSON=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest || true)
    if [[ "$JSON" =~ \"tag_name\":[[:space:]]*\"v([0-9][0-9.]*)\" ]]; then
      VERSAO="${BASH_REMATCH[1]}"
    fi
  fi
  [ -n "$VERSAO" ] || { echo "Não consegui descobrir a versão do runner. Avise o Claude."; exit 1; }
  echo "-- Runner v$VERSAO"
  ARQ=x64
  case "$(uname -m)" in aarch64|arm64) ARQ=arm64 ;; esac
  curl -fsSL -o runner.tar.gz \
    "https://github.com/actions/runner/releases/download/v${VERSAO}/actions-runner-linux-${ARQ}-${VERSAO}.tar.gz"
  tar xzf runner.tar.gz
  rm runner.tar.gz
  sudo ./bin/installdependencies.sh || true
fi
if [ ! -f .runner ]; then
  ./config.sh --unattended --replace --url "$REPO_URL" --token "$TOKEN" \
    --name "$(hostname)-cortes" --labels cortes
else
  echo "-- Este PC já está registrado; pulando o config.sh"
fi

echo "== 3/3 Serviço: o runner liga sozinho junto com o PC =="
if [ ! -f .service ]; then
  sudo ./svc.sh install "$USER"
fi
# Fedora com SELinux: o systemd não executa scripts da pasta pessoal sem este rótulo (erro 203/EXEC)
if command -v getenforce >/dev/null && [ "$(getenforce)" = "Enforcing" ]; then
  sudo chcon -t bin_t "$DIR/runsvc.sh" || true
fi
sudo ./svc.sh stop >/dev/null 2>&1 || true
sudo ./svc.sh start
sleep 3
sudo ./svc.sh status | head -6 || true

echo
echo "Pronto. O PC aparece como 'Idle' em $REPO_URL/settings/actions/runners"
echo "Avise o Claude para apontar os workflows para este PC."
echo "Os jobs que chegarem com o PC desligado esperam na fila e rodam quando ele ligar."
