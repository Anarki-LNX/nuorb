# shellcheck shell=bash
# Eigene Volumes je Lauf für ci-e2e.sh und die Migrationstests (Review 3d Z2). Nur zum Einbinden (source).
#
# Die Skripte legen ihre Volumes selbst an (Label mit Laufkennung), in Compose sind sie external: Compose löscht sie nie,
# auch nicht mit „down -v“. Gelöscht wird nur, was dieser Lauf angelegt hat und dessen Label noch stimmt. Gibt es einen
# Namen vorher schon oder antwortet Docker nicht, bricht das Skript ab, bevor es etwas ändert oder den trap setzt.
CV_LABEL=io.nuorb.e2e.lauf
CV_OWN=()      # von diesem Lauf angelegt

cv_lauf() { python3 -c 'import secrets; print(secrets.token_hex(4))'; }

# cv_frei PROJEKT CONTAINER VOLUME…: 0, wenn es nichts davon gibt (auch keinen gestoppten Container)
cv_frei() {
  local project=$1 container=$2 vols names projects v
  shift 2
  vols=$(docker volume ls --format '{{.Name}}') && names=$(docker ps -a --format '{{.Names}}') \
    && projects=$(docker ps -a --format '{{.Label "com.docker.compose.project"}}') \
    || { echo "ABBRUCH: Docker antwortet nicht, nichts geändert" >&2; return 1; }
  if grep -qxF -- "$container" <<< "$names"; then
    echo "ABBRUCH: Container $container gibt es schon, nichts geändert" >&2; return 1
  fi
  if grep -qxF -- "$project" <<< "$projects"; then
    echo "ABBRUCH: Compose-Projekt $project gibt es schon, nichts geändert" >&2; return 1
  fi
  for v in "$@"; do
    if grep -qxF -- "$v" <<< "$vols"; then
      echo "ABBRUCH: Volume $v gibt es schon, nichts geändert" >&2; return 1
    fi
  done
}

# cv_ports PORT…: 0, wenn auf 127.0.0.1 nichts lauscht. Sonst spräche der Test mit einem fremden Container.
cv_ports() {
  python3 -I -c '
import socket, sys
for p in map(int, sys.argv[1:]):
    with socket.socket() as s:
        s.settimeout(3)
        if s.connect_ex(("127.0.0.1", p)) == 0:
            sys.exit(f"ABBRUCH: Port {p} ist belegt, nichts geändert")' "$@"
}

cv_label() { docker volume inspect -f "{{index .Labels \"$CV_LABEL\"}}" "$1" 2>/dev/null; }

# cv_anlegen LAUF VOLUME…: „docker volume create“ meldet bei vorhandenen Volumes auch Erfolg, darum zählt das Label
cv_anlegen() {
  local run=$1 v
  shift
  for v in "$@"; do
    if ! docker volume create --label "$CV_LABEL=$run" "$v" >/dev/null || [ "$(cv_label "$v")" != "$run" ]; then
      echo "ABBRUCH: Volume $v nicht neu angelegt, es wird nicht benutzt und nicht gelöscht" >&2; return 1
    fi
    CV_OWN+=("$v")
  done
}

# cv_loeschen LAUF: nur die eigenen Volumes
cv_loeschen() {
  local v rc=0
  for v in ${CV_OWN[@]+"${CV_OWN[@]}"}; do
    if [ "$(cv_label "$v")" != "$1" ]; then
      echo "Volume $v bleibt: Label dieses Laufs fehlt" >&2; rc=1
    else docker volume rm "$v" >/dev/null || rc=1; fi
  done
  return "$rc"
}

# cv_nur VOLUME… < Ausgabe von „docker compose config --format json“: 0, wenn jedes Volume external und in der Liste ist
cv_nur() {
  python3 -I -c '
import json, sys
try:
    vols = json.load(sys.stdin)["volumes"]
    bad = sorted(str(v.get("name")) for v in vols.values() if v.get("external") is not True or v.get("name") not in sys.argv[1:])
    ok = bool(vols)
except (ValueError, KeyError, TypeError, AttributeError):
    bad, ok = ["nicht lesbar"], False
if bad or not ok:
    sys.exit("ABBRUCH: Compose nutzte andere Volumes als die dieses Laufs: " + ", ".join(bad))' "$@"
}
