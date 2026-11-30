# shellcheck shell=bash
# Gemeinsamer Rahmen und strenge Prüfungen für sec-e2e-files.sh, sec-e2e-policy.sh und sandbox-e2e.sh (Review Welle 3
# W14, Welle 3b X9). Nur zum Einbinden. Das Skript definiert vorher ok und fail (fail zählt FAILS hoch), danach setzt
# e2e_begin den geprüften Containernamen C, die Laufkennung E2E_RUN und EINEN trap für EXIT, INT, TERM und HUP.
#
# Exit-Codes aller drei Skripte:
#   0       alles geprüft und bestanden, Ausgangszustand wiederhergestellt
#   1..95   Zahl der FAIL (höchstens 95), auch wenn die Rücknahme unvollständig war
#   96      UNVOLLSTÄNDIG: kein FAIL, aber Sicherheitsabschnitte übersprungen. Das ist kein Nachweis
#   97      Ausgangszustand unbekannt oder anderer Lauf aktiv, abgebrochen und Eigenes zurückgenommen
#   98, 99  kein Testcontainer bzw. Container nicht gefunden, nichts geändert
#   129, 130, 143  durch HUP, INT oder TERM beendet, nach der Rücknahme
#
# Grundsatz: Eine Sperre ist nur nachgewiesen, wenn die Probe im Container lief, der Pfad existiert und der Kern den
# Zugriff mit EACCES, EPERM oder EROFS ablehnt. Ein gescheitertes docker exec, ein fehlender Pfad, ein unbekannter
# Benutzer oder ein anderer Fehler ist FAIL und nie ein stilles OK.
# shellcheck disable=SC2154  # FAILS setzt das einbindende Skript

E2E_PY=/opt/nuorb/venv/bin/python
E2E_DIR=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
E2E_START="" E2E_RUN="" E2E_CLOSED=0 SKIPS=0 E2E_SKIPPED="" E2E_DONE=0 E2E_SCRIPT=""
trap e2e_exit EXIT   # schon ab hier: Exit 0 gibt es nur über e2e_finish, auch wenn das Skript abgeschnitten ist

