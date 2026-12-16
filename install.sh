#!/usr/bin/env bash
# Talk Wave one-command install:
#   curl -fsSL https://raw.githubusercontent.com/mrain1p/Talk-Wave/main/install.sh | bash
#
# Makes ./talk-wave (or the folder named as the first argument), fetches the
# stack files, generates the LiveKit keypair, detects this machine's LAN
# address, prepares data/, and starts the stack. Refuses to touch a folder
# that already holds a deployment — it is an installer, not an updater.
set -euo pipefail

REPO="mrain1p/Talk-Wave"
DIR="${1:-talk-wave}"

say() { printf '\n== %s\n' "$*"; }

# The stack files come from the newest RELEASE, not from main: the compose file runs the
# :latest image, which is built from a release, and main between releases can describe an
# image nobody has been given yet. TALKWAVE_REF names a tag or branch to use instead.
REF="${TALKWAVE_REF:-}"
if [ -z "$REF" ]; then
  REF="$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" \
    | sed -n 's/.*"tag_name": *"\([^"]*\)".*/\1/p' | head -n1)" || REF=""
fi
if [ -z "$REF" ]; then
  echo "could not find the newest release (GitHub may be rate-limiting this address)."
  echo "name one yourself and run again, for example: TALKWAVE_REF=v1.0.0"
  exit 1
fi
RAW="https://raw.githubusercontent.com/$REPO/$REF"

command -v docker >/dev/null || { echo "docker is required — install it first"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "docker compose v2 is required"; exit 1; }

if [ -e "$DIR/.env" ] || [ -e "$DIR/livekit.yaml" ]; then
  echo "$DIR already holds a deployment — refusing to overwrite it."
  exit 1
fi

say "Fetching the stack ($REF) into $DIR/"
mkdir -p "$DIR"
cd "$DIR"
curl -fsSL "$RAW/docker-compose.yaml" -o docker-compose.yaml
curl -fsSL "$RAW/Caddyfile" -o Caddyfile
curl -fsSL "$RAW/.env.example" -o .env
curl -fsSL "$RAW/livekit.example.yaml" -o livekit.yaml

say "Generating the LiveKit keypair (one secret, written to both files)"
if command -v openssl >/dev/null; then
  SECRET="$(openssl rand -base64 36 | tr -d '/+=\n')"
else
  SECRET="$(head -c 36 /dev/urandom | base64 | tr -d '/+=\n')"
fi
sed -i "s|REPLACE_WITH_A_FRESH_SECRET|$SECRET|" livekit.yaml
sed -i "s|^LIVEKIT_API_SECRET=.*|LIVEKIT_API_SECRET=$SECRET|" .env

say "Detecting this machine's LAN address"
HOST_IP="$(ip -4 route get 1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src") print $(i+1)}' | head -n1)"
[ -n "$HOST_IP" ] || HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -n "$HOST_IP" ]; then
  sed -i "s|^HOST_IP=.*|HOST_IP=$HOST_IP|" .env
  echo "   HOST_IP=$HOST_IP"
else
  echo "   could not detect it — set HOST_IP in $DIR/.env before callers can connect"
fi

say "Preparing data/ (the services run as uid 1000)"
mkdir -p data
# Ownership needs root on most systems; try, and say so plainly if it fails —
# a root-owned data/ means the app can't read its own files (the login gate
# and docker logs both name it, but never seeing it is better).
if ! chown -R 1000:1000 data 2>/dev/null || ! chmod -R u+rwX data 2>/dev/null; then
  echo "   run this yourself, then start the stack:"
  echo "   sudo chown -R 1000:1000 '$PWD/data' && sudo chmod -R u+rwX '$PWD/data'"
  echo "   docker compose up -d"
  exit 0
fi

say "Starting the stack"
docker compose up -d

say "Done — open https://${HOST_IP:-<this-machine>}:8443"
echo "   (one-time certificate screen, then: set the admin password, add an API key, press Call)"
echo "   Point it at your SUB/WAVE station in the panel: Configuration -> SUB/WAVE Station."
