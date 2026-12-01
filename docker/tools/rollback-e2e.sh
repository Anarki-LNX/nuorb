#!/usr/bin/env bash
# NuOrb: echter Rollback-Test der Update-Hilfe (nuorb-update-run) mit Docker. Nicht in der CI, von Hand starten.
#
# Was er prüft (Ende zu Ende, mit dem echten install.sh und der echten Hilfe, ohne systemd; braucht root/sudo,
# ohne root Exit 96 „NICHT PRÜFBAR“):
#   1. Installiert ein „gutes“ Release v9.9.8 (Image = GOOD_IMAGE) aus einem nachgebauten Release-Server auf 127.0.0.1,
#      Prüfsummen und Attestierung (lokale Stellvertreter-API, ohne gh: „gelistet“) wie bei GitHub.
#   2. Schreibt dieselbe Marke (zufälliger Wert) ins Daten- und ins Zustands-Volume (/opt/nuorb-state, ab v0.7.8).
#   3. Das Panel (im Container als nuorb) fordert v9.9.8 -> v9.9.9 an. v9.9.9 ist dasselbe Image mit einem
#      HEALTHCHECK, der immer scheitert.
#   4. Die Hilfe prüft Anforderung, SHA256SUMS und Attestierung, startet install.sh v9.9.9 (mit Sicherung),
#      sieht den Container nicht gesund werden und rollt automatisch zurück.
#   Erwartet: status.json "rolled_back", .env wieder NUORB_VERSION=9.9.8, Container gesund auf dem alten Image,
#   beide Marken wieder mit dem Wert von vor dem Update (auch wenn sie unter v9.9.9 geändert wurden), beide aus
#   derselben Sicherung (gleicher Wert in data.tar.gz und state.tar.gz), genau eine Sicherung, update.log in control/status, Zustand der Hilfe in .update-helper.
#
# Voraussetzungen: root (sudo), docker (mit compose), curl, python3. Dauer: etwa 10 Minuten (install.sh wartet bis zu
# 5 Minuten auf den kaputten Container). Freie Ports 18443, 18444 und ein zufälliger Port für Registry und Server.
#
#   sudo GOOD_IMAGE=ghcr.io/anarki-lnx/nuorb:0.7.7 bash docker/tools/rollback-e2e.sh
#
# Aufräumen: Container mit "docker compose -p NAME down" (ohne -v, Projektregel). Die Test-Volumes <NAME>_data,
# <NAME>_models und <NAME>_state bleiben liegen, der Befehl zum Löschen steht am Ende. Arbeitsordner: docker/.work/rollback-e2e (nie /tmp).
set -euo pipefail

HERE="$(cd -P -- "$(dirname -- "$0")/.." && pwd -P)"          # docker/
GOOD_IMAGE="${GOOD_IMAGE:-ghcr.io/anarki-lnx/nuorb:0.7.7}"
NAME="nuorbrb$$"
W="$HERE/.work/rollback-e2e/$NAME"
DIR="$W/inst"
SRV="$W/srv"
REG="$NAME-registry"
PIDS=()
FAILS=0

say() { printf '==> %s\n' "$*"; }
check() {   # check BESCHREIBUNG BEFEHL...
  local what="$1"; shift
  if "$@"; then printf '  ok   %s\n' "$what"; else printf '  FAIL %s\n' "$what"; FAILS=$((FAILS + 1)); fi
}
cleanup() {
  say "Aufräumen"
  [ -f "$DIR/compose.yaml" ] && (cd "$DIR" && docker compose -p "$NAME" down >/dev/null 2>&1 || true)
  docker rm -f "$REG" >/dev/null 2>&1 || true
  for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done
  echo "  Volumes bleiben: docker volume rm ${NAME}_data ${NAME}_models ${NAME}_state"
}
for c in docker curl python3; do command -v "$c" >/dev/null || { echo "$c fehlt" >&2; exit 2; }; done
# Ohne root ist der echte Rückweg nicht prüfbar: Die Hilfe verlinkt die Anforderung des Panels (ln -P), und
# fs.protected_hardlinks verbietet einem normalen Benutzer den Hardlink auf eine Datei von uid nuorb; control/request
# gehört nuorb und ist vom Rechner aus nicht beschreibbar. In Produktion läuft die Hilfe als root. Kein Ersatzweg
# (früher: Anforderung vom Rechner geschrieben, dann war der Weg „Panel schreibt als nuorb“ nicht geprüft).
# Exit 96 = nicht prüfbar (kein FAIL), vor jeder Installation. Logik ohne root: Unit-Suite test_update_helper.
if [ "$(id -u)" != 0 ]; then
  echo "NICHT PRÜFBAR ohne root (sudo): Rückweg der Update-Hilfe braucht root (fs.protected_hardlinks, control/request" \
       "gehört nuorb). Aufruf: sudo GOOD_IMAGE=$GOOD_IMAGE bash docker/tools/rollback-e2e.sh" >&2
  exit 96
