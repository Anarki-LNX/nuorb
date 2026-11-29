#!/usr/bin/env bash
# NuOrb v0.7.8 · Laufzeitprüfung Sicherung, Wiederherstellung, vollständiges Löschen (Review A4). NUR mit einer
# eigenen Testinstanz: Name und Volume-Präfix nuorbbk*, Ports 29543/29544 auf 127.0.0.1, Ordner docker/.work/v078/bk/.
# Die echte Installation (nuorb, nuorb_*) und andere Testinstanzen (nuorb-test_*) werden nie angefasst; das Skript
# bricht ab, bevor es einen Namen ohne Testpräfix benutzen würde, und prüft am Ende, dass alles andere unverändert ist.
#
# Aufruf (auf dem Rechner mit Docker, ohne sudo, aus dem Projektordner):
#   IMG=nuorb:v078-test nice -n 19 ionice -c3 bash docker/tools/backup-e2e.sh
# Variablen: IMG (lokales Image, Pflicht vorhanden, wird nie geladen), NAME (Standard nuorbbk, muss mit nuorbbk
# beginnen), PORTS (Standard 29543,29544), ENV_EXAMPLE (Standard docker/.env.example, sonst github/docker/.env.example).
# Exit: Zahl der Fehler (0 = bestanden), 99 = Abbruch vor oder während des Aufbaus.
#
# Ablauf: 1. Installation mit lokalem Image (install.sh --source --image)  2. Einrichtung: Setup-Code, Passwort, Marke
# im Daten- und im Zustands-Volume  3. Sicherung (install.sh erneut = Update/Reparatur) und Inhalt prüfen
# 4. Daten ändern (Marken, auth.json weg)  5. install.sh --rollback: Marken und Passwort zurück, Zeitpunkt gleich
# 6. --uninstall --delete-data --delete-backups --yes: data und state weg, Modelle bleiben (nur nach eigener Option)
# 7. Neuinstallation im selben Ordner meldet nichts Altes, neuer Setup-Code  8. --uninstall mit allen Löschoptionen:
# kein Volume nuorbbk_* bleibt  9. Fremde Container und Volumes unverändert.
# Ohne Internet im Container laden die Sprachmodelle nicht, das stört den Test nicht (Gesundheit hängt nicht daran).
set -uo pipefail

HERE="$(cd -P -- "$(dirname -- "$0")/.." && pwd -P)"           # docker/ (der geprüfte Stand)
INSTALL="$HERE/install.sh"
IMG="${IMG:-nuorb:v078-test}"
NAME="${NAME:-nuorbbk}"
PORTS="${PORTS:-29543,29544}"
UIP="${PORTS%%,*}"; ADP="${PORTS##*,}"
ADM="https://127.0.0.1:$ADP"
W="$HERE/.work/v078/bk"
DIR="$W/inst"
FAILS=0

say() { printf '== %s\n' "$*"; }
ok()  { printf '  ok     %s\n' "$1"; }
bad() { printf '  FEHLER %s\n' "$1"; FAILS=$((FAILS + 1)); }
die() { printf '  ABBRUCH %s\n' "$*" >&2; exit 99; }
check() { local what="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$what"; else bad "$what"; fi; }
deny()  { local what="$1"; shift; if "$@" >/dev/null 2>&1; then bad "$what"; else ok "$what"; fi; }