# e2e_begin CONTAINER SKRIPT: Ziel prüfen, andere Läufe ablehnen, sichere Reste aufräumen. Setzt C und E2E_RUN.
e2e_begin() {
  local rc
  E2E_SCRIPT=$2
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  E2E_START=$(python3 "$E2E_DIR/e2e_host.py" start "$1" "$2" "$$"); rc=$?
  [ "$rc" = 0 ] || { E2E_START=""; echo "ABBRUCH vor dem ersten Eingriff (Exit $rc)"; exit "$rc"; }
  E2E_RUN=${E2E_START%% *}
  C=${E2E_START#* }
}

# e2e_close: alles zurücknehmen und das Protokoll schließen, genau einmal. Signale sind dabei aus.
e2e_close() {
  local rc
  trap '' INT TERM HUP
  [ "$E2E_CLOSED" = 0 ] && [ -n "$E2E_START" ] || return 0
  E2E_CLOSED=1
  sleep 1   # ein abgebrochenes docker exec läuft im Container noch kurz weiter
  python3 "$E2E_DIR/e2e_host.py" ende "${E2E_START#* }" "${E2E_START%% *}"; rc=$?
  if [ "$rc" = 0 ]; then ok "Ausgangszustand wiederhergestellt"
  else fail "Rücknahme unvollständig: nichts Fremdes überschrieben, die Sicherungen liegen noch (siehe KONFLIKT oben)"; fi
  return "$rc"
}

e2e_exit() {   # trap EXIT: auch nach INT, TERM, HUP und „exit“ mitten im Skript
  local rc=$?
  trap '' INT TERM HUP   # die Rücknahme wird nicht unterbrochen
  trap - EXIT
  if [ "$E2E_CLOSED" = 0 ] && [ -n "$E2E_START" ]; then
    echo "ABBRUCH (Exit $rc), Rücknahme läuft. Danach den Testcontainer neu starten, damit alle Dienste den alten Stand laden"
  fi
  if ! e2e_close && [ "$rc" = 0 ]; then rc=1; fi
  if [ "$rc" = 0 ] && [ "$E2E_DONE" != 1 ]; then
    echo "FAIL ohne Ergebnis beendet (Skript abgeschnitten oder e2e_finish fehlt), das ist kein Nachweis" >&2
    rc=1
  fi
  exit "$rc"
}

# e2e_finish: letzter Befehl des Skripts. Nur ohne FAIL und ohne SKIP gibt es „ALLES OK“. Die letzte Zeile ist für
# ci-ergebnis.sh: Ohne sie zählt auch Exit 0 nicht (ein Skript, das schon vor dem Einbinden dieser Datei abbricht, hat
# keinen trap).
e2e_finish() {
  local rc=0
  e2e_close
  echo
  if [ "$FAILS" != 0 ]; then
    echo "ERGEBNIS: $FAILS Prüfung(en) fehlgeschlagen, $SKIPS nicht geprüft."
    rc=$FAILS
    [ "$rc" -le 95 ] || rc=95
  elif [ "$SKIPS" != 0 ]; then
    echo "ERGEBNIS: UNVOLLSTÄNDIG. Keine Fehler, aber $SKIPS Prüfung(en) oder Abschnitte nicht ausgeführt (SKIP). Kein Nachweis."
    rc=96
  else echo "ERGEBNIS: ALLES OK. Alle Prüfungen ausgeführt und bestanden."; fi
  E2E_DONE=1
  echo "E2E-ERGEBNIS ${E2E_SCRIPT:--} $rc skip=${E2E_SKIPPED:--}"
  exit "$rc"
}

# e2e_g BEFEHL ARGUMENTE: Befehl von e2e_guard.py für diesen Lauf -> Antwort (letzte Zeile, leer = lief nicht)
e2e_g() {
  local cmd=$1; shift
  docker exec -i -u root "$C" "$E2E_PY" -I - "$cmd" "$E2E_RUN" "$@" < "$E2E_DIR/e2e_guard.py" 2>/dev/null | tail -n 1
}

# e2e_need BEFEHL ARGUMENTE: muss OK ergeben, sonst Abbruch (Exit 97), bevor der zugehörige Eingriff passiert
e2e_need() {
  local r; r=$(e2e_g "$@")
  [ "$r" = OK ] && return 0
  fail "Sicherung nicht möglich ($1 ${2:-}): ${r:-Befehl lief nicht}. Abbruch vor diesem Eingriff"
  exit 97
}

# e2e_merken offen|zu ID…: Stand nach einem Schritt übernehmen. Fremde Änderung: FAIL, sie wird nie überschrieben
e2e_merken() {
  local r; r=$(e2e_g merken "$@")
  [ "$r" = OK ] || fail "Datei(en) nebenbei geändert, sie bleiben so: ${r:-Prüfung lief nicht}"
}

# e2e_trap_link ID PFAD ZIEL [NACHFOLGER-JSON]: Falle stellen (Symlink von hermes), das Original bleibt daneben liegen
e2e_trap_link() {
  local r; r=$(e2e_g falle "$1" "$2" "$3" hermes "${4:-{\}}")
  case "$r" in
    OK) ;;
    # Nur lesend eingehängt (z. B. /opt/models im Overlay): Hier kann auch hermes keine Falle stellen. Das gilt nur mit
    # demselben strengen Nachweis wie jede andere Sperre, sonst FAIL.
    NURLESEND) denied "Falle $2 nicht möglich, hermes kann dort nichts anlegen (nur lesend)" hermes create "${2%/*}" ;;
    OHNE) skip_coding "falle-$1" "Falle $2 entfällt, weil der Ordner fehlt" ;;
    *) fail "Falle $2 nicht sicher möglich: ${r:-Befehl lief nicht}. Abbruch"; exit 97 ;;
  esac
}

# e2e_do BENUTZER PYTHON BEFEHL…: Eingriff aus e2e_eingriff.py -> OK oder FEHLER … (leer = lief nicht)
e2e_do() {
  local u=$1 py=$2; shift 2
  docker exec -i -u "$u" "$C" "$py" -I - "$@" < "$E2E_DIR/e2e_eingriff.py" 2>/dev/null | tail -n 1
}

# e2e_w1 BENUTZER BEFEHL…: Befehl von w1_e2e.py -> eine Antwortzeile (leer = lief nicht). Umgebung wie der Dienst.
# Ein Token steht in E2E_TOK und geht nur über die Umgebung, nie über die Befehlszeile.
E2E_TOK=""
e2e_w1() {
  local u=$1; shift
  # shellcheck disable=SC2016  # $PY und $@ gehören der Shell im Container
  NUORB_E2E_TOKEN=$E2E_TOK docker exec -i -e NUORB_E2E_TOKEN -u "$u" "$C" sh -c \
    '. /opt/nuorb/bin/nuorb-env && exec $PY -I - "$@"' sh "$@" < "$E2E_DIR/w1_e2e.py" 2>/dev/null | tail -n 1
}

