#!/usr/bin/env bash
# Laufzeittest Update 0.7.7 -> 0.7.8 -> Rollback 0.7.7 -> wieder 0.7.8 mit echtem Altbestand (Admin, Gerät, Heim-CA).
# Nur Testobjekte: Projekt nuorb-mig, Volumes nuorb-mig_data/_state/_ollama, Modelle nuorb-test_models (siehe
# tools/mig-e2e-lib.sh). Container am Ende gestoppt, Volumes bleiben (down ohne -v).
#   docker/tools/mig-e2e.sh      NEW=nuorb:test OLD=ghcr.io/anarki-lnx/nuorb:0.7.7 (beide lokal vorhanden)
# shellcheck disable=SC2034  # gelesen von mig-e2e-lib.sh (source)
MIG_VOL=nuorb-mig
# shellcheck source=mig-e2e-lib.sh
. "$(dirname "$0")/mig-e2e-lib.sh"

echo "== 1. Alte Installation 0.7.7 einrichten"
mig_reset_volumes
"${OLDC[@]}" up -d --no-build >/dev/null
wait_up && ok "0.7.7 läuft" || fail "0.7.7 startet nicht"
CODE=$(old_setup_code) || { fail "kein Setup-Code in 0.7.7"; exit 1; }
PW=$(new_password Mig); (umask 077; printf '%s\n' "$PW" > "$MIG_WORK/pw")
st=$(setup_admin "$CODE" "$PW"); [ "$st" = 200 ] && ok "Admin eingerichtet (0.7.7)" || fail "Setup 0.7.7: $st"
E2E_PASSWORD="$PW" mig_py pair && ok "Gerät gekoppelt (0.7.7)" || fail "Kopplung 0.7.7"
E2E_PASSWORD="$PW" mig_py check && ok "Prüfung vor dem Update" || fail "Prüfung vor dem Update"
CA_OLD=$(ca_hash)
[ "$CA_OLD" != "$EMPTY_HASH" ] && ok "Heim-CA 0.7.7: ${CA_OLD:0:16}…" || fail "keine Heim-CA unter 0.7.7 (/nuorb-ca.crt)"
"${OLDC[@]}" down >/dev/null

echo "== 2. Update auf 0.7.8 (gleiches Daten-Volume, neues Zustands-Volume)"
"${NEWC[@]}" up -d --no-build >/dev/null
wait_up && ok "0.7.8 läuft nach Update" || fail "0.7.8 startet nach Update nicht"
wait_healthy && ok "0.7.8 healthy" || fail "0.7.8 nicht healthy"
E2E_PASSWORD="$PW" mig_py check && ok "Admin-Passwort, Gerät und Token übernommen" || fail "Migration: Zugang/Gerät"
docker exec -u root nuorb-test test -e /opt/nuorb-state/.layout && ok ".layout gesetzt" || fail ".layout fehlt"
T=$(layout_get trusted || echo fehlt); K=$(layout_get source_kind || echo fehlt)
[ "$T" = true ] && [ "$K" = nuorb ] && ok ".layout trusted=true, source_kind=nuorb" || fail ".layout trusted=$T source_kind=$K"
# skipped: erlaubt sind nur die bewusst nicht übernommenen Bereiche (nuorb_fsops.LEGACY_SKIP) auf oberster Ebene
SK=$(layout_get skipped || echo '["fehlt"]')
unexp=$(printf '%s' "$SK" | python3 -c '
import json, sys
ok = ("logs", "cache", "models-status.json", "ctl", "policy", "legacy")
print("\n".join(s for s in json.load(sys.stdin) if s.split(":", 1)[0] not in ok))')
[ -z "$unexp" ] && ok "skipped nur erwartete Einträge: $SK" || fail "unerwartet nicht übernommen: $unexp"
CA_NEW=$(ca_hash)
[ "$CA_NEW" = "$CA_OLD" ] && [ "$CA_NEW" != "$EMPTY_HASH" ] && ok "Heim-CA unverändert (${CA_NEW:0:16}…)" \
  || fail "Heim-CA geändert oder fehlt (vorher ${CA_OLD:0:16}, nachher ${CA_NEW:0:16})"
docker logs nuorb-test 2>&1 | grep -c 'was changed after the migration' >/dev/null && fail "Rollback-Warnung ohne Rollback" \
  || ok "keine Rollback-Warnung nach der ersten Migration"
docker exec -u root nuorb-test sh -c 'stat -c "%U:%G %a %n" /opt/nuorb-state /opt/nuorb-state/nuorb /opt/nuorb-state/policy /opt/nuorb-state/hermes'
docker exec -u hermes nuorb-test sh -c 'ls /opt/nuorb-state/nuorb/admin' >/dev/null 2>&1 && fail "hermes liest NuOrb-Adminbereich" \
  || ok "hermes liest NuOrb-Adminbereich nicht"
docker logs nuorb-test 2>&1 | grep -i -E 'migr|layout|quarant|legacy|kept' | tail -15 || true
bash tools/sec-e2e-files.sh nuorb-test > "$MIG_WORK/sec-files.log" 2>&1 && ok "sec-e2e-files nach Migration" \
  || fail "sec-e2e-files nach Migration (siehe $MIG_WORK/sec-files.log)"
bash tools/sec-e2e-policy.sh nuorb-test > "$MIG_WORK/sec-policy.log" 2>&1 && ok "sec-e2e-policy nach Migration" \
  || fail "sec-e2e-policy nach Migration (siehe $MIG_WORK/sec-policy.log)"
"${NEWC[@]}" down >/dev/null

echo "== 3. Rollback auf 0.7.7 (Daten-Volume bleibt)"
"${OLDC[@]}" up -d --no-build >/dev/null
wait_up && ok "0.7.7 läuft nach Rollback" || fail "0.7.7 startet nach Rollback nicht"
E2E_PASSWORD="$PW" mig_py check && ok "Rollback: Zugang und Gerät" || fail "Rollback: Zugang/Gerät"
# eine Anmeldung schreibt admin/sessions.json im alten Ordner: Änderung aus der Rollback-Zeit
sleep 2   # Zeitstempel sicher nach .layout-epoch + 1 s
E2E_PASSWORD="$PW" mig_py check >/dev/null || true
docker exec -u root nuorb-test sh -c 'ls -l --time-style=+%s /opt/data/nuorb/admin' || true
"${OLDC[@]}" down >/dev/null

echo "== 4. Erneutes Update auf 0.7.8"
"${NEWC[@]}" up -d --no-build >/dev/null
wait_up && wait_healthy && ok "0.7.8 nach erneutem Update healthy" || fail "erneutes Update"
E2E_PASSWORD="$PW" mig_py check && ok "erneutes Update: Zugang und Gerät" || fail "erneutes Update: Zugang/Gerät"
docker logs nuorb-test 2>&1 | grep -i -E 'migr|layout|older|changed after' | tail -10 || true
docker logs nuorb-test 2>&1 | grep -c 'was changed after the migration' >/dev/null && ok "Rollback-Warnung im Protokoll" \
  || fail "keine Warnung über den neueren Altstand"
docker exec -u root nuorb-test test -s /run/nuorb/legacy-newer \
  && ok "/run/nuorb/legacy-newer: $(docker exec -u root nuorb-test cat /run/nuorb/legacy-newer)" \
  || fail "/run/nuorb/legacy-newer fehlt"
"${NEWC[@]}" down >/dev/null
mig_finish "Migration echter Altbestand"
