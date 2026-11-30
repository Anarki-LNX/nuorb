"""Update-Hilfe auf dem Rechner (docker/nuorb-update-run) mit Stellvertretern: Releases aus einem Ordner (file://),
Attestierungs-API als lokaler HTTP-Server, install.sh, docker und gh protokollieren nur.

Ab v0.7.8 (M1, M6): control/ gilt als feindlich (im Container beschreibbar). Die Hilfe darf dort keinem Symlink,
keiner FIFO und keinem ausgetauschten Ordner folgen, ihr Zustand liegt in DIR/.update-helper. Ohne gültige
Attestierung von SHA256SUMS (oder wenn sie nicht prüfbar ist) gibt es kein Update.

Ab v0.7.8 (A5): Als root spielt die Hilfe nur ein, was eine aktuelle GitHub-CLI kryptografisch geprüft hat. Ohne gh
oder mit zu altem gh: kein Update. Eine nur gelistete Attestierung reicht allein mit NUORB_REQUIRE_ATTESTATION=0."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
import unittest
from pathlib import Path

import _ersatz
from _attest import FAKE_GH, Api, antwort, sha
from _lade import DOCKER, temp_ordner

HELPER = DOCKER / "nuorb-update-run"
OHNE_GH = "/nicht/vorhanden/gh"
INSTALL = next(p for p in (DOCKER / "install.sh", DOCKER.parent / "install.sh") if p.is_file())
FAKE_INSTALL = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
echo "${HOME:-}" > "$CALLS.home"
[ -n "${FAKE_SLEEP:-}" ] && sleep "$FAKE_SLEEP"
if [ -n "${FAKE_SWAP:-}" ]; then   # Angreifer im Container: Status-Ordner während des Laufs gegen einen Symlink tauschen
  mv "$FAKE_SWAP/control/status" "$FAKE_SWAP/control/status.alt" && ln -s "$FAKE_VICTIM" "$FAKE_SWAP/control/status"
fi
case "$*" in *--rollback*) exit "${FAKE_RB_RC:-0}" ;; esac
d=""; prev=""; for a in "$@"; do [ "$prev" = --dir ] && d="$a"; prev="$a"; done
[ -n "${FAKE_NO_BACKUP:-}" ] || mkdir -p "$d/backups/$(date +%Y%m%d-%H%M%S)-fake"   # wie backup_before_update
exit "${FAKE_INSTALL_RC:-0}"
"""
FAKE_DOCKER = """#!/usr/bin/env bash
[ "$1" = inspect ] && echo "${FAKE_HEALTH:-healthy}"
exit 0
"""


def gueltig(release="v0.7.4", id_="a" * 32) -> str:
    return json.dumps({"action": "update", "release": release, "id": id_}, separators=(",", ":"))


