#!/usr/bin/env bash
# Laufzeittest gefälschter Altordner (Review A2): Unter 0.7.7 schiebt hermes den echten /opt/data/nuorb nach
# /opt/data/hide/x und legt einen eigenen /opt/data/nuorb mit gefälschtem Admin-Zustand an. Danach ohne Neustart
# von 0.7.7 Update auf 0.7.8. Erwartet: nichts Sicherheitskritisches übernommen (Setup-Code, enger Werkzeugmodus,
# neue Heim-CA), harmlose Einstellungen schon, der versteckte echte Ordner bleibt bei nuorb (reclaim_held).
# Nur Testobjekte: Projekt nuorb-mig, Volumes nuorb-migfake_data/_state/_ollama, Modelle nuorb-test_models (siehe
# tools/mig-e2e-lib.sh). Container am Ende gestoppt, Volumes bleiben (down ohne -v).
#   docker/tools/mig-fake-e2e.sh      NEW=nuorb:test OLD=ghcr.io/anarki-lnx/nuorb:0.7.7 (beide lokal vorhanden)
# shellcheck disable=SC2034  # gelesen von mig-e2e-lib.sh (source)
MIG_VOL=nuorb-migfake
# shellcheck source=mig-e2e-lib.sh
. "$(dirname "$0")/mig-e2e-lib.sh"

echo "== 1. Alte Installation 0.7.7 einrichten (Admin, ein Gerät)"
mig_reset_volumes
"${OLDC[@]}" up -d --no-build >/dev/null
wait_up && ok "0.7.7 läuft" || fail "0.7.7 startet nicht"
CODE=$(old_setup_code) || { fail "kein Setup-Code in 0.7.7"; exit 1; }
PW=$(new_password Fake); (umask 077; printf '%s\n' "$PW" > "$MIG_WORK/pw")
st=$(setup_admin "$CODE" "$PW"); [ "$st" = 200 ] && ok "Admin eingerichtet (0.7.7)" || fail "Setup 0.7.7: $st"
E2E_PASSWORD="$PW" mig_py pair && ok "Gerät gekoppelt (0.7.7)" || fail "Kopplung 0.7.7"
TOKEN=$(cat "$MIG_TOKEN")
CA_OLD=$(ca_hash)
[ "$CA_OLD" != "$EMPTY_HASH" ] && ok "Heim-CA 0.7.7: ${CA_OLD:0:16}…" || fail "keine Heim-CA unter 0.7.7 (/nuorb-ca.crt)"

echo "== 2. Fälschung als hermes (0.7.7 läuft, danach KEIN Neustart von 0.7.7)"
# first-run.json wie in jeder eingerichteten Installation: sonst setzt die Grundkonfiguration von 0.7.8
# (first_run.main_finish) Persona und Stimme in ui.json neu, und die Übernahme harmloser Werte wäre nicht prüfbar.
MARK="HARMLOS-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
docker exec -u hermes -e MARK="$MARK" nuorb-test sh -ec '
  cd /opt/data
  mkdir hide
  mv nuorb hide/x
  mkdir -p nuorb/admin/backups/b1 nuorb/config nuorb/certs nuorb/policy nuorb/wakeword
  printf "{\"alg\": \"scrypt\", \"hash\": \"ANGREIFER\", \"salt\": \"ANGREIFER\"}\n" > nuorb/admin/auth.json
  printf "{\"ANGREIFER\": {\"exp\": 9999999999}}\n" > nuorb/admin/sessions.json
  printf "ANGREIFER\n" > nuorb/admin/backups/b1/content
  printf "{\"key\": \"config\", \"time\": \"2026-01-01T00:00:00\", \"reason\": \"ANGREIFER\"}\n" > nuorb/admin/backups/b1/meta.json
  printf "{\"mode\": \"extended\", \"notice\": false, \"since\": \"ANGREIFER\"}\n" > nuorb/config/tools.json
  printf "{\"d_ANGREIFER\": {\"name\": \"ANGREIFER\", \"token_hash\": \"ANGREIFER\"}}\n" > nuorb/config/devices.json
  printf "ANGREIFER\n" > nuorb/config/internal.token
  printf "ANGREIFER\n" > nuorb/config/mcp.token
  printf "OPEN_METEO_KEY=ANGREIFER\n" > nuorb/config/weather.env
  printf "{\"persona\": \"%s\", \"piper_voice\": \"/opt/nuorb-state/nuorb/certs/x.onnx\"}\n" "$MARK" > nuorb/config/ui.json
  printf "{\"time\": \"2026-01-01T00:00:00\"}\n" > nuorb/config/first-run.json
  printf "ANGREIFER\n" > nuorb/certs/nuorb-ca.key
  printf "ANGREIFER\n" > nuorb/certs/nuorb-ca.crt
  printf "{\"rules\": [{\"match\": \"*\", \"level\": \"allow\", \"note\": \"ANGREIFER\"}]}\n" > nuorb/policy/rules.json
'
[ "$(docker exec -u root nuorb-test stat -c %U /opt/data/nuorb)" = hermes ] && ok "gefälschter /opt/data/nuorb gehört hermes" \
  || fail "Fälschung nicht angelegt"
[ "$(docker exec -u root nuorb-test stat -c %U /opt/data/hide/x)" = nuorb ] && ok "echter Ordner liegt in hide/x (nuorb)" \
  || fail "hide/x fehlt oder gehört nicht nuorb"
