# shellcheck shell=bash
# Auswertung von sec-e2e-files.sh und sec-e2e-policy.sh in der CI und in den Migrationstests (Review 3d Z6). Nur zum
# Einbinden (source). Es zählt nie nur der Exit-Code: Die letzte Zeile muss die Ergebniszeile von e2e_finish sein.

# Erlaubte Auslassungen je Skript, nur für Läufe ohne Sandbox-Overlay. Jede andere Kennung ist rot, auch eine neue.
#   5c  hermescode und fremde Lauscher          braucht das Overlay (Benutzer hermescode, Coding-Gateway)
#   5d  bestätigte Zieladressen (W1)            braucht das Overlay und den Mock-LLM. 5d-zustand (unpassender
#                                               Ausgangszustand trotz Overlay) ist absichtlich NICHT erlaubt
#   13  Coding-Gateway als hermescode (PK2)     braucht das Overlay
er_erlaubt() {
  case "$1" in
    sec-e2e-files.sh) echo "5c 5d" ;;
    sec-e2e-policy.sh) echo "13" ;;
  esac
}

# er_pruefe SKRIPT EXIT LOG: 0 vollständig, 96 nur erlaubte Auslassungen, sonst 1 (mit Grund). NUORB_E2E_RELEASE=1
# (Release-Nachweis): Auch 96 ist rot.
er_pruefe() {
  local script=$1 rc=$2 last ids id
  last=$(tail -n 1 -- "$3" 2>/dev/null) || last=""
  case "$rc" in
    0)
      [ "$last" = "E2E-ERGEBNIS $script 0 skip=-" ] && return 0
      echo "FEHLER: $script endete mit 0, aber ohne vollständiges Ergebnis (abgeschnitten?)"; return 1 ;;
    96)
      if [ "${NUORB_E2E_RELEASE:-0}" = 1 ]; then
        echo "FEHLER: $script ist UNVOLLSTÄNDIG, für den Release-Nachweis reicht das nicht"; return 1
      fi
      ids=${last#"E2E-ERGEBNIS $script 96 skip="}
      if [ "$ids" = "$last" ] || [[ ! "$ids" =~ ^[a-z0-9-]*[a-z0-9](,[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$ ]]; then
        echo "FEHLER: $script endete mit 96, aber ohne gültige Ergebniszeile"; return 1
      fi
      for id in ${ids//,/ }; do
        case " $(er_erlaubt "$script") " in
          *" $id "*) ;;
          *) echo "FEHLER: $script hat [$id] übersprungen, das ist nicht erlaubt"; return 1 ;;
        esac
      done
      echo "${GITHUB_ACTIONS:+::warning::}TEILWEISE (UNVOLLSTÄNDIG): $script ohne Fehler, ausgelassen: $ids. Kein vollständiger Nachweis."
      return 96 ;;
    *) echo "FEHLER: $script endete mit $rc"; return 1 ;;
  esac
}