# ------------------------------------------------------------------ Schutz: nur die Testinstanz
case "$NAME" in nuorbbk|nuorbbk[a-z0-9_-]*) ;; *) die "NAME muss mit nuorbbk beginnen (ist: $NAME)" ;; esac
case "$NAME" in *[!a-z0-9_-]*) die "NAME: a-z 0-9 _ -" ;; esac
case "$UIP$ADP" in *[!0-9]*|"") die "PORTS=UI,ADMIN" ;; esac
for p in "$UIP" "$ADP"; do case "$p" in 8443|8444|19443|19444|18443|18444) die "Port $p gehört einer anderen Instanz" ;; esac; done
[ "$UIP" != "$ADP" ] || die "PORTS: zwei verschiedene"
case "$DIR" in "$HERE"/.work/v078/bk/*) ;; *) die "Ordner $DIR nicht unter docker/.work/v078/bk/" ;; esac
[ "$(id -u)" != 0 ] || die "nicht als root starten"
for c in docker curl python3 gzip tar ss; do command -v "$c" >/dev/null || die "$c fehlt"; done
docker image inspect "$IMG" >/dev/null 2>&1 || die "Image $IMG fehlt (wird nicht geladen)"
mine() { case "$1" in "$NAME"|"$NAME"_*) return 0 ;; *) return 1 ;; esac; }
dx() { docker exec -u "${U:-root}" "$NAME" sh -c "$1"; }   # nur im Testcontainer
inst() {   # inst LOG ARGS...: install.sh der Testinstanz (Name, Ordner, Ports, lokales Image immer gesetzt)
  local log="$1"; shift
  TMPDIR="$W" NUORB_NO_BOOTSTRAP=1 bash "$INSTALL" --dir "$DIR" --name "$NAME" "$@" > "$W/$log" 2>&1
}
inst_up() { inst "$1" --source "$SRC" --image "$IMG" --ports "$PORTS" --bind 127.0.0.1 --ip 127.0.0.1 --lang de \
                 --llm none --yes --no-firewall --no-panel-update; }
health() { docker inspect "$NAME" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null; }
wait_healthy() { local _; for _ in $(seq 1 90); do [ "$(health)" = healthy ] && return 0; sleep 2; done; return 1; }
my_vols() { docker volume ls -q --filter "name=^${NAME}_" | sort; }
foreign() {   # alles, was nicht zur Testinstanz gehört: Volumes mit Anlegezeit, Container mit Id und Startzeit
  docker volume ls -q | while IFS= read -r v; do mine "$v" || docker volume inspect -f '{{.Name}} {{.CreatedAt}}' "$v"; done
  docker ps -aq | while IFS= read -r c; do
    n=$(docker inspect -f '{{.Name}}' "$c" 2>/dev/null); n="${n#/}"
    mine "$n" || docker inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}}' "$c"
  done
}
post() {   # post PFAD JSONDATEI -> HTTP-Code (Antwort in $W/resp); Passwort nie in der Prozessliste
  curl -sk -m 20 -o "$W/resp" -w '%{http_code}' -H 'Content-Type: application/json' -H "Origin: $ADM" -H 'X-NuOrb: 1' \
    --data-binary "@$2" "$ADM$1"
}
backups() { find "$DIR/backups" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort; }
cleanup() {   # Container der Testinstanz stoppen (down ohne -v, Projektregel); Test-Volumes nennen, falls welche bleiben
  [ -f "$DIR/compose.yaml" ] && (cd "$DIR" && docker compose down >/dev/null 2>&1 || true)
  rm -f "$W/payload.json" "$W/resp"
  local left; left=$(my_vols | tr '\n' ' ')
  [ -z "$left" ] || echo "  Test-Volumes bleiben: docker volume rm $left"
}

# ------------------------------------------------------------------ Aufbau
docker inspect "$NAME" >/dev/null 2>&1 && die "Container $NAME existiert schon (alter Lauf?): cd $DIR && docker compose down"
[ -z "$(my_vols)" ] || die "Volumes ${NAME}_* existieren schon (alter Lauf?): docker volume rm $(my_vols | tr '\n' ' ')"
for p in "$UIP" "$ADP"; do [ -z "$(ss -ltnH "sport = :$p" 2>/dev/null)" ] || die "Port $p belegt"; done
rm -rf -- "$W"; mkdir -p "$W"; chmod 700 "$W"
trap cleanup EXIT
umask 077
SRC="$W/src"; mkdir -p "$SRC"
cp "$HERE/compose.yaml" "$HERE/README.md" "$HERE/nuorb-update-run" "$SRC/"
EX="${ENV_EXAMPLE:-}"
[ -n "$EX" ] || for EX in "$HERE/.env.example" "$HERE/../github/docker/.env.example" ""; do [ -f "$EX" ] && break; done
[ -n "$EX" ] && [ -f "$EX" ] || die ".env.example nicht gefunden (ENV_EXAMPLE=… setzen)"
cp "$EX" "$SRC/.env.example"
FOREIGN0=$(foreign)
PW=$(python3 -c 'import secrets; print("Bk-" + secrets.token_urlsafe(18))')

say "1. Installation $NAME mit $IMG nach $DIR"
inst_up install-1.log || { tail -30 "$W/install-1.log"; die "install.sh (Installation) gescheitert"; }
check "Override benennt alle Volumes um" grep -q "name: ${NAME}_state" "$DIR/compose.override.yaml"
check "Override mit lokalem Image" grep -q "image: $IMG" "$DIR/compose.override.yaml"
deny  "Erstinstallation meldet keine alten Daten" grep -Eq "früheren NuOrb-Installation|earlier NuOrb installation" "$W/install-1.log"
wait_healthy || die "Container $NAME wird nicht gesund"
ok "Container gesund"
check "Volumes data und state angelegt" test "$(my_vols | grep -cE "^${NAME}_(data|state)$")" = 2

say "2. Einrichtung: Setup-Code, Passwort, Marken"
CODE=$(dx 'cat /opt/nuorb-state/nuorb/admin/setup-code.txt' 2>/dev/null | tr -d '[:space:]')
[ -n "$CODE" ] || die "kein Setup-Code"
python3 -c 'import json,sys; print(json.dumps({"code": sys.argv[1], "password": sys.argv[2]}))' "$CODE" "$PW" > "$W/payload.json"
check "Passwort mit Setup-Code gesetzt" test "$(post /api/auth/setup "$W/payload.json")" = 200
rm -f "$W/payload.json"
check "auth.json im Zustands-Volume" dx 'test -s /opt/nuorb-state/nuorb/admin/auth.json'
dx 'echo alt > /opt/data/bk-marke && echo alt > /opt/nuorb-state/bk-marke && chmod 600 /opt/data/bk-marke /opt/nuorb-state/bk-marke' \
  || die "Marken nicht geschrieben"
AUTH0=$(dx 'sha256sum /opt/nuorb-state/nuorb/admin/auth.json' | cut -d' ' -f1)

say "3. Sicherung (install.sh erneut: Update/Reparatur)"
inst_up install-2.log || { tail -30 "$W/install-2.log"; die "install.sh (Sicherung) gescheitert"; }
mapfile -t BK < <(backups)
check "genau eine Sicherung" test "${#BK[@]}" = 1
B="${BK[0]:-/nonexistent}"
for f in .env compose.yaml compose.override.yaml data.tar.gz state.tar.gz; do check "Sicherung enthält $f" test -s "$B/$f"; done
check "Sicherung nur für den Besitzer (0700)" test "$(stat -c %a "$B")" = 700
check "data.tar.gz unbeschädigt" gzip -t "$B/data.tar.gz"
check "state.tar.gz unbeschädigt" gzip -t "$B/state.tar.gz"
check "Marke im Daten-Archiv" sh -c "tar xzOf '$B/data.tar.gz' ./bk-marke | grep -cx alt" >/dev/null
check "Marke im Zustands-Archiv" sh -c "tar xzOf '$B/state.tar.gz' ./bk-marke | grep -cx alt" >/dev/null
check "auth.json im Zustands-Archiv" sh -c "tar tzf '$B/state.tar.gz' | grep -cx './nuorb/admin/auth.json'" >/dev/null
check "update.log nennt beide Volumes" grep -q "volumes: data state" "$DIR/update.log"
wait_healthy && ok "nach der Sicherung wieder gesund" || bad "nach der Sicherung wieder gesund"

say "4. Daten ändern"
dx 'echo neu > /opt/data/bk-marke && echo neu > /opt/nuorb-state/bk-marke && touch /opt/data/bk-danach /opt/nuorb-state/bk-danach && rm -f /opt/nuorb-state/nuorb/admin/auth.json' \
  || die "Daten nicht geändert"
check "Änderung sichtbar" dx 'grep -qx neu /opt/data/bk-marke && test ! -e /opt/nuorb-state/nuorb/admin/auth.json'

say "5. Wiederherstellung (install.sh --rollback --yes)"
inst rollback.log --rollback --yes || { tail -30 "$W/rollback.log"; bad "install.sh --rollback"; }
check "Daten wiederhergestellt gemeldet" grep -Eq "Daten wiederhergestellt|Data restored" "$W/rollback.log"
check "Zustand wiederhergestellt gemeldet" grep -Eq "Zustand wiederhergestellt|State restored" "$W/rollback.log"
deny  "Zustand nicht nur beiseitegelegt" grep -Eq "beiseitegelegt|set aside" "$W/rollback.log"
wait_healthy && ok "nach der Rückkehr gesund" || bad "nach der Rückkehr gesund"
check "Marke im Daten-Volume zurück" dx 'grep -qx alt /opt/data/bk-marke'
check "Marke im Zustands-Volume zurück" dx 'grep -qx alt /opt/nuorb-state/bk-marke'
check "Datei von nach der Sicherung weg (Daten)" dx 'test ! -e /opt/data/bk-danach'
check "Datei von nach der Sicherung weg (Zustand)" dx 'test ! -e /opt/nuorb-state/bk-danach'
check "auth.json wie zur Sicherung" test "$(dx 'sha256sum /opt/nuorb-state/nuorb/admin/auth.json' 2>/dev/null | cut -d' ' -f1)" = "$AUTH0"
python3 -c 'import json,sys; print(json.dumps({"password": sys.argv[1]}))' "$PW" > "$W/payload.json"
check "Anmeldung mit dem Passwort von vorher" test "$(post /api/auth/login "$W/payload.json")" = 200
rm -f "$W/payload.json"
check "Sicherung nach der Rückkehr noch da" test -d "$B"

say "6. Alle Daten löschen, nicht-interaktiv (--uninstall --delete-data --delete-backups --yes)"
inst uninstall-1.log --uninstall --delete-data --delete-backups --yes || { tail -30 "$W/uninstall-1.log"; bad "install.sh --uninstall"; }
deny  "Container weg" docker inspect "$NAME"
deny  "Volume ${NAME}_data weg" docker volume inspect "${NAME}_data"
deny  "Volume ${NAME}_state weg" docker volume inspect "${NAME}_state"
check "Modelle bleiben ohne --delete-models" docker volume inspect "${NAME}_models"
for f in .env control .update-helper certs backups; do deny "$f im Ordner weg" test -e "$DIR/$f"; done
check "Ordner bleibt ohne Rückfrage (--yes)" test -f "$DIR/compose.yaml"

say "7. Neuinstallation im selben Ordner"
inst_up install-3.log || { tail -30 "$W/install-3.log"; die "install.sh (Neuinstallation) gescheitert"; }
deny  "meldet keine alten Daten" grep -Eq "früheren NuOrb-Installation|earlier NuOrb installation" "$W/install-3.log"
deny  "keine Sicherung (Erstinstallation)" test -d "$DIR/backups"
wait_healthy && ok "gesund" || bad "gesund"
check "neuer Setup-Code (nicht eingerichtet)" dx 'test -s /opt/nuorb-state/nuorb/admin/setup-code.txt'
check "kein altes Passwort" dx 'test ! -e /opt/nuorb-state/nuorb/admin/auth.json'
check "keine alte Marke (Daten)" dx 'test ! -e /opt/data/bk-marke'
check "keine alte Marke (Zustand)" dx 'test ! -e /opt/nuorb-state/bk-marke'

say "8. Alles löschen mit Modellen (--delete-data --delete-models --delete-backups --yes)"
inst uninstall-2.log --uninstall --delete-data --delete-models --delete-backups --yes || { tail -30 "$W/uninstall-2.log"; bad "install.sh --uninstall (alles)"; }
check "kein Volume ${NAME}_* bleibt" test -z "$(my_vols)"
deny  "Container weg" docker inspect "$NAME"

say "9. Andere Installationen unberührt"
FOREIGN1=$(foreign)
if [ "$FOREIGN0" = "$FOREIGN1" ]; then ok "fremde Container und Volumes unverändert"
else bad "fremde Container oder Volumes verändert"; diff <(printf '%s\n' "$FOREIGN0") <(printf '%s\n' "$FOREIGN1") | sed 's/^/    /'; fi

echo
if [ "$FAILS" = 0 ]; then echo "Sicherungstest bestanden (Protokolle: $W)"; else echo "$FAILS Fehler (Protokolle: $W)"; fi
exit "$FAILS"