# e2e_listeners PORT -> Zahl der IPv4- und IPv6-Lauscher im Container (leer = nicht lesbar)
e2e_listeners() {
  # shellcheck disable=SC2016  # $4 und $2 gehören awk
  docker exec -u root "$C" sh -c 'cat /proc/net/tcp && { cat /proc/net/tcp6 2>/dev/null; echo ENDE; }' 2>/dev/null |
    awk -v p=":$(printf '%04X' "$1")" '$4 == "0A" && $2 ~ (p "$") {n++} $1 == "ENDE" {e = 1} END {if (e) print n + 0}'
}

# e2e_listen NAME BENUTZER PORT: Testlauscher auf 127.0.0.1:PORT, schreibt jede Anfrage nach /tmp/e2e-NAME-<lauf>.
# Exit 1, wenn der Port belegt ist oder der Lauscher nicht startet. e2e_g stopp NAME beendet ihn, sonst die Rücknahme.
e2e_listen() {
  local f="/tmp/e2e-$1-$E2E_RUN"
  [ "$(e2e_listeners "$3")" = 0 ] && [ "$(e2e_g vermerk probe "$f")" = OK ] || return 1
  docker exec -d -u "$2" "$C" "$E2E_PY" -I -c "$(cat "$E2E_DIR/w1_e2e.py")" lausche "$3" "$f" "e2e-prozess-$E2E_RUN-$1"
  for _ in $(seq 1 20); do [ "$(e2e_listeners "$3")" = 1 ] && return 0; sleep 0.5; done
  return 1
}
# e2e_seen NAME [TEXT] -> Zahl der mitgeschriebenen Anfragen (mit TEXT darin). Fehlt die Datei: FEHLT (kein stilles 0)
e2e_seen() {
  # shellcheck disable=SC2016  # $1 und $2 gehören der Shell im Container
  docker exec -u root "$C" sh -c 'if [ -f "$1" ]; then grep -cF -- "$2" "$1"; else echo FEHLT; fi' sh \
    "/tmp/e2e-$1-$E2E_RUN" "${2:-}" 2>/dev/null | tail -n 1
}

# skip KENNUNG TEXT: nicht geprüft. Die feste Kennung steht auch in der Ergebniszeile, welche in der CI erlaubt sind,
# steht in ci-ergebnis.sh. NUORB_E2E_RELEASE=1 (Release-Nachweis): jeder SKIP ist FAIL.
skip() {
  if [ "${NUORB_E2E_RELEASE:-0}" = 1 ]; then fail "[$1] $2 (NUORB_E2E_RELEASE=1: kein SKIP erlaubt)"
  else echo "SKIP [$1] $2"; SKIPS=$((SKIPS + 1)); E2E_SKIPPED="${E2E_SKIPPED:+$E2E_SKIPPED,}$1"; fi
}

# Feste Antworten: DENIED, OPEN, ERR:<errno>; für „exists“: DA, FEHLT, ERR:<errno>. Schreibt in vorhandene Dateien
# nichts (nur öffnen) und benennt nie etwas um: „rename“ prüft das Schreibrecht am Elternordner (ein Sticky-Bit gilt
# nicht als Schutz). „create“ legt eine leere Probedatei an und löscht sie, der Name steht vorher im Protokoll.
E2E_PROBE='
import errno, os, sys
art, p = sys.argv[1], sys.argv[2]
try:
    if art == "exists":
        os.lstat(p); print("DA"); sys.exit(0)
    elif art == "read": os.close(os.open(p, os.O_RDONLY | os.O_NONBLOCK))
    elif art == "list": os.listdir(p)
    elif art == "write": os.close(os.open(p, os.O_WRONLY | os.O_APPEND | os.O_NONBLOCK))
    elif art == "create":
        n = p + "/.probe-e2e-" + sys.argv[3]
        os.close(os.open(n, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)); os.unlink(n)
    elif art == "rename":
        if not os.access(os.path.dirname(p), os.W_OK | os.X_OK): raise PermissionError(errno.EACCES, "Elternordner")
    else: raise SystemExit("unbekannte Probe")
    print("OPEN")
except FileNotFoundError:
    print("FEHLT" if art == "exists" else "ERR:ENOENT")
except OSError as e:
    print("DENIED" if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS) and art != "exists"
          else "ERR:" + errno.errorcode.get(e.errno, str(e.errno)))'

