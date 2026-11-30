#!/usr/bin/env bash
# Testaufbau nuorb-gatee (Gate D und E). Nur diese Befehle, alles andere wird abgelehnt:
#   gatee.sh image          NuOrb-, Sandbox- und Egress-Image vollständig aus dem aktuellen, sauberen Commit bauen
#   gatee.sh up             starten, mit frischem Workspace-Volume und neuer Sandbox
#   gatee.sh down           stoppen. Nimmt keine Optionen an: Volumes werden nie gelöscht, auch nicht mit -v
#   gatee.sh lauf ARGS…     up, GENAU EIN Lauf von coding-poc.py mit ARGS, danach immer down. Exit wie der Harness
#   gatee.sh ps | config | logs [DIENST]
# NUORB_GATEE_DELEGATION=1 bis 4 schaltet Unteragenten ein (Gate E), Standard 0 (Gate D). Vor einem Lauf mit einem
# Mock-Gehirn muss tools/mock-llm.py 28434 laufen. Images, Volumes und Ergebnisse räumt dieses Skript nie auf.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."     # docker/
die() { echo "gatee.sh: $*" >&2; exit 2; }

cmd="${1:-}"
[ $# -gt 0 ] && shift
case "$cmd" in
  image|up|down|ps|config) [ $# -eq 0 ] || die "$cmd nimmt keine weiteren Angaben an (auch kein -v)" ;;
  logs) [ $# -le 1 ] && [[ "${1:-nuorb}" =~ ^[a-z][a-z-]*$ ]] || die "logs nimmt höchstens einen Dienstnamen an" ;;
  lauf) ;;
  *) die "unbekannter Befehl '$cmd' (image, up, down, lauf, ps, config, logs)" ;;
esac

foreign=$(compgen -e | grep -E '^(DOCKER|COMPOSE)_' | tr '\n' ' ' || true)
[ -z "$foreign" ] || die "gesetzt: $foreign(nur die lokale Docker-Verbindung ist erlaubt)"

full=$(git rev-parse HEAD)
short=${full:0:12}
NUORB_GATEE_LAUF="kein"                  # nur up vergibt einen echten Namen, down und ps brauchen keinen
case "${NUORB_GATEE_DELEGATION:-0}" in [0-4]) ;; *) die "NUORB_GATEE_DELEGATION muss 0 bis 4 sein" ;; esac

started=0                                       # 1 erst direkt vor „compose up“: nur Eigenes wird wieder gestoppt

# Jeder docker-Aufruf mit leerer Umgebung und fester lokaler Verbindung: Weder ein Docker-Kontext noch fremde
# NUORB_-Werte (z. B. eine andere Allowlist) wirken mit. Die Compose-Werte stehen vollständig hier.
docker() {
  env -i PATH="$PATH" HOME="$HOME" DOCKER_HOST=unix:///var/run/docker.sock \
    NUORB_SANDBOX_PREFIX=nuorb-gatee NUORB_SANDBOX_VERSION="gatee-$short" NUORB_GATEE_COMMIT="$short" \
    NUORB_GATEE_LAUF="$NUORB_GATEE_LAUF" NUORB_GATEE_DELEGATION="${NUORB_GATEE_DELEGATION:-0}" docker "$@"
}

compose() {
  docker compose --env-file tools/coding-poc/multi-agent/gatee-compose-leer.txt -p nuorb-gatee -f compose.yaml -f compose.test.yaml -f sandbox/compose.sandbox.yaml \
    -f sandbox/compose.sbx-test.yaml -f tools/coding-poc/multi-agent/compose.gatee.yaml "$@"
}

need_clean() {
  local dirty
  dirty=$(git status --porcelain --untracked-files=all -- .)
  [ -z "$dirty" ] || die "Arbeitsbaum unter docker/ nicht sauber, der Stand wäre nicht belegt"
}

build_images() {
  need_clean
  mkdir -p .work
  ctx=$(mktemp -d "$PWD/.work/gatee-image.XXXXXX")
  trap 'rm -rf "$ctx"' EXIT
  # nur versionierte Dateien dieses Commits, nie der Arbeitsordner
  git archive --format=tar "$full" . | tar -xf - -C "$ctx"
  local label="org.nuorb.test.commit=$full"
  docker build --label "$label" -t "nuorb:gatee-$short" "$ctx"
  docker build --label "$label" --build-arg SANDBOX_UID=10100 --build-arg SANDBOX_GID=10100 \
    -t "nuorb-sandbox:gatee-$short" "$ctx/sandbox"
  docker build --label "$label" -t "nuorb-egress:gatee-$short" "$ctx/sandbox/egress"
}

start() {
  need_clean
  local image other
  for image in nuorb nuorb-sandbox nuorb-egress; do
    [ "$(docker image inspect -f '{{index .Config.Labels "org.nuorb.test.commit"}}' "$image:gatee-$short")" = "$full" ] \
      || die "$image:gatee-$short fehlt oder ist nicht aus $full gebaut (gatee.sh image)"
  done
  # auch die eigenen Container: up auf einem laufenden Aufbau wäre kein frischer Lauf
  other=$(docker ps -a --format '{{.Names}}' --filter status=running --filter status=paused --filter status=restarting)
  other=$(grep -E -- '(-(sandbox|egress)|^nuorb-gatee)$' <<<"$other" || true)
  [ -z "$other" ] || die "es läuft schon ein Testaufbau mit Sandbox: $other"
  NUORB_GATEE_LAUF="$(date +%Y%m%d-%H%M%S)-$RANDOM"
  started=1
  compose up -d --no-build --force-recreate
}

case "$cmd" in
  image) build_images ;;
  up) start ;;
  down) compose down ;;
  ps) compose ps ;;
  config) compose config ;;
  logs) compose logs --tail 200 "$@" ;;
  lauf)
    # auch nach Abbruch oder halbem Start stoppen. Scheitern schon die Prüfungen in start, bleibt alles unberührt.
    trap 'if [ "$started" = 1 ]; then compose down; fi' EXIT
    start
    rc=0
    nice -n 19 ionice -c3 python3 tools/coding-poc.py "$@" || rc=$?
    exit "$rc" ;;
esac
