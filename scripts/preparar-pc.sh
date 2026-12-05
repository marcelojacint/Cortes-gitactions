#!/usr/bin/env bash
# Prepara este PC (Ubuntu/Debian) para rodar a coleta e a edição dos cortes do Corte de Mestre.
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

echo "== 1/3 Programas do sistema (pede a sua senha do sudo) =="
sudo apt-get update -qq
sudo apt-get install -y ffmpeg fonts-inter fonts-dejavu-core python3-venv python3-pip git curl tar \
  libnss3 libatk-bridge2.0-0 libgbm1 libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 libpango-1.0-0
sudo apt-get install -y libasound2t64 2>/dev/null || sudo apt-get install -y libasound2 || true

echo "== 2/3 Runner do GitHub em $DIR =="
mkdir -p "$DIR"
cd "$DIR"
if [ ! -f ./config.sh ]; then
  VERSAO=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest \
           | grep -m1 '"tag_name"' | sed -E 's/.*"v([^"]+)".*/\1/')
  ARQ=x64
  case "$(uname -m)" in aarch64|arm64) ARQ=arm64 ;; esac
  curl -fsSL -o runner.tar.gz \
    "https://github.com/actions/runner/releases/download/v${VERSAO}/actions-runner-linux-${ARQ}-${VERSAO}.tar.gz"
  tar xzf runner.tar.gz
  rm runner.tar.gz
  sudo ./bin/installdependencies.sh || true
fi
./config.sh --unattended --replace --url "$REPO_URL" --token "$TOKEN" \
  --name "$(hostname)-cortes" --labels cortes

echo "== 3/3 Serviço: o runner liga sozinho junto com o PC =="
sudo ./svc.sh install "$USER"
sudo ./svc.sh start
sudo ./svc.sh status | head -5 || true

echo
echo "Pronto. O PC aparece como 'Idle' em $REPO_URL/settings/actions/runners"
echo "Avise o Claude para apontar os workflows para este PC."
echo "Os jobs que chegarem com o PC desligado esperam na fila e rodam quando ele ligar."