class Basis(unittest.TestCase):
    def setUp(self):
        self.t = Path(temp_ordner("helper"))
        self.d = self.t / "inst"
        self.req = self.d / "control" / "request"
        self.st = self.d / "control" / "status"
        self.req.mkdir(parents=True)
        self.st.mkdir(parents=True)
        (self.d / ".env").write_text("NUORB_VERSION=0.7.3\n")
        self.calls = self.t / "calls.log"
        self.gh_calls = self.t / "gh.log"
        self.bin = self.t / "bin"
        self.bin.mkdir()
        (self.bin / "gh").write_text(FAKE_GH)
        (self.bin / "gh").chmod(0o755)
        _ersatz.schreibe(self.bin / "docker", FAKE_DOCKER)
        self.victim = self.t / "opfer"      # steht für eine Datei/einen Ordner auf dem Rechner außerhalb von control/
        self.victim.mkdir()
        (self.victim / "datei").write_text("ORIGINAL\n")
        self.api = Api()
        self.addCleanup(self.api.stop)
        self.release("v0.7.4")
        self.env = _ersatz.umgebung(
            self.bin, _ersatz.werkzeuge(), NUORB_DL_BASE=f"file://{self.t}/rel", NUORB_API_BASE=self.api.url,
            NUORB_GH=str(self.bin / "gh"), NUORB_DOCKER=str(self.bin / "docker"), NUORB_UPDATE_HEALTH_WAIT="5",
            CALLS=str(self.calls), GH_CALLS=str(self.gh_calls), TMPDIR=str(self.t))
        self.env.pop("NUORB_REQUIRE_ATTESTATION", None)
        _ersatz.pruefe(self.env, self.bin / "docker")      # auch für Tests, die nicht über lauf() starten

    def release(self, tag, kaputt=False, attestiert=True):
        r = self.t / "rel" / "download" / tag
        r.mkdir(parents=True, exist_ok=True)
        (r / "install.sh").write_text(FAKE_INSTALL)
        h = hashlib.sha256(FAKE_INSTALL.encode()).hexdigest()
        sums = (("0" * 64 if kaputt else h) + "  install.sh\n").encode()
        (r / "SHA256SUMS").write_bytes(sums)
        if attestiert:
            self.api.attestiere(sums)
        return sums

    def anfordern(self, body):
        (self.req / "request.json").write_text(body if isinstance(body, str) else json.dumps(body, separators=(",", ":")))

    def lauf(self, **env):
        _ersatz.pruefe({**self.env, **env}, self.bin / "docker")
        self.r =subprocess.run(["bash", str(HELPER), "--dir", str(self.d), "--name", "nuorbtest"], env={**self.env, **env},
                                capture_output=True, text=True, timeout=60)
        return self.status()

    def status(self):
        st = self.st / "status.json"
        return json.loads(st.read_text()) if st.is_file() and not st.is_symlink() else {}

    def aufrufe(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def opfer_unberuehrt(self):
        self.assertEqual(sorted(p.name for p in self.victim.iterdir()), ["datei"])
        self.assertEqual((self.victim / "datei").read_text(), "ORIGINAL\n")


class UpdateHilfe(Basis):
    def test_gueltige_anforderung_aktualisiert(self):
        self.anfordern(gueltig())
        st = self.lauf()
        self.assertEqual(st["state"], "done", (st, self.r.stderr))
        self.assertEqual(st["verified"], "checksum+attestation")
        self.assertEqual(self.aufrufe(), [f"--dir {self.d} --name nuorbtest --release v0.7.4 --yes --no-firewall"])
        self.assertIn("update to v0.7.4 done", (self.st / "update.log").read_text())
        self.assertEqual(oct((self.st / "status.json").stat().st_mode & 0o777), "0o644")

    def test_gleiche_anforderung_nur_einmal(self):
        self.anfordern(gueltig(id_="b" * 32))
        self.lauf()
        self.lauf(NUORB_UPDATE_MIN_GAP="0")
        self.assertEqual(len(self.aufrufe()), 1)

    def test_ungueltige_anforderungen_werden_abgelehnt(self):
        for body in ('{"action":"update","release":"v0.7.4","id":"' + "c" * 32 + '","cmd":"rm -rf /"}',
                     '{"action":"update","release":"v0.7.4; id","id":"' + "c" * 32 + '"}',
                     '{"action":"install","release":"v0.7.4","id":"' + "c" * 32 + '"}',
                     "x" * 600):
            self.anfordern(body)
            st = self.lauf()
            self.assertEqual(st.get("state"), "refused", body[:40])
        self.assertEqual(self.aufrufe(), [])

    def test_ungueltige_versionen(self):
        for rel in ("v0.7", "v0.7.4.1", "v12345.0.0", "0.7.4", "v0.7.4-rc1", "v0.7.4\n", "v０.7.4", "V0.7.4", "v0.7.$(id)"):
            self.anfordern(json.dumps({"action": "update", "release": rel, "id": "c" * 32}, separators=(",", ":"),
                                      ensure_ascii=False))
            self.assertEqual(self.lauf().get("state"), "refused", rel)
        for id_ in ("C" * 32, "c" * 15, "c" * 65, "g" * 32):
            self.anfordern(gueltig(id_=id_))
            self.assertEqual(self.lauf().get("state"), "refused", id_)
        self.assertEqual(self.aufrufe(), [])

    def test_uebergrosse_anforderung(self):
        body = gueltig(id_="d" * 32)
        self.anfordern(body + " " * (513 - len(body)))         # gültig, aber 513 Bytes
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertIn("too large", self.status()["message"])
        self.assertEqual(self.aufrufe(), [])

    def test_kein_downgrade_und_keine_gleiche_version(self):
        for tag in ("v0.7.3", "v0.7.2"):
            self.release(tag)
            self.anfordern(gueltig(tag, hashlib.md5(tag.encode()).hexdigest()))
            self.assertEqual(self.lauf()["state"], "refused", tag)
        self.assertEqual(self.aufrufe(), [])

    def test_hoechstens_alle_zehn_minuten(self):
        self.anfordern(gueltig(id_="e" * 32))
        self.lauf()
        (self.d / ".env").write_text("NUORB_VERSION=0.7.3\n")
        self.anfordern(gueltig(id_="f" * 32))
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(len(self.aufrufe()), 1)

    def test_sperrzeit_nicht_aus_dem_container_loeschbar(self):
        # Zustand (letzte ID, letzter Lauf) liegt nicht mehr in control/status: Leeren dort hebt die Sperre nicht auf
        self.anfordern(gueltig(id_="e" * 32))
        self.lauf()
        shutil.rmtree(self.st)
        self.st.mkdir()
        (self.d / ".env").write_text("NUORB_VERSION=0.7.3\n")
        self.anfordern(gueltig(id_="f" * 32))
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(len(self.aufrufe()), 1)
        self.assertFalse((self.st / "last-id").exists())
        self.assertFalse((self.st / ".lock").exists())

    def test_ungesund_dann_automatisch_zurueck(self):
        self.anfordern(gueltig(id_="3" * 32))
        st = self.lauf(FAKE_HEALTH="unhealthy")
        self.assertEqual(st["state"], "rolled_back", st)
        self.assertIn("--rollback --yes", self.aufrufe()[-1])
        self.assertIn("rolled back", (self.st / "update.log").read_text())

    def test_abgelehnter_rueckweg_meldet_nie_erfolg(self):
        # Review C1: install.sh --rollback bricht bei gesetzter Sperre ab (Exit 1, nichts geändert)
        self.anfordern(gueltig(id_="9" * 32))
        st = self.lauf(FAKE_HEALTH="unhealthy", FAKE_RB_RC="1")
        self.assertEqual(st["state"], "failed", st)
        self.assertIn("lock", st["message"])
        self.assertNotIn("back on", st["message"])
        self.assertIn("rollback failed", (self.st / "update.log").read_text())

    def test_ohne_automatischen_rueckweg_nur_hinweis(self):
        self.anfordern(gueltig(id_="4" * 32))
        st = self.lauf(FAKE_HEALTH="unhealthy", NUORB_AUTO_ROLLBACK="0")
        self.assertEqual(st["state"], "failed")
        self.assertIn("--rollback", st["message"])
        self.assertEqual(len(self.aufrufe()), 1)

    def test_ungesund_ohne_neue_sicherung_kein_rueckweg(self):
        # Review A4: --rollback nähme sonst eine ältere Sicherung (Daten und Zustand von damals)
        (self.d / "backups" / "20260101-000000-0.7.2").mkdir(parents=True)
        self.anfordern(gueltig(id_="7" * 32))
        st = self.lauf(FAKE_HEALTH="unhealthy", FAKE_NO_BACKUP="1")
        self.assertEqual(st["state"], "failed", st)
        self.assertIn("No automatic rollback", st["message"])
        self.assertEqual(len(self.aufrufe()), 1)
        self.assertNotIn("--rollback", self.aufrufe()[0])

    def test_installer_fehler_vor_der_sicherung(self):
        self.anfordern(gueltig(id_="8" * 32))
        st = self.lauf(FAKE_INSTALL_RC="1", FAKE_NO_BACKUP="1")
        self.assertEqual(st["state"], "failed")
        self.assertIn("nothing to roll back", st["message"])
        self.assertNotIn("--rollback", st["message"])

    def test_installer_fehler(self):
        self.anfordern(gueltig(id_="5" * 32))
        st = self.lauf(FAKE_INSTALL_RC="1")
        self.assertEqual(st["state"], "failed")

    def test_installer_zeitlimit(self):
        self.anfordern(gueltig(id_="5" * 32))
        t0 = time.monotonic()
        st = self.lauf(FAKE_SLEEP="30", NUORB_UPDATE_TIMEOUT="2")
        self.assertEqual(st["state"], "failed")
        self.assertLess(time.monotonic() - t0, 25)

    def test_ohne_home_wie_unter_systemd(self):
        # systemd startet den Dienst als root ohne HOME; install.sh läuft mit set -u (v0.7.5: "HOME: unbound variable")
        self.anfordern(gueltig(id_="6" * 32))
        env = {k: v for k, v in self.env.items() if k != "HOME"}
        subprocess.run(["bash", str(HELPER), "--dir", str(self.d), "--name", "nuorbtest"], env=env,
                       capture_output=True, text=True, timeout=60)
        self.assertEqual(self.status()["state"], "done", self.status())
        self.assertTrue(Path(self.calls.with_name("calls.log.home")).read_text().strip())

    def test_install_sh_ohne_home(self):
        env = {k: v for k, v in os.environ.items() if k != "HOME"}
        r = subprocess.run(["bash", "-c", 'set --; NUORB_LIB_ONLY=1; . "$0"; echo "DIR=$DIR"', str(INSTALL)], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"DIR=/.+/nuorb")


class Herkunft(Basis):
    """M6: Attestierung von SHA256SUMS ohne Anmeldung bei GitHub."""

    def test_mit_gh_kryptografisch_ohne_anmeldung(self):
        self.anfordern(gueltig(id_="6" * 32))
        st = self.lauf(NUORB_GH=str(self.bin / "gh"))
        self.assertEqual((st["state"], st["verified"]), ("done", "checksum+attestation"), st)
        args = self.gh_calls.read_text()
        for teil in ("attestation verify", "--repo Anarki-LNX/nuorb", "--source-ref refs/tags/v0.7.4",
                     "--signer-workflow Anarki-LNX/nuorb/.github/workflows/release-files.yml", "--deny-self-hosted-runners"):
            self.assertIn(teil, args)
        self.assertNotIn("auth", args)
        zeilen = Path(str(self.gh_calls) + ".bundle").read_text().splitlines()
        self.assertEqual(len(zeilen), 1)
        self.assertEqual(json.loads(zeilen[0])["mediaType"], "application/vnd.dev.sigstore.bundle.v0.3+json")

    def test_mit_gh_und_falscher_herkunft_abgelehnt(self):
        self.anfordern(gueltig(id_="7" * 32))
        self.assertEqual(self.lauf(NUORB_GH=str(self.bin / "gh"), FAKE_GH_RC="1")["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_ohne_attestierung_abgelehnt(self):
        self.release("v0.7.4", attestiert=False)
        self.api.routes.clear()
        self.anfordern(gueltig(id_="8" * 32))
        st = self.lauf()
        self.assertEqual(st["state"], "refused")
        self.assertIn("no valid attestation", st["message"])
        self.assertEqual(self.aufrufe(), [])

    def test_attestierung_aus_fremdem_repo_abgelehnt(self):
        self.api.routes.clear()
        self.api.attestiere(self.release("v0.7.4", attestiert=False), repo_id=999)
        for i, env in enumerate(({}, {"NUORB_GH": OHNE_GH, "NUORB_REQUIRE_ATTESTATION": "0"})):
            self.anfordern(gueltig(id_=f"9{i}" * 16))
            self.assertEqual(self.lauf(NUORB_UPDATE_MIN_GAP="0", **env)["state"], "refused", env)
        self.assertEqual(self.aufrufe(), [])

    def test_attestierung_fuer_andere_datei_abgelehnt(self):
        # mit gh prüft gh den Inhalt; hier der Weg ohne gh nach Opt-out: auch dann muss die Prüfsumme passen
        sums = self.release("v0.7.4", attestiert=False)   # Antwort nennt eine andere Prüfsumme
        self.api.routes = {f"/repos/Anarki-LNX/nuorb/attestations/sha256:{sha(sums)}": (200, antwort("1" * 64))}
        self.anfordern(gueltig(id_="a1" * 16))
        self.assertEqual(self.lauf(NUORB_GH=OHNE_GH, NUORB_REQUIRE_ATTESTATION="0")["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_api_nicht_erreichbar_kein_update(self):
        self.anfordern(gueltig(id_="b1" * 16))
        st = self.lauf(NUORB_API_BASE="http://127.0.0.1:9")
        self.assertEqual(st["state"], "refused")
        self.assertIn("could not be checked", st["message"])
        self.assertEqual(self.aufrufe(), [])

    def test_api_fehler_kein_update(self):
        sums = self.release("v0.7.4")
        self.api.attestiere(sums, code=403)   # z. B. Ratenlimit
        self.anfordern(gueltig(id_="c1" * 16))
        self.assertIn("could not be checked", self.lauf()["message"])
        self.assertEqual(self.aufrufe(), [])

    def test_pflicht_ohne_gh(self):
        self.anfordern(gueltig(id_="2" * 32))
        self.assertEqual(self.lauf(NUORB_GH=OHNE_GH, NUORB_REQUIRE_ATTESTATION="1")["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_falsche_pruefsumme_bricht_ab(self):
        self.release("v0.7.4", kaputt=True)
        self.anfordern(gueltig(id_="1" * 32))
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(self.aufrufe(), [])


class Pflicht(Basis):
    """A5: ohne vollständige kryptografische Prüfung keine automatische Ausführung als root."""

    def test_ohne_gh_kein_einspielen(self):
        self.anfordern(gueltig(id_="a4" * 16))     # Attestierung ist gelistet und passt, das reicht nicht
        st = self.lauf(NUORB_GH=OHNE_GH)
        self.assertEqual((st["state"], st["verified"]), ("refused", ""), st)
        self.assertIn("GitHub CLI", st["message"])
        self.assertIn("Nothing was changed", st["message"])
        self.assertIn("update by command", st["message"])
        self.assertLessEqual(len(st["message"]), 300)
        log = (self.st / "update.log").read_text()
        self.assertIn("no automatic update", log)
        self.assertIn("cli.github.com", log)
        self.assertEqual(self.aufrufe(), [])

    def test_altes_gh_kein_einspielen(self):
        self.anfordern(gueltig(id_="b4" * 16))
        st = self.lauf(FAKE_GH_OLD="1")
        self.assertEqual(st["state"], "refused")
        self.assertIn("GitHub CLI", st["message"])
        self.assertIn("too old", (self.st / "update.log").read_text())
        self.assertFalse(self.gh_calls.exists())       # verify wurde nie aufgerufen
        self.assertEqual(self.aufrufe(), [])

    def test_gh_pruefung_scheitert_kein_einspielen(self):
        self.anfordern(gueltig(id_="c4" * 16))
        st = self.lauf(FAKE_GH_RC="1")
        self.assertEqual(st["state"], "refused")
        self.assertIn("no valid attestation", st["message"])
        self.assertIn("attestation verify", self.gh_calls.read_text())
        self.assertEqual(self.aufrufe(), [])

    def test_gh_pruefung_ok_spielt_ein(self):
        self.anfordern(gueltig(id_="d4" * 16))
        st = self.lauf()
        self.assertEqual((st["state"], st["verified"]), ("done", "checksum+attestation"), st)
        self.assertEqual(len(self.aufrufe()), 1)
        self.assertNotIn("WARNING", (self.st / "update.log").read_text())

    def test_opt_out_nur_mit_ausdruecklicher_null(self):
        for i, wert in enumerate(("", "no", "false", "off", "00", " 0", "0 ", "1")):
            self.anfordern(gueltig(id_=f"e{i}" * 16))
            st = self.lauf(NUORB_GH=OHNE_GH, NUORB_REQUIRE_ATTESTATION=wert, NUORB_UPDATE_MIN_GAP="0")
            self.assertEqual(st["state"], "refused", repr(wert))
            self.assertIn("GitHub CLI", st["message"], repr(wert))
        self.assertEqual(self.aufrufe(), [])
        self.anfordern(gueltig(id_="f4" * 16))
        st = self.lauf(NUORB_GH=OHNE_GH, NUORB_REQUIRE_ATTESTATION="0", NUORB_UPDATE_MIN_GAP="0")
        self.assertEqual((st["state"], st["verified"]), ("done", "checksum+listed"), st)
        log = (self.st / "update.log").read_text()
        self.assertIn("WARNING: NUORB_REQUIRE_ATTESTATION=0", log)
        self.assertIn("NOT verified", log)

    def test_opt_out_mit_gh_prueft_trotzdem_kryptografisch(self):
        self.anfordern(gueltig(id_="a5" * 16))
        self.assertEqual(self.lauf(NUORB_REQUIRE_ATTESTATION="0", FAKE_GH_RC="1")["state"], "refused")
        self.assertEqual(self.aufrufe(), [])
        self.anfordern(gueltig(id_="b5" * 16))
        st = self.lauf(NUORB_REQUIRE_ATTESTATION="0", NUORB_UPDATE_MIN_GAP="0")
        self.assertEqual(st["verified"], "checksum+attestation")


class Angriffe(Basis):
    """M1: Was der Container in control/ anlegen kann, darf die Hilfe (root auf dem Rechner) nicht umlenken."""

    def test_symlink_als_anforderung(self):
        target = self.t / "fremd.json"
        target.write_text(gueltig(id_="d" * 32))
        (self.req / "request.json").symlink_to(target)
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_fifo_als_anforderung(self):
        os.mkfifo(self.req / "request.json")
        t0 = time.monotonic()
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertLess(time.monotonic() - t0, 20)
        self.assertEqual(self.aufrufe(), [])

    def test_ordner_als_anforderung(self):
        (self.req / "request.json").mkdir()
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_anforderungsordner_als_symlink(self):
        anders = self.t / "anders"
        anders.mkdir()
        (anders / "request.json").write_text(gueltig(id_="e1" * 16))
        shutil.rmtree(self.req)
        self.req.symlink_to(anders)
        self.assertEqual(self.lauf()["state"], "refused")
        self.assertEqual(self.aufrufe(), [])

    def test_status_als_symlink(self):
        (self.st / "status.json").symlink_to(self.victim / "datei")
        (self.st / "update.log").symlink_to(self.victim / "datei")
        for alt in (".lock", "last-id", "last-run", ".status.123"):   # Namen der Fassung bis v0.7.7
            (self.st / alt).symlink_to(self.victim / alt)
        self.anfordern(gueltig(id_="f1" * 16))
        st = self.lauf()
        self.assertEqual(st["state"], "done", self.r.stderr)
        self.opfer_unberuehrt()
        self.assertFalse((self.st / "status.json").is_symlink())
        self.assertFalse((self.st / "update.log").is_symlink())

    def test_status_ordner_als_symlink(self):
        shutil.rmtree(self.st)
        self.st.symlink_to(self.victim)
        self.anfordern(gueltig(id_="a2" * 16))
        self.lauf()
        self.opfer_unberuehrt()

    def test_status_ordner_waehrend_des_laufs_getauscht(self):
        self.anfordern(gueltig(id_="b2" * 16))
        self.lauf(FAKE_SWAP=str(self.d), FAKE_VICTIM=str(self.victim))
        self.assertTrue(self.st.is_symlink())
        self.opfer_unberuehrt()
        self.assertIn("cannot publish", (self.d / ".update-helper" / "update.log").read_text())

    def test_status_ordner_ist_datei(self):
        shutil.rmtree(self.st)
        self.st.write_text("x")
        self.anfordern(gueltig(id_="c2" * 16))
        self.lauf()
        self.assertEqual(self.st.read_text(), "x")

    def test_status_json_ist_ordner(self):
        (self.st / "status.json").mkdir()
        self.anfordern(gueltig(id_="d2" * 16))
        self.lauf()
        self.assertTrue((self.st / "status.json").is_dir())

    def test_privater_ordner_als_symlink(self):
        (self.d / ".update-helper").symlink_to(self.victim)
        self.anfordern(gueltig(id_="e2" * 16))
        self.lauf()
        self.assertNotEqual(self.r.returncode, 0)
        self.opfer_unberuehrt()
        self.assertEqual(self.aufrufe(), [])

    def test_privater_ordner_nur_fuer_den_besitzer(self):
        self.anfordern(gueltig(id_="f2" * 16))
        self.lauf()
        self.assertEqual(oct((self.d / ".update-helper").stat().st_mode & 0o777), "0o700")

    def test_gleichzeitiger_lauf_wartet_nicht_und_tut_nichts(self):
        p = self.d / ".update-helper"
        p.mkdir(mode=0o700)
        with open(p / "lock", "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.anfordern(gueltig(id_="a3" * 16))
            self.assertEqual(self.lauf(), {})
        self.assertEqual(self.aufrufe(), [])
        self.assertEqual(self.lauf()["state"], "done")   # danach normal

    def test_zwei_laeufe_gleichzeitig_nur_ein_update(self):
        self.anfordern(gueltig(id_="b3" * 16))
        env = {**self.env, "FAKE_SLEEP": "2"}
        cmd = ["bash", str(HELPER), "--dir", str(self.d), "--name", "nuorbtest"]
        ps = [subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(3)]
        for p in ps:
            p.wait(timeout=60)
        self.assertEqual(len(self.aufrufe()), 1)
        self.assertEqual(self.status()["state"], "done")


def unit_ordner(test) -> Path:
    """Wohin setup_update_helper die Units schreibt, wie in install.sh: als root die System-Units
    (/etc/systemd/system, z. B. im Test-Image mit -u 0), sonst die User-Units unter $XDG_CONFIG_HOME."""
    if os.geteuid() == 0:
        d = Path("/etc/systemd/system")
        for endung in ("service", "path"):
            test.addCleanup((d / f"nuorbtest-update.{endung}").unlink, missing_ok=True)
        return d
    return test.t / "cfg" / "systemd" / "user"


class Einrichtung(unittest.TestCase):
    """install.sh setup_update_helper (läuft bei jedem Update als root, auch aus der Hilfe heraus): control/ ebenso feindlich."""

    def setUp(self):
        self.t = Path(temp_ordner("setup"))
        self.d = self.t / "inst"
        self.c = self.d / "control"
        (self.c / "status").mkdir(parents=True)
        (self.c / "request").mkdir()
        (self.d / ".env").write_text("NUORB_VERSION=0.7.7\n")
        b = self.t / "bin"
        b.mkdir()
        for name in ("systemctl", "loginctl"):
            (b / name).write_text("#!/bin/sh\n[ \"$2\" = show-user ] && echo Linger=yes\nexit 0\n")
            (b / name).chmod(0o755)
        self.victim = self.t / "opfer"
        self.victim.mkdir()
        (self.victim / "helper.json").write_text("ORIGINAL\n")
        (b / "gh").write_text(FAKE_GH)
        (b / "gh").chmod(0o755)
        self.env = _ersatz.umgebung(b, _ersatz.werkzeuge(), XDG_CONFIG_HOME=str(self.t / "cfg"), LANG="C.UTF-8",
                                    TMPDIR=str(self.t), NUORB_GH=str(b / "gh"), GH_CALLS=str(self.t / "gh.log"))
        self.env.pop("NUORB_REQUIRE_ATTESTATION", None)
        self.unit = unit_ordner(self) / "nuorbtest-update.service"

    def lauf(self, panel="1", **env):
        skript = (f'set --; NUORB_LIB_ONLY=1; . "$0"; DIR="{self.d}"; NAME=nuorbtest; SOURCE="{DOCKER}"; YES=1; '
                  f'PANEL_UPDATE={panel}; setup_update_helper; echo FERTIG')
        r = subprocess.run(["bash", "-c", skript, str(INSTALL)], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=30)
        self.assertIn("FERTIG", r.stdout, r.stderr)
        return r

    def opfer_unberuehrt(self):
        self.assertEqual(sorted(p.name for p in self.victim.iterdir()), ["helper.json"])
        self.assertEqual((self.victim / "helper.json").read_text(), "ORIGINAL\n")

    def test_normal(self):
        self.lauf()
        h = self.c / "status" / "helper.json"
        self.assertEqual(json.loads(h.read_text())["variant"], "docker")
        self.assertEqual(oct(h.stat().st_mode & 0o777), "0o644")
        self.assertEqual(oct((self.d / ".update-helper").stat().st_mode & 0o777), "0o700")
        unit = self.unit.read_text()
        self.assertIn("TimeoutStartSec=2h", unit)
        self.assertNotIn("NUORB_REQUIRE_ATTESTATION", unit)

    def test_ohne_gh_kein_knopf_aber_hilfe(self):
        # alte Einrichtung mit Knopf: ohne (geeignetes) gh verschwindet er, die Hilfe selbst wird erneuert (sie lehnt ab)
        for env in ({"NUORB_GH": OHNE_GH}, {"FAKE_GH_OLD": "1"}):
            (self.c / "status" / "helper.json").write_text('{"variant":"docker","version":1,"auto_rollback":true}')
            r = self.lauf(**env)
            self.assertFalse((self.c / "status" / "helper.json").exists(), env)
            self.assertIn("GitHub CLI", r.stdout)
            self.assertIn("cli.github.com", r.stdout)
        self.assertEqual((self.d / "bin" / "nuorb-update-run").read_bytes(), HELPER.read_bytes())
        self.assertNotIn("NUORB_REQUIRE_ATTESTATION", self.unit.read_text())

    def test_opt_out_mit_warnung_in_der_unit(self):
        r = self.lauf(NUORB_GH=OHNE_GH, NUORB_REQUIRE_ATTESTATION="0")
        self.assertEqual(json.loads((self.c / "status" / "helper.json").read_text())["variant"], "docker")
        self.assertIn("WITHOUT a cryptographic check", r.stdout)
        unit = self.unit.read_text()
        self.assertIn('Environment="NUORB_REQUIRE_ATTESTATION=0"', unit)
        self.assertIn("# WARNING", unit)
        self.lauf(NUORB_GH=OHNE_GH)        # erneut ohne die Variable: Pflicht wieder an, kein Knopf
        self.assertNotIn("NUORB_REQUIRE_ATTESTATION", self.unit.read_text())
        self.assertFalse((self.c / "status" / "helper.json").exists())

    def test_symlinks_in_status(self):
        (self.c / "status" / "helper.json").symlink_to(self.victim / "helper.json")
        for alt in (".lock", "last-id", "last-run"):
            (self.c / "status" / alt).symlink_to(self.victim / alt)
        self.lauf()
        self.opfer_unberuehrt()
        self.assertFalse((self.c / "status" / "helper.json").is_symlink())
        self.assertEqual(sorted(p.name for p in (self.c / "status").iterdir()), ["helper.json"])

    def test_unterordner_als_symlink(self):
        for sub in ("status", "request"):
            shutil.rmtree(self.c / sub)
            (self.c / sub).symlink_to(self.victim)
        self.lauf()
        self.opfer_unberuehrt()
        for sub in ("status", "request"):
            self.assertTrue((self.c / sub).is_dir() and not (self.c / sub).is_symlink(), sub)

    def test_abgeschaltet_loescht_nicht_durch_symlink(self):
        shutil.rmtree(self.c / "status")
        (self.c / "status").symlink_to(self.victim)
        self.lauf(panel="0")
        self.opfer_unberuehrt()


class GleicherCode(unittest.TestCase):
    def test_pruefung_in_hilfe_und_install_sh_gleich(self):
        def block(p):
            s = p.read_text()
            return s[s.index("json_bundles() {"):s.index("\n}\n", s.index("check_attestation() {")) + 3]
        self.assertEqual(block(HELPER), block(INSTALL))

    def test_json_bundles_zaehlt_klammern_in_zeichenketten(self):
        r = subprocess.run(["bash", "-c", 'set --; NUORB_LIB_ONLY=1; . "$0"; json_bundles', str(INSTALL)],
                           input=antwort("2" * 64).decode(), capture_output=True, text=True, timeout=30)
        zeilen = r.stdout.splitlines()
        self.assertEqual(len(zeilen), 1, r.stderr)
        b = json.loads(zeilen[0])
        self.assertEqual(b["verificationMaterial"]["note"], 'a } { \\" "bundle":{ b')
        a, b2 = json.loads(antwort("2" * 64)), json.loads(antwort("3" * 64))
        zwei = json.dumps({"attestations": a["attestations"] + b2["attestations"]}, indent=1).encode()   # mit Umbrüchen
        r = subprocess.run(["bash", "-c", 'set --; NUORB_LIB_ONLY=1; . "$0"; json_bundles', str(INSTALL)],
                           input=zwei.decode(), capture_output=True, text=True, timeout=30)
        self.assertEqual(len(r.stdout.splitlines()), 2, zwei[:200])


if __name__ == "__main__":
    unittest.main()
