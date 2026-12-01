"""Review 3d Z2: ci-e2e.sh und die Migrationstests benutzen nur eigene Volumes je Lauf und löschen nur diese.
Die Skripte laufen ganz, in einer Kopie von docker/ und mit einem Ersatz-docker (abgeschottet, siehe _ersatz.py), das sich
Volumes und Container in Dateien merkt. Alles andere (curl, Mocks, Prüfskripte) ist ebenfalls Ersatz."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import _ersatz
from _lade import DOCKER, temp_ordner

T = temp_ordner("ci-volumes")
WERKZEUGE = _ersatz.werkzeuge(*"""awk basename bash cat chmod cp cut date dirname env grep head ls mkdir mktemp printf python3 rm
    sed seq sh tail tee timeout tr true""".split()) if shutil.which("bash") else None

# Volumes: Datei v/<name> mit dem Label. Container: c/<name> mit dem Projekt. „compose down -v“ verhält sich wie Compose:
# external bleibt, alles andere wird gelöscht.
DOCKER_TEXT = r"""#!/usr/bin/env bash
echo "$*" >> "$FAKE/aufrufe"
[ -z "${F_KAPUTT:-}" ] || case "$*" in *$F_KAPUTT*) exit 1 ;; esac
case "$1 ${2:-}" in
  "volume ls") ls "$FAKE/v" ;;
  "volume create") [ -e "$FAKE/v/$5" ] || printf '%s' "${4#*=}" > "$FAKE/v/$5"
    [ -z "${F_RENNEN:-}" ] || printf fremd > "$FAKE/v/$5"; echo "$5" ;;
  "volume inspect") [ "$3" = -f ] && { cat "$FAKE/v/$5" || exit 1; exit 0; }; [ -e "$FAKE/v/$3" ] || exit 1 ;;
  "volume rm") shift 2; for v in "$@"; do rm "$FAKE/v/$v" || exit 1; done ;;
  "ps -a") case "$*" in *Label*) cat "$FAKE"/c/* 2>/dev/null ;; *) ls "$FAKE/c" ;; esac; exit 0 ;;
  "compose "*) case "$*" in
      *" config --format json") cat "$FAKE/config.json" ;;
      *" down"*-v*|*" down"*--volumes*) echo VERBOTEN >> "$FAKE/aufrufe"; rm -f "$FAKE"/v/* ;;
    esac ;;
  "exec "*) case "$*" in *stt_router*) [ -z "${F_HAENGT:-}" ] || exec tail -f /dev/null
      exec sh -c "${@: -1}" ;;      # die echte Abfrage, mit Ersatz für pgrep und curl
    *models-status*) echo '"state": "ready"' ;; *) echo ABCD ;; esac ;;
esac
exit 0
"""
FREMD = {"nuorb-test_data": "", "nuorb-test_models": "", "nuorb-test_state": "", "nuorb_data": "", "nuorb-mig_data": "",
         "nuorb-migfake_data": ""}


@unittest.skipUnless(shutil.which("bash"), "bash fehlt")
class EigeneVolumes(unittest.TestCase):
    def setUp(self):
        self.f = T / self._testMethodName
        shutil.rmtree(self.f, ignore_errors=True)
        self.d = self.f / "repo/docker"
        (self.d / "tools").mkdir(parents=True)
        for n in ("v", "c", "bin"):
            (self.f / n).mkdir()
        for n, label in FREMD.items():
            (self.f / "v" / n).write_text(label)
        for n in ("ci-e2e.sh", "ci-mig-e2e.sh", "ci-volumes.sh", "ci-ergebnis.sh", "mig-e2e-lib.sh"):
            shutil.copy(DOCKER / "tools" / n, self.d / "tools" / n)
        for n in ("e2e-test.py", "weather-e2e.py"):
            (self.d / "tools" / n).write_text("import os, sys\nsys.exit(int(os.environ.get('F_E2E', '0')))\n")
        for n in ("mock-llm.py", "mock-weather.py"):
            (self.d / "tools" / n).write_text("import time\ntime.sleep(30)\n")
        for n in ("sec-e2e-files.sh", "sec-e2e-policy.sh"):
            (self.d / "tools" / n).write_text('echo "$0 $1" >> "$FAKE/sec"\n'
                                              f'echo "E2E-ERGEBNIS {n} ${{F_SEC:-0}} skip=${{F_SKIP:--}}"; exit "${{F_SEC:-0}}"\n')
        # Kurzfassung eines Migrationstests mit der echten Bibliothek
        for n, vol in (("mig-e2e.sh", "nuorb-mig"), ("mig-fake-e2e.sh", "nuorb-migfake")):
            (self.d / "tools" / n).write_text(f'MIG_VOL={vol}\n. "$(dirname "$0")/mig-e2e-lib.sh"\n"${{OLDC[@]}}" up -d\n'
                                              'echo "${MIG_NEW[*]} | $MIG_MODELS" >> "$FAKE/mig"\nFAILS=${F_MIG:-0}\nmig_finish Kurz\n')
        (self.f / "alt").mkdir()
        for n in ("compose.yaml", "compose.test.yaml", ".env.test"):
            (self.d / n).write_text("")
            (self.f / "alt" / n).write_text("")
        self.docker = self.f / "bin/docker"
        _ersatz.schreibe(self.docker, DOCKER_TEXT.replace(
            'cat "$FAKE/config.json"', 'python3 "$FAKE/config.py" "$@"'))
        # „compose config“: die Volumes aus der letzten -f-Datei (die dieses Laufs), dazu bei Bedarf ein fremdes
        (self.f / "config.py").write_text(
            "import json, os, re, sys\n"
            "f = [sys.argv[i + 1] for i, a in enumerate(sys.argv) if a == '-f'][-1]\n"
            "z = re.findall(r'^  (\\w+): \\{name: \"?([^\",]+)\"?, external: true\\}$', open(f).read(), re.M)\n"
            "v = {k: {'name': n, 'external': True} for k, n in z}\n"
            "v.update(json.loads(os.environ.get('F_VOLUMES', '{}')))\n"
            "print(json.dumps({'volumes': v}))\n")
        for n, text in (("curl", "echo -n 200"), ("git", "exit 0"), ("sleep", "exit 0")):
            (self.f / "bin" / n).write_text(f"#!/bin/sh\n{text}\n")
            (self.f / "bin" / n).chmod(0o755)
        # Portprüfung ersetzt: Auf diesem Rechner darf auf den Testports gerade etwas laufen
        lib = self.d / "tools/ci-volumes.sh"
        text = lib.read_text()
        self.assertEqual(text.count("if s.connect_ex((\"127.0.0.1\", p)) == 0:"), 1)
        lib.write_text(text.replace("if s.connect_ex((\"127.0.0.1\", p)) == 0:",
                                    "if str(p) == __import__(\"os\").environ.get(\"F_PORT\"):"))

    def lauf(self, skript, **env):
        assert WERKZEUGE is not None
        e = _ersatz.umgebung(self.f / "bin", WERKZEUGE, basis={}, HOME=str(self.f), LANG="C.UTF-8", FAKE=str(self.f),
                             NUORB_MIG_OLD_DIR=str(self.f / "alt"), **env)
        _ersatz.pruefe(e, self.docker)
        for n in ("aufrufe", "sec", "mig"):
            (self.f / n).unlink(missing_ok=True)
        r = subprocess.run(["bash", str(self.d / "tools" / skript)], env=e, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        self.aufrufe = (self.f / "aufrufe").read_text().splitlines() if (self.f / "aufrufe").exists() else []
        self.assertNotIn("VERBOTEN", self.aufrufe, "nie down -v")
        for n, label in FREMD.items():
            self.assertEqual((self.f / "v" / n).read_text(), label, n)
        return r

    def volumes(self):
        return sorted(p.name for p in (self.f / "v").iterdir() if p.name not in FREMD)

    def nichts_geaendert(self, r):
        self.assertEqual(r.returncode, 97, r.stdout + r.stderr)
        self.assertEqual([z for z in self.aufrufe if re.search(r"^(volume (create|rm)|build|exec)| (up|down)\b", z)], [])

    def test_ci_e2e_nur_eigene_volumes(self):
        r = self.lauf("ci-e2e.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        neu = [z.split()[-1] for z in self.aufrufe if z.startswith("volume create ")]
        weg = [z.split()[-1] for z in self.aufrufe if z.startswith("volume rm ")]
        self.assertEqual(len(neu), 4)
        self.assertTrue(all(re.fullmatch(r"nuorb-ci-[0-9a-f]{8}_(data|models|state|ollama)", n) for n in neu), neu)
        self.assertEqual((neu, self.volumes()), (weg, []))
        name = neu[0].removesuffix("_data")
        self.assertEqual([z.split()[-1] for z in (self.f / "sec").read_text().splitlines()], [name] * 2)
        self.assertFalse([z for z in self.aufrufe if "nuorb-test" in z])
        # ein zweiter Lauf nimmt andere Namen
        self.lauf("ci-e2e.sh")
        self.assertNotIn(name, "\n".join(self.aufrufe))

    def test_ci_e2e_fehler_und_behalten(self):
        r = self.lauf("ci-e2e.sh", F_E2E="3")
        self.assertEqual((r.returncode, self.volumes()), (3, []), r.stderr)
        r = self.lauf("ci-e2e.sh", NUORB_CI_KEEP_VOLUMES="1")
        self.assertEqual((r.returncode, len(self.volumes())), (0, 4))
        self.assertIn(f"Volumes dieses Laufs bleiben: {self.volumes()[0].rsplit('_', 1)[0]}_data", r.stdout)

    def test_ci_e2e_wertet_ergebnis_und_auslassungen(self):
        # files darf 5c, policy nicht: Das Ersatzskript meldet für beide dieselbe Kennung, also ist policy rot
        for env, rc, text in (({"F_SEC": "96", "F_SKIP": "5c"}, 1, "sec-e2e-policy.sh hat [5c] übersprungen, das ist nicht erlaubt"),
                              ({"F_SEC": "96", "F_SKIP": "neu"}, 1, "sec-e2e-files.sh hat [neu] übersprungen"),
                              ({"F_SEC": "3"}, 1, "sec-e2e-files.sh endete mit 3"), ({}, 0, "ALLES OK"),
                              ({"NUORB_CI_SEC": "0"}, 0, "ausgelassen (NUORB_CI_SEC=0), kein Nachweis"),
                              ({"NUORB_CI_SEC": "0", "NUORB_E2E_RELEASE": "1"}, 1, "geht beim Release-Nachweis nicht")):
            with self.subTest(env):
                r = self.lauf("ci-e2e.sh", **env)
                self.assertEqual((r.returncode, self.volumes()), (rc, []), r.stdout + r.stderr)
                self.assertIn(text, r.stdout)

    def test_migration_ohne_abschluss_und_release(self):
        kurz = self.d / "tools/mig-e2e.sh"
        text = kurz.read_text()
        kurz.write_text(text.replace("mig_finish Kurz\n", ""))              # abgeschnitten
        r = self.lauf("mig-e2e.sh")
        self.assertEqual(r.returncode, 1)
        self.assertIn("ohne Ergebnis beendet", r.stderr)
        kurz.write_text(text.replace("mig_finish", "SKIPS=1; mig_finish"))
        self.assertEqual(self.lauf("ci-mig-e2e.sh").returncode, 0)
        r = self.lauf("ci-mig-e2e.sh", NUORB_E2E_RELEASE="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("für den Release-Nachweis reicht das nicht", r.stdout)

    def test_ohne_antwort_von_docker_aendert_sich_nichts(self):
        for kaputt in ("volume ls", "ps -a", "config --format"):
            for skript in ("ci-e2e.sh", "ci-mig-e2e.sh"):
                if (kaputt, skript) != ("config --format", "ci-mig-e2e.sh"):      # dort prüft es erst der Migrationstest
                    with self.subTest(kaputt=kaputt, skript=skript):
                        self.nichts_geaendert(self.lauf(skript, F_KAPUTT=kaputt))

    def test_fremdes_volume_in_der_compose_datei_bricht_ab(self):
        for fremd in ({"neu": {"name": "nuorb-test_neu"}}, {"neu": {"name": "nuorb-test_data", "external": True}},
                      {"data": {"name": "nuorb_data", "external": True}}):
            with self.subTest(fremd):
                r = self.lauf("ci-e2e.sh", F_VOLUMES=json.dumps(fremd))
                self.nichts_geaendert(r)
                self.assertIn("andere Volumes", r.stderr)

    def test_belegter_port_bricht_ab(self):
        for skript in ("ci-e2e.sh", "ci-mig-e2e.sh"):
            self.nichts_geaendert(self.lauf(skript, F_PORT="19444"))

    def test_vorhandenes_wird_nie_benutzt(self):
        # Bibliothek mit festen Namen: vorhandenes Volume, Projekt oder Container
        for was, treffer in (("v/nuorb-ci-x_data", "Volume nuorb-ci-x_data"), ("c/nuorb-ci-x", "Container nuorb-ci-x"),
                             ("c/anderer", "Compose-Projekt nuorb-ci-x")):
            with self.subTest(was):
                (self.f / was).write_text("nuorb-ci-x\n")
                r = self.bibliothek("cv_frei nuorb-ci-x nuorb-ci-x nuorb-ci-x_data nuorb-ci-x_state")
                self.assertEqual(r.returncode, 1)
                self.assertIn(f"ABBRUCH: {treffer} gibt es schon, nichts geändert", r.stderr)
                (self.f / was).unlink()
        self.assertEqual(self.bibliothek("cv_frei nuorb-ci-x nuorb-ci-x nuorb-ci-x_data").returncode, 0)

    def bibliothek(self, befehl, **env):
        assert WERKZEUGE is not None
        e = _ersatz.umgebung(self.f / "bin", WERKZEUGE, basis={}, FAKE=str(self.f), **env)
        _ersatz.pruefe(e, self.docker)
        return subprocess.run(["bash", "-c", f'set -Eeuo pipefail; . "$1"; {befehl}', "bash", str(DOCKER / "tools/ci-volumes.sh")],
                              env=e, capture_output=True, text=True, timeout=30)

    def test_rennen_beim_anlegen_und_geaendertes_label(self):
        # Jemand war schneller: „create“ meldet trotzdem Erfolg, das Volume wird weder benutzt noch gelöscht
        r = self.bibliothek('cv_anlegen 11 a_data || true; cv_loeschen 11; echo "${#CV_OWN[@]}"', F_RENNEN="1")
        self.assertEqual((r.stdout, (self.f / "v/a_data").read_text()), ("0\n", "fremd"), r.stderr)
        # Zwischen Anlegen und Löschen durch ein fremdes ersetzt: bleibt, die Meldung nennt es
        r = self.bibliothek('cv_anlegen 11 b_data c_data; printf fremd > "$FAKE/v/b_data"; cv_loeschen 11')
        self.assertEqual(r.returncode, 1)
        self.assertIn("Volume b_data bleibt", r.stderr)
        self.assertEqual(self.volumes(), ["a_data", "b_data"])

    def test_migration_nur_eigene_volumes(self):
        r = self.lauf("ci-mig-e2e.sh")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.volumes(), [])
        zeilen = (self.f / "mig").read_text().splitlines()
        self.assertRegex(zeilen[0], r"^nuorb-mig-([0-9a-f]{8})_data nuorb-mig-\1_state nuorb-mig-\1_ollama \| "
                                    r"nuorb-mig-[0-9a-f]{8}_models$")
        self.assertRegex(zeilen[1], r"^nuorb-migfake-[0-9a-f]{8}_data ")
        self.assertEqual(len({z.split(" | ")[1] for z in zeilen}), 1, "ein gemeinsames Modell-Volume")

    def test_migration_einzeln(self):
        # eigenes Modell-Volume, vorhandenes nur auf Wunsch und nie gelöscht, nach einem Fehler bleibt alles liegen
        r = self.lauf("mig-e2e.sh")
        self.assertEqual((r.returncode, self.volumes()), (0, []), r.stderr)
        self.assertIn("_models |", (self.f / "mig").read_text())
        r = self.lauf("mig-e2e.sh", NUORB_MIG_MODELS="nuorb-test_models")
        self.assertEqual((r.returncode, self.volumes()), (0, []), r.stderr)
        for falsch in ("nuorb_models", "nuorb-mig-gibtesnicht_models"):
            self.nichts_geaendert(self.lauf("mig-e2e.sh", NUORB_MIG_MODELS=falsch))
        (self.f / "c/nuorb-test").write_text("nuorb-test\n")
        self.nichts_geaendert(self.lauf("mig-e2e.sh"))
        (self.f / "c/nuorb-test").unlink()
        r = self.lauf("mig-e2e.sh", F_MIG="2")
        self.assertEqual((r.returncode, len(self.volumes())), (2, 4), r.stderr)

    def bereitschaft(self, ab, *, stt_sek=600, sec=None, **env):
        """sec_check mit der echten Abfrage. Der Dienst startet verzögert, gezählt in Abfragen: Bis „ab - 2“ fehlt der
        Prozess (Download), bei „ab - 1“ läuft er, lädt aber noch das Modell, ab „ab“ antwortet er. 0: nie.
        Wie auf GitHub meldet die Dateiprüfung die zwei bekannten Fehler, wenn sie zu früh startet. Der Ersatz für pgrep
        sucht wie das echte auch in der Befehlszeile der Shell, die ihn aufruft: Die Abfrage darf sich nie selbst finden."""
        (self.f / "abfragen").write_text("")
        bereit = f'n=$(cat "$FAKE/abfragen" | tr -d "\\n" | head -c 999); n=${{#n}}; ab={ab}\n'
        (self.f / "bin/pgrep").write_text(
            "#!/bin/sh\n" 'printf x >> "$FAKE/abfragen"\n' + bereit
            + 'for muster; do :; done\n{ tr "\\000\\n" "  " < /proc/$PPID/cmdline | sed "s/ $//"; echo\n'
            '  [ "$ab" = 0 ] || [ "$n" -lt $((ab - 1)) ] || echo "/opt/nuorb/venv/bin/python -I /opt/nuorb/stt/stt_router.py"\n'
            '} | grep -E -- "$muster"\n')
        (self.f / "bin/curl").write_text(
            "#!/bin/sh\n" 'case "$*" in *:19178/health*) ;; *) echo -n 200; exit ;; esac\n' + bereit
            + '[ "$ab" != 0 ] && [ "$n" -ge "$ab" ] || exit 7\necho \'{"ok": true, "pc": false}\'\n')
        (self.f / "bin/pgrep").chmod(0o755)
        (self.d / "tools/sec-e2e-files.sh").write_text(sec or (
            'echo "$0" >> "$FAKE/sec"\n' + bereit + 'echo "== 5. Prozesse: Benutzer und Fähigkeiten"; echo "  ok    anderes"\n'
            'if [ "$ab" = 0 ] || [ "$n" -lt "$ab" ]; then\n'
            '  echo "  FEHLER Prozess stt_router.py nicht gefunden (Benutzer und Fähigkeiten nicht geprüft)"\n'
            '  echo "== 6. Geheimnisse in Umgebungen"\n'
            '  echo "  FEHLER stt_router.py: Umgebung nicht lesbar (Prüfung unmöglich)"\n'
            '  echo "E2E-ERGEBNIS sec-e2e-files.sh 2 skip=-"; exit 2\nfi\necho "E2E-ERGEBNIS sec-e2e-files.sh 0 skip=-"\n'))
        lib = self.d / "tools/mig-e2e-lib.sh"
        text = (DOCKER / "tools/mig-e2e-lib.sh").read_text()
        lib.write_text(text.replace("\nMIG_STT_SEC=600 ", f"\nMIG_STT_SEC={stt_sek} "))
        (self.d / "tools/mig-e2e.sh").write_text(
            'MIG_VOL=nuorb-mig\n. "$(dirname "$0")/mig-e2e-lib.sh"\nsec_check sec-e2e-files.sh "$MIG_WORK/sec-files.log"\n'
            'echo "weiter mit Rollback"\nmig_finish Kurz\n')
        r = self.lauf("mig-e2e.sh", STT_ROUTER_PORT="19178", **env)
        return r, (self.f / "sec").exists()

    def test_migration_wartet_auf_modell_und_dienst(self):
        for ab in (1, 2, 7):             # sofort bereit, einmal nur der Prozess, langer Download
            with self.subTest(ab=ab):
                r, gestartet = self.bereitschaft(ab)
                self.assertEqual((r.returncode, gestartet), (0, True), r.stdout + r.stderr)
                self.assertEqual(len((self.f / "abfragen").read_text()), ab, "Prüfung genau nach der ersten bereiten Abfrage")
                self.assertIn("OK   sec-e2e-files.sh nach Migration", r.stdout)
                self.assertNotIn("FEHLER", r.stdout)

    def test_migration_scheitert_klar_ohne_bereiten_dienst(self):
        for name, ab, env in (("Download endet nie", 0, {}), ("Abfrage hängt", 1, {"F_HAENGT": "1"})):
            with self.subTest(name):
                r, gestartet = self.bereitschaft(ab, stt_sek=1, **env)
                self.assertEqual((r.returncode, gestartet), (1, False), r.stdout + r.stderr)
                zeile = next(z for z in r.stdout.splitlines() if z.startswith("FAIL"))
                self.assertIn("FAIL sec-e2e-files.sh nach Migration: NICHT AUSGEFÜHRT, Spracherkennung nach 1 s nicht bereit", zeile)
                self.assertIn("keine Antwort" if env else "Prozess stt_router.py fehlt", zeile)
                self.assertIn('Modelle: "state": "ready"', zeile, "ready in der Statusdatei reicht nicht")
                self.assertIn("weiter mit Rollback", r.stdout)
                self.assertIn("1 Prüfung(en) fehlgeschlagen", r.stdout)

    def test_migration_nennt_laufenden_dienst_ohne_antwort(self):
        r, gestartet = self.bereitschaft(10**6, stt_sek=1)
        (self.f / "bin/pgrep").write_text("#!/bin/sh\necho 42\n")
        r = self.lauf("mig-e2e.sh", STT_ROUTER_PORT="19178")
        self.assertEqual((r.returncode, (self.f / "sec").exists()), (1, False), r.stdout + r.stderr)
        self.assertIn("stt_router.py läuft, /health antwortet nicht", r.stdout)

    def test_migration_nennt_fehlgeschlagene_einzelpruefungen(self):
        kopf = "echo '== 5. Prozesse'; echo '  ok    gut'; echo '  FEHLER Prozess x fehlt'; echo '== 9. Policy'; echo 'OK   gut'\n"
        ende = "echo 'E2E-ERGEBNIS sec-e2e-files.sh 2 skip=-'; exit 2\n"
        r, _ = self.bereitschaft(1, sec=kopf + "echo 'FAIL Regel y: offen'; echo '::set-output name=z::1'\n" + ende)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        einzeln = [z for z in r.stdout.splitlines() if "fehlgeschlagen:" in z]
        self.assertEqual(einzeln, ["  fehlgeschlagen: sec-e2e-files.sh [5. Prozesse] Prozess x fehlt",
                                   "  fehlgeschlagen: sec-e2e-files.sh [9. Policy] Regel y: offen"])
        self.assertNotRegex(r.stdout, r"(?m)^(OK   |  ok    )gut|::set-output")
        # ohne einzelne Meldung (z. B. abgebrochen): die letzten Zeilen, nie als Befehl für GitHub lesbar
        r, _ = self.bereitschaft(1, sec="echo '::error::x'; echo 'abgebrochen in Zeile 7'; exit 99\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("  Ende von sec-e2e-files.sh: abgebrochen in Zeile 7\n", r.stdout)
        self.assertNotRegex(r.stdout, r"(?m)^\s*::")

    def test_trap_steht_nach_den_pruefungen(self):
        for name in ("ci-e2e.sh", "ci-mig-e2e.sh", "mig-e2e-lib.sh"):
            t = (DOCKER / "tools" / name).read_text()
            self.assertLess(t.index("\ncv_frei "), t.index("\ntrap "), name)
            self.assertLess(t.index("\ncv_ports "), t.index("\ntrap "), name)
            self.assertLess(t.index("\ntrap "), re.search(r"\n *cv_anlegen ", t).start(), name)
            code = "\n".join(z.split("#", 1)[0] for z in t.splitlines())
            self.assertNotRegex(code, r"\bdown\b[^\n]*\s(-\w*v|--volumes)", name)


class Ports(unittest.TestCase):
    def test_echte_portpruefung(self):
        import socket
        if WERKZEUGE is None:
            self.skipTest("bash fehlt")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen()
            port = str(s.getsockname()[1])

            def frei():
                return subprocess.run(["bash", "-c", '. "$1"; cv_ports "$2"', "bash", str(DOCKER / "tools/ci-volumes.sh"), port],
                                      env=_ersatz.umgebung(Path(WERKZEUGE)), capture_output=True, text=True)
            self.assertIn(f"Port {port} ist belegt", frei().stderr)
        self.assertEqual(frei().returncode, 0)


if __name__ == "__main__":
    unittest.main()