fi
trap cleanup EXIT
mkdir -p "$W" "$DIR/control/request" "$DIR/control/status" "$SRV"

port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }
RP=$(port); HP=$(port)
BASE="http://127.0.0.1:$HP"
IMG="127.0.0.1:$RP/nuorb"

say "Registry auf 127.0.0.1:$RP, Images 9.9.8 (gut) und 9.9.9 (nie gesund)"
docker run -d --name "$REG" -p "127.0.0.1:$RP:5000" registry:2 >/dev/null
for _ in $(seq 1 30); do curl -fs "http://127.0.0.1:$RP/v2/" >/dev/null && break; sleep 1; done
docker image inspect "$GOOD_IMAGE" >/dev/null 2>&1 || docker pull -q "$GOOD_IMAGE" >/dev/null   # lokales Image (z. B. nuorb:v078-test) geht auch
docker tag "$GOOD_IMAGE" "$IMG:9.9.8"
printf 'FROM %s\nHEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=1 CMD ["false"]\n' "$GOOD_IMAGE" \
  | docker build -q -t "$IMG:9.9.9" - >/dev/null
docker push -q "$IMG:9.9.8" >/dev/null
docker push -q "$IMG:9.9.9" >/dev/null
digest_of() {   # digest_of TAG: Index-Digest in der Test-Registry (so legt install.sh ihn nach dem Pull fest, pin_image)
  docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$IMG:$1" | sed -n "s#^$IMG@##p" | head -1
}
DIG_998=$(digest_of 9.9.8); DIG_999=$(digest_of 9.9.9)
case "$DIG_998 $DIG_999" in sha256:*" "sha256:*) ;; *) echo "kein Digest aus der Test-Registry ($DIG_998 $DIG_999)" >&2; exit 1 ;; esac

say "Nachgebaute Releases und Attestierungen unter $BASE"
release() {   # release TAG IMAGE-DIGEST
  local d="$SRV/download/$1"
  mkdir -p "$d"
  sed "s/^NUORB_RELEASE=\"\"$/NUORB_RELEASE=\"$1\"/" "$HERE/install.sh" > "$d/install.sh"
  sed "s#image: \${NUORB_REGISTRY:-ghcr.io/anarki-lnx}/nuorb:#image: $IMG:#" "$HERE/compose.yaml" > "$d/compose.yaml"
  if [ -f "$HERE/.env.example" ]; then cp "$HERE/.env.example" "$d/env.example"; else : > "$d/env.example"; fi
  cp "$HERE/README.md" "$d/README.md"; cp "$HERE/nuorb-update-run" "$d/"
  (cd "$d" && sha256sum install.sh compose.yaml env.example README.md nuorb-update-run > SHA256SUMS)
  # nachgebaute Attestierungen (nicht signiert, darum unten NUORB_REQUIRE_ATTESTATION=0): SHA256SUMS und Image-Digest
  python3 - "$d/SHA256SUMS" "$SRV" "$2" <<'PY'
import base64, hashlib, json, os, sys
p = os.path.join(sys.argv[2], "repos", "Anarki-LNX", "nuorb", "attestations")
os.makedirs(p, exist_ok=True)
def att(name, h):
    stmt = {"_type": "https://in-toto.io/Statement/v1", "subject": [{"name": name, "digest": {"sha256": h}}]}
    b = {"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
         "dsseEnvelope": {"payload": base64.b64encode(json.dumps(stmt).encode()).decode(), "signatures": []}}
    open(os.path.join(p, "sha256:" + h), "w").write(json.dumps({"attestations": [{"repository_id": 1470388425, "bundle": b}]}))
att("SHA256SUMS", hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())
att("ghcr.io/anarki-lnx/nuorb", sys.argv[3].split(":", 1)[1])
PY
}
release v9.9.8 "$DIG_998"
release v9.9.9 "$DIG_999"
grep -q "image: $IMG:" "$SRV/download/v9.9.8/compose.yaml" || { echo "compose.yaml: Image-Zeile nicht ersetzt" >&2; exit 1; }
python3 -m http.server -b 127.0.0.1 -d "$SRV" "$HP" >/dev/null 2>&1 & PIDS+=("$!")
for _ in $(seq 1 30); do curl -fs "$BASE/download/v9.9.8/SHA256SUMS" >/dev/null && break; sleep 1; done

# Ohne echte GitHub-CLI: Die Attestierungen des Testservers sind nur nachgebaut (nicht signiert). Ab v0.7.8 (A5) lehnen
# Hilfe und install.sh --yes ohne gh ab, darum hier ausdrücklich das Opt-out (nur in diesem lokalen Test).
export NUORB_DL_BASE="$BASE" NUORB_API_BASE="$BASE" NUORB_GH=/nicht/vorhanden/gh NUORB_REQUIRE_ATTESTATION=0 TMPDIR="$W"

say "Installation v9.9.8 nach $DIR"
bash "$SRV/download/v9.9.8/install.sh" --dir "$DIR" --name "$NAME" --release v9.9.8 --yes --no-firewall \
  --no-panel-update --llm none --bind 127.0.0.1 --ports 18443,18444 > "$W/install-1.log" 2>&1 \
  || { tail -30 "$W/install-1.log"; exit 1; }