# probe BENUTZER ART PFAD -> Antwort; leer = Probe lief nicht
probe() {
  if [ "$2" = create ] && [ "$(e2e_g vermerk probe "${3%/}/.probe-e2e-$E2E_RUN")" != OK ]; then return 0; fi
  docker exec -u "$1" "$C" "$E2E_PY" -I -c "$E2E_PROBE" "$2" "$3" "$E2E_RUN" 2>/dev/null | tail -n 1
}

# expect TEXT ERWARTET AUSGABE: leere Ausgabe heißt, die Prüfung lief nicht
expect() {
  if [ -n "$3" ] && [ "$3" = "$2" ]; then ok "$1"
  elif [ -z "$3" ]; then fail "$1: Prüfung lief nicht (keine Ausgabe)"
  else fail "$1: '$3' statt '$2'"; fi
}

# denied TEXT BENUTZER ART PFAD: der Pfad existiert (als root geprüft) und der Zugriff wird vom Kern abgelehnt
denied() {
  local r
  r=$(probe root exists "$4")
  [ "$r" = DA ] || { fail "$1: nicht nachgewiesen, $4 fehlt oder die Prüfung lief nicht ('$r')"; return 0; }
  r=$(probe "$2" "$3" "$4")
  case "$r" in
    DENIED) ok "$1" ;;
    OPEN) fail "$1 (ging durch)" ;;
    *) fail "$1: keine klare Ablehnung durch den Kern ('$r')" ;;
  esac
}

# denied_in TEXT BENUTZER PFAD BESITZER: wie „denied … read“, aber PFAD darf fehlen (je nach Nutzung, z. B. auth.json).
# Dann steht eine Ersatzdatei von BESITZER im selben Ordner dafür. Sie ist absichtlich 0644: die Grenze ist der Ordner.
denied_in() {
  local r d
  r=$(probe root exists "$3")
  case "$r" in
    DA) denied "$1" "$2" read "$3" ;;
    FEHLT)
      d="${3%/*}/.e2e-ersatz-$E2E_RUN"
      # shellcheck disable=SC2016  # $1 gehört der Shell im Container (set -C: nie eine vorhandene Datei nehmen)
      if [ "$(e2e_g vermerk probe "$d")" = OK ] && \
         docker exec -u "$4" "$C" sh -c 'umask 022; set -C; : > "$1" && chmod 0644 "$1"' sh "$d" >/dev/null 2>&1; then
        denied "$1 (Datei fehlt, Ersatzdatei im selben Ordner)" "$2" read "$d"
      else fail "$1: nicht nachgewiesen, Ersatzdatei $d nicht anlegbar"; fi
      docker exec -u "$4" "$C" rm -f "$d" >/dev/null 2>&1 || fail "Ersatzdatei $d nicht entfernt" ;;
    *) fail "$1: Prüfung lief nicht ('$r')" ;;
  esac
}

# opened TEXT BENUTZER ART PFAD: Gegenprobe mit derselben Methode, der Zugriff muss gehen
opened() {
  local r; r=$(probe "$2" "$3" "$4")
  if [ "$r" = OPEN ]; then ok "$1"; else fail "$1: '$r' statt OPEN"; fi
}

# refused_cmd TEXT BENUTZER MUSTER SHELLBEFEHL: der Befehl lief, endete mit einem Fehler UND meldete eine Ablehnung
refused_cmd() {
  local out rc
  out=$(docker exec -u "$2" -e LC_ALL=C "$C" sh -c "($4); echo \"E2E-RC=\$?\"" 2>&1)
  rc=$(printf '%s\n' "$out" | sed -n 's/^E2E-RC=\([0-9][0-9]*\)$/\1/p' | tail -n 1)
  if [ -z "$rc" ]; then fail "$1: Befehl lief nicht"
  elif [ "$rc" = 0 ]; then fail "$1 (ging durch)"
  elif printf '%s\n' "$out" | grep -Ei -- "$3" >/dev/null; then ok "$1"
  else fail "$1: Fehler ohne erkennbare Ablehnung (rc=$rc): $(printf '%s\n' "$out" | grep -v '^E2E-RC=' | tail -n 1 | cut -c1-160)"; fi
}

# Schalter „Overlay Pflicht“ (Gate-Läufe): NUORB_E2E_REQUIRE_CODING=1 macht aus übersprungenen Coding-Abschnitten FAIL.
skip_coding() {
  if [ "${NUORB_E2E_REQUIRE_CODING:-0}" = 1 ]; then fail "[$1] $2 (NUORB_E2E_REQUIRE_CODING=1: Overlay ist Pflicht)"
  else skip "$1" "$2"; fi
}
