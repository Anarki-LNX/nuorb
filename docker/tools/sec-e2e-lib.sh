# shellcheck shell=bash
# Gemeinsame, strenge Prüfungen für sec-e2e-files.sh und sec-e2e-policy.sh (Review Welle 3 W14). Nur zum Einbinden.
# Das Skript setzt vorher C (Testcontainer) und die Funktionen ok und fail.
#
# Grundsatz: Eine Sperre ist nur nachgewiesen, wenn die Probe im Container lief, der Pfad existiert und der Kern den
# Zugriff mit EACCES, EPERM oder EROFS ablehnt. Ein gescheitertes docker exec, ein fehlender Pfad, ein unbekannter
# Benutzer oder ein anderer Fehler ist FAIL und nie ein stilles OK.
# shellcheck disable=SC2154  # C setzt das einbindende Skript

E2E_PY=/opt/nuorb/venv/bin/python
# Feste Antworten: DENIED, OPEN, ERR:<errno>; für „exists“: DA, FEHLT, ERR:<errno>. Schreibt in vorhandene Dateien
# nichts (nur öffnen), legt bei „create“ eine leere Probedatei an und löscht sie, dreht „rename“ zurück.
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
        n = p + "/.probe-e2e-%d" % os.getpid()
        os.close(os.open(n, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)); os.unlink(n)
    elif art == "rename":
        os.rename(p, p + ".e2e-weg"); os.rename(p + ".e2e-weg", p)
    else: raise SystemExit("unbekannte Probe")
    print("OPEN")
except FileNotFoundError:
    print("FEHLT" if art == "exists" else "ERR:ENOENT")
except OSError as e:
    print("DENIED" if e.errno in (errno.EACCES, errno.EPERM, errno.EROFS) and art != "exists"
          else "ERR:" + errno.errorcode.get(e.errno, str(e.errno)))'

# probe BENUTZER ART PFAD -> Antwort; leer = Probe lief nicht
probe() { docker exec -u "$1" "$C" "$E2E_PY" -I -c "$E2E_PROBE" "$2" "$3" 2>/dev/null | tail -n 1; }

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
      d="${3%/*}/.e2e-ersatz-$$"
      # shellcheck disable=SC2016  # $1 gehört der Shell im Container
      if docker exec -u "$4" "$C" sh -c 'umask 022; : > "$1" && chmod 0644 "$1"' sh "$d" >/dev/null 2>&1; then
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
  if [ "${NUORB_E2E_REQUIRE_CODING:-0}" = 1 ]; then fail "$1 (NUORB_E2E_REQUIRE_CODING=1: Overlay ist Pflicht)"
  else echo "SKIP $1"; fi
}