health() { docker inspect "$NAME" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null; }
check "v9.9.8 läuft gesund" test "$(health)" = healthy
MARKE="rb-$(head -c 8 /dev/urandom | od -An -tx1 | tr -d ' \n')"
docker exec "$NAME" sh -c "echo $MARKE > /opt/data/rollback-marke && echo $MARKE > /opt/nuorb-state/rollback-marke"

REQ='{"action":"update","release":"v9.9.9","id":"'"$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"'"}'
say "Anforderung wie aus dem Admin-Panel (als nuorb im Container)"
docker exec -u nuorb "$NAME" sh -c "printf '%s\n' '$REQ' > /opt/nuorb/control/request/request.json"

say "Update-Hilfe (dauert, install.sh wartet bis zu 5 Minuten auf v9.9.9)"
NUORB_UPDATE_HEALTH_WAIT=60 bash "$HERE/nuorb-update-run" --dir "$DIR" --name "$NAME" > "$W/helper.out" 2>&1 &
HELPER=$!; PIDS+=("$HELPER")
# Unter v9.9.9 (läuft, wird nie gesund) beide Marken ändern: Der Rückweg muss beide auf den Stand der Sicherung bringen
GEAENDERT=0
while kill -0 "$HELPER" 2>/dev/null; do
  # Referenz im Container: TAG oder TAG@DIGEST (je nachdem, wie Compose sie weitergibt), entscheidend ist das Tag 9.9.9
  if [ "$GEAENDERT" = 0 ] && [[ "$(docker inspect "$NAME" --format '{{.State.Running}} {{.Config.Image}}' 2>/dev/null)" == "true $IMG:9.9.9"* ]] \
     && docker exec "$NAME" sh -c 'echo nach-update > /opt/data/rollback-marke && echo nach-update > /opt/nuorb-state/rollback-marke' 2>/dev/null; then
    GEAENDERT=1
  fi
  sleep 2
done
wait "$HELPER" || true

st=$(cat "$DIR/control/status/status.json" 2>/dev/null || echo '{}')
echo "  status.json: $st"
check "Status rolled_back" grep -q '"state":"rolled_back"' <<<"$st"
check "Herkunft geprüft (checksum+listed)" grep -q '"verified":"checksum+listed"' <<<"$st"
check ".env wieder auf 9.9.8" grep -q '^NUORB_VERSION=9.9.8$' "$DIR/.env"
for _ in $(seq 1 60); do [ "$(health)" = healthy ] && break; sleep 5; done
check "Container nach dem Rückweg gesund" test "$(health)" = healthy
check "Container läuft auf dem alten Image" test "$(docker inspect "$NAME" --format '{{.Config.Image}}' | sed 's/@.*//')" = "$IMG:9.9.8"
check "Container läuft auf genau dem Digest von 9.9.8" test "$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' \
  "$(docker inspect "$NAME" --format '{{.Image}}')" | grep -c "^$IMG@$DIG_998$")" = 1
check ".env mit dem Digest von 9.9.8" grep -qx "NUORB_IMAGE_DIGEST=@$DIG_998" "$DIR/.env"
check "Marken unter v9.9.9 geändert (Rückweg hat etwas zurückzunehmen)" test "$GEAENDERT" = 1
check "Marke im Daten-Volume wie vor dem Update" docker exec "$NAME" grep -qx "$MARKE" /opt/data/rollback-marke
check "Marke im Zustands-Volume wie vor dem Update" docker exec "$NAME" grep -qx "$MARKE" /opt/nuorb-state/rollback-marke
B=$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | sort | tail -1)
check "Sicherung enthält data.tar.gz und state.tar.gz" test -s "$B/data.tar.gz" -a -s "$B/state.tar.gz"
check "beide Marken aus derselben Sicherung (gleicher Wert in beiden Archiven)" \
  test "$(tar xzOf "$B/data.tar.gz" ./rollback-marke 2>/dev/null)" = "$MARKE" -a "$(tar xzOf "$B/state.tar.gz" ./rollback-marke 2>/dev/null)" = "$MARKE"
check "genau eine Sicherung" test "$(find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d | wc -l)" = 1
check "update.log in control/status (kein Symlink)" test -f "$DIR/control/status/update.log" -a ! -L "$DIR/control/status/update.log"
check "update.log nennt den Rückweg" grep -q "rolled back" "$DIR/control/status/update.log"
check "Zustand der Hilfe privat (.update-helper, 0700)" test "$(stat -c %a "$DIR/.update-helper")" = 700
check "kein Zustand mehr in control/status" test ! -e "$DIR/control/status/last-id" -a ! -e "$DIR/control/status/.lock"

if [ "$FAILS" = 0 ]; then say "Rollback-Test bestanden"; else say "$FAILS Prüfung(en) gescheitert, Protokolle in $W"; exit 1; fi
