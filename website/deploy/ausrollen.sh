#!/usr/bin/env bash
# Baut die NuOrb-Website am Desktop und überträgt das Image auf den Server. NUR MIT FREIGABE DES PROJEKTINHABERS AUSFÜHREN.
# Auf dem Server wird nie gebaut. Der Block nuorb.loopout.tech im äußeren Caddy muss einmalig eingetragen sein
# (deploy/outer-caddy-block.caddy, NUORB_DEPLOYMENT_GUIDE.md).
# Aufruf: deploy/ausrollen.sh                    bauen, prüfen, übertragen, starten
#         deploy/ausrollen.sh --zurueck <tag>    auf ein früheres Image zurückgehen
# Voraussetzungen: Docker lokal, SSH-Alias des Servers, dort das Docker-Netz des äußeren Caddy.
# Ziel per Variable oder in deploy/ziel.local (nicht im Repo, siehe deploy/ziel.local.example):
#   NUORB_SITE_HOST    SSH-Alias des Servers (Pflicht)
#   NUORB_SITE_DOCKER  Docker-Aufruf auf dem Server (Standard "docker", z. B. "sudo -n docker")
#   NUORB_SITE_NETZ    Docker-Netz, das der äußere Caddy mit nuorb-site teilt (Standard "web")
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=/dev/null
# Die Datei gilt nur, wenn kein Host per Variable kommt (Variable geht vor)
[[ -z "${NUORB_SITE_HOST-}" && -f deploy/ziel.local ]] && . deploy/ziel.local
ZIEL=/opt/nuorb-site
HOST="${NUORB_SITE_HOST:?NUORB_SITE_HOST fehlt (Variable oder deploy/ziel.local)}"
DOCKER="${NUORB_SITE_DOCKER:-docker}"
NETZ="${NUORB_SITE_NETZ:-web}"
[[ "$NETZ" =~ ^[a-z0-9_-]+$ ]] || { echo "NUORB_SITE_NETZ ungültig."; exit 1; }
[[ "$HOST" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "NUORB_SITE_HOST ungültig."; exit 1; }
echo "Ziel: $HOST, Docker: $DOCKER, Netz: $NETZ"

if [[ "${1:-}" == "--zurueck" ]]; then
	TAG="${2:?Tag angeben, z. B. 2026-11-27-1030}"
	[[ "$TAG" =~ ^[0-9-]+$ ]] || { echo "Tag ungültig."; exit 1; }
	ssh "$HOST" "cd $ZIEL && $DOCKER image inspect nuorb-site:$TAG >/dev/null && printf 'NUORB_SITE_TAG=%s\nNUORB_SITE_NETZ=%s\n' $TAG $NETZ > .env && $DOCKER compose up -d"
	echo "Zurück auf $TAG."; exit 0
fi

[[ -z "$(git status --porcelain -- .)" ]] || { echo "website/ nicht sauber: erst committen."; exit 1; }
TAG="$(date +%Y-%m-%d-%H%M)"
export TMPDIR="$PWD/.tmp"; mkdir -p "$TMPDIR"
nice -n 19 npm ci --no-audit --no-fund
nice -n 19 npm run build          # enthält scripts/check.mjs (Datenschutz-Scan, Links, i18n, keine Fremd-Ressourcen)
nice -n 19 npm run typecheck
nice -n 19 node tools/audit.mjs   # Browser-Prüfung (Konsole, CSP, Requests, Layout)
nice -n 19 docker build --pull -t "nuorb-site:$TAG" -f deploy/Dockerfile .
ssh "$HOST" "$DOCKER network inspect $NETZ >/dev/null" || { echo "Netz $NETZ fehlt auf $HOST."; exit 1; }
docker save "nuorb-site:$TAG" | gzip -1 | ssh "$HOST" "gunzip | $DOCKER load -q"
ssh "$HOST" "test -d $ZIEL || sudo -n install -d -o \$USER -g \$USER $ZIEL"
scp -q deploy/docker-compose.vps.yml "$HOST:$ZIEL/docker-compose.yml"
ssh "$HOST" "cd $ZIEL && printf 'NUORB_SITE_TAG=%s\nNUORB_SITE_NETZ=%s\n' $TAG $NETZ > .env && $DOCKER compose up -d && sleep 6 && $DOCKER compose ps"
echo "Ausgerollt: nuorb-site:$TAG. Prüfen: deploy/pruefe-live.sh"