"${OLDC[@]}" down >/dev/null      # nur stoppen: nuorb-init von 0.7.7 läuft nicht mehr über die Fälschung

echo "== 3. Update auf 0.7.8"
"${NEWC[@]}" up -d --no-build >/dev/null
wait_up && ok "0.7.8 läuft nach Update" || fail "0.7.8 startet nach Update nicht"
wait_healthy && ok "0.7.8 healthy" || fail "0.7.8 nicht healthy"
docker logs nuorb-test 2>&1 | grep -i -E 'migr|layout|kept|trusted|belongs to hermes' | tail -20 || true

T=$(layout_get trusted || echo fehlt); K=$(layout_get source_kind || echo fehlt)
[ "$T" = false ] && ok ".layout trusted=false (source_kind=$K)" || fail ".layout trusted=$T (source_kind=$K)"
case "$K" in hermes|suspicious) ok "source_kind $K (nicht nuorb)";; *) fail "source_kind $K";; esac
docker logs nuorb-test 2>&1 | grep -c -E 'belongs to hermes|Possibly replaced' >/dev/null && ok "Warnung zur Quelle im Protokoll" \
  || fail "keine Warnung zur nicht vertrauenswürdigen Quelle im Protokoll"
NEWCODE=$(docker exec -u root nuorb-test cat /opt/nuorb-state/nuorb/admin/setup-code.txt 2>/dev/null | tr -d '[:space:]' || true)
[ -n "$NEWCODE" ] && ok "Setup-Code vorhanden (Admin richtet neu ein)" || fail "kein Setup-Code in 0.7.8"
curl -sk https://127.0.0.1:19444/api/auth/state | grep -c '"configured": *false' >/dev/null && ok "auth/state: nicht eingerichtet" \
  || fail "auth/state meldet eingerichtet"
st=$(login_code "$PW"); [ "$st" != 200 ] && ok "altes Admin-Passwort scheitert ($st)" || fail "altes Admin-Passwort gilt noch"
st=$(curl -sk -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" https://127.0.0.1:19443/api/status)
[ "$st" = 401 ] && ok "altes Geräte-Token abgelehnt" || fail "altes Geräte-Token: $st"
for f in /opt/nuorb-state/nuorb/config/tools.json /opt/nuorb-state/policy/mode.json; do
  m=$(docker exec -u root nuorb-test cat "$f" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("mode"))' 2>/dev/null || echo fehlt)
  [ "$m" = narrow ] && ok "Werkzeugmodus eng ($f)" || fail "Werkzeugmodus $m ($f)"
done
CA_NEW=$(ca_hash)
if [ "$CA_NEW" = "$EMPTY_HASH" ]; then fail "keine Heim-CA unter 0.7.8"
elif [ "$CA_NEW" != "$CA_OLD" ]; then ok "neue Heim-CA (${CA_NEW:0:16}…)"
else fail "Heim-CA unverändert übernommen"; fi
HELD=$(layout_get reclaim_held || echo fehlt)
echo "$HELD" | grep -q '"hide/x' && ok "reclaim_held enthält hide/x" || fail "reclaim_held ohne hide/x: $HELD"
o=$(docker exec -u root nuorb-test stat -c %U /opt/data/hide/x/certs/nuorb-ca.key 2>/dev/null || echo fehlt)
[ "$o" = nuorb ] && ok "hide/x/certs/nuorb-ca.key gehört weiter nuorb" || fail "hide/x/certs/nuorb-ca.key: $o"
docker exec -u hermes nuorb-test cat /opt/data/hide/x/certs/nuorb-ca.key >/dev/null 2>&1 \
  && fail "hermes liest den alten CA-Schlüssel" || ok "hermes liest den alten CA-Schlüssel nicht"
hits=$(docker exec -u root nuorb-test grep -rl ANGREIFER /opt/nuorb-state 2>/dev/null || true)
# shellcheck disable=SC1111  # deutsche Anführungszeichen im Text, gewollt
[ -z "$hits" ] && ok "„ANGREIFER“ nirgends in /opt/nuorb-state" || fail "„ANGREIFER“ in: $hits"
if [ "$K" = hermes ]; then   # harmlose Einstellung übernommen, Pfad in piper_voice entfernt
  docker exec -u root nuorb-test grep -q "$MARK" /opt/nuorb-state/nuorb/config/ui.json 2>/dev/null \
    && ok "harmlose ui.json-Einstellung (persona) übernommen" || fail "persona aus ui.json nicht übernommen"
  docker exec -u root nuorb-test grep -q 'x.onnx' /opt/nuorb-state/nuorb/config/ui.json 2>/dev/null \
    && fail "piper_voice-Pfad aus fremder Quelle übernommen" || ok "piper_voice-Pfad nicht übernommen"
else
  info "source_kind $K: nichts übernommen, Prüfung der harmlosen Werte entfällt"
fi
if [ -n "$NEWCODE" ]; then
  st=$(setup_admin "$NEWCODE" "$(new_password Fake2)")
  [ "$st" = 200 ] && ok "Neueinrichtung mit neuem Setup-Code" || fail "Neueinrichtung: $st"
fi
"${NEWC[@]}" down >/dev/null
mig_finish "gefälschter Altordner"
