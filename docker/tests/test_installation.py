"""Installationswege (Auftrag 006): Coding nur ausdrücklich und abgeschottet, drei Images einer Version, Updates behalten
alles, Sicherung und Rückkehr mit Coding, T4 (Rechte im Image) und T5 (nur „bereit“, wenn es stimmt).

install.sh läuft mit einem Ersatz-docker (siehe _ersatz.py). Echte Installationen prüft es nicht."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

import _ersatz
from _lade import DOCKER, temp_ordner

INSTALL = next(p for p in (DOCKER / "install.sh", DOCKER.parent / "install.sh") if p.is_file())
REPO = next((p for p in (DOCKER.parent, DOCKER.parent / "github") if (p / ".github/workflows/docker.yml").is_file()), None)
SBX = ("compose.sandbox.yaml", "uds-relay.py", "ssh_config.nuorb-sandbox.conf", "egress/allowlist.txt")

FAKE = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
case "$*" in
  "info --format {{.ServerVersion}}") echo "${FAKE_VERSION-29.1.0}" ;;
  "info --format {{json .SecurityOptions}}") echo "${FAKE_SEC-[\"name=seccomp,profile=builtin\",\"name=cgroupns\"]}" ;;
  "compose config")
    v=$(sed -n 's/^NUORB_VERSION=//p' .env | tail -1); r=$(sed -n 's/^NUORB_REGISTRY=//p' .env | tail -1); r=${r:-ghcr.io/anarki-lnx}
    printf 'name: x\nservices:\n'; for s in egress:nuorb-egress nuorb:nuorb sandbox:nuorb-sandbox; do printf '  %s:\n    image: %s/%s:%s\n' "${s%%:*}" "$r" "${s#*:}" "$v"; done ;;
  "compose ps -q "*) [ -n "${FAKE_KEIN:-}" ] && [ "$4" = "$FAKE_KEIN" ] || echo "id-$4" ;;
  "image inspect --format {{index .Config.Labels"*) echo "${FAKE_LABEL-0.7.8-dev.2}" ;;
  "image inspect --format"*) ref="${*: -1}"; r="${ref%:*}"; case "$ref" in *egress*) h=ee ;; *sandbox*) h=55 ;; *) h=aa ;; esac
    printf '%s@sha256:%s\n' "${r#docker.io/}" "$(for _ in {1..32}; do printf $h; done)" ;;
  "network inspect "*) echo "${FAKE_NET-true false true}" ;;
  *"RestartCount"*) n=$(cat "$FAKE_LOG.n" 2>/dev/null || echo 0); echo $((n + 1)) > "$FAKE_LOG.n"; if [ -n "${FAKE_LOOP:-}" ]; then echo "$n t$n"; else echo "${FAKE_RC:-0} t0"; fi ;;
  *"NetworkSettings.Networks"*) echo "${FAKE_NETS-nuorb_sandbox_internal }" ;;
  *"HostConfig.Privileged"*) echo "${FAKE_RECHTE-false true 10100:10100 [ALL] []}" ;;
  "inspect id-sandbox id-egress"*) printf '%b' "${FAKE_HEALTH-healthy\nhealthy\n}" ;;
  "inspect id-nuorb"*"Health.Status"*) echo "${FAKE_NUORB-healthy}" ;;
  "exec id-sandbox"*) exit "${FAKE_ROUTE:-0}" ;;
  "exec id-nuorb"*coding-ready*) printf '%s' "${FAKE_GW-READY}" ;;
  "volume inspect "*) grep -qx "$3" "$FAKE_VOLS" 2>/dev/null ;;
  "volume rm "*) sed -i "/^$3\$/d" "$FAKE_VOLS" ;;
  "run "*)
    for a in "$@"; do case "$a" in *:/b|*:/b:ro) B="${a%%:/b*}" ;; esac; done
    for v in data state coding; do case "$*" in *"tar czf /b/$v.tar.gz"*) echo $v | gzip > "$B/$v.tar.gz" ;; esac; done
    case "$*" in *NUORB-LOCKS*) echo "NUORB-LOCKS gate=open dev=open" ;; esac ;;
  "logs --tail 400 id-nuorb") echo "ok"; echo "[nuorb-init] ERROR: gateway slots not pinned (775): '/opt'" ;;
  "build "*) [ -z "${FAKE_BUILD_FAIL:-}" ] || exit 1 ;;
esac
'''


class Basis(unittest.TestCase):
    def setUp(self):
        self.t = Path(temp_ordner("inst"))
        self.d = self.t / "nuorb"
        self.d.mkdir()
        self.log, self.vols = self.t / "docker.log", self.t / "vols"
        self.vols.write_text("")
        _ersatz.schreibe(self.t / "docker", FAKE)
        self.quelle = self.t / "quelle"
        for f in ("compose.yaml", ".env.example", "README.md", *("sandbox/" + x for x in SBX)):
            (self.quelle / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(DOCKER / f, self.quelle / f)

    def lauf(self, befehle: str, umask: str = "022", **env: str) -> subprocess.CompletedProcess:
        skript = (f'umask {umask}; set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DIR="{self.d}"; DOCKER=("{self.t}/docker"); YES=1; TTY=""; '
                  f'SOURCE="{self.quelle}"; {befehle}')
        e = _ersatz.umgebung(_ersatz.werkzeuge(), FAKE_LOG=str(self.log), FAKE_VOLS=str(self.vols), HOME=str(self.t), LANG="C.UTF-8",
                             NUORB_STABLE_WAIT="0", NUORB_CODING_WAIT="1", TMPDIR=str(self.t))
        e.update(env)
        _ersatz.pruefe(e, self.t / "docker", im_pfad=False)
        return subprocess.run(["bash", "-c", skript], env=e, capture_output=True, text=True, timeout=120)

    def env(self, name: str) -> str | None:
        z = re.findall(rf"^{name}=(.*)$", (self.d / ".env").read_text(), re.M)
        self.assertLessEqual(len(z), 1, name)
        return z[0] if z else None

    def schreibe_env(self, *zeilen: str) -> None:
        (self.d / ".env").write_text("".join(z + "\n" for z in zeilen))

    def docker_log(self) -> str:
        return self.log.read_text() if self.log.exists() else ""

    def stand(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.d)): p.read_bytes() for p in sorted(self.d.rglob("*")) if p.is_file()}

    EINRICHTEN = 'preflight; fetch_files; [ -f "$DIR/.env" ] || cp "$DIR/.env.example" "$DIR/.env"; write_compose_files; '


class CodingWahl(Basis):
    def test_neu_ohne_option_kein_coding(self):
        r = self.lauf(self.EINRICHTEN + 'echo "C=$CODING $(coding_services)"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("C=0 nuorb\n", r.stdout)
        self.assertIsNone(self.env("COMPOSE_FILE"))
        self.assertFalse((self.d / "sandbox").exists())
        self.assertNotIn("info ", self.docker_log())

    def test_neu_mit_coding_auch_mit_umask_077(self):
        r = self.lauf("CODING=1; NAME=probe; VOL_PREFIX=probe; " + self.EINRICHTEN + 'echo "D=$(coding_services)"', umask="077")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("D=nuorb sandbox egress\n", r.stdout)
        self.assertEqual(self.env("COMPOSE_FILE"), "compose.yaml:compose.override.yaml:sandbox/compose.sandbox.yaml")
        self.assertEqual(self.env("NUORB_SANDBOX_PREFIX"), "probe")
        for f in SBX:
            self.assertEqual((self.d / "sandbox" / f).stat().st_mode & 0o777, 0o644, f)
        for f in ("sandbox", "sandbox/egress"):
            self.assertEqual((self.d / f).stat().st_mode & 0o777, 0o755, f)
        self.assertEqual(list(self.d.glob(".stage*")), [])

    def test_update_behaelt_coding_eigene_dateien_und_namen(self):
        self.schreibe_env("NUORB_VERSION=0.7.8", "NUORB_SANDBOX_PREFIX=alt",
                          "COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml:compose.user.yaml")
        (self.d / "compose.user.yaml").write_text("services: {}\n")
        r = self.lauf(self.EINRICHTEN + 'echo "C=$CODING $(coding_prefix)"')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("C=1 alt\n", r.stdout)
        self.assertEqual(self.env("COMPOSE_FILE"), "compose.yaml:sandbox/compose.sandbox.yaml:compose.user.yaml")
        self.assertEqual(self.env("NUORB_SANDBOX_PREFIX"), "alt")

    def test_abschalten_nur_ausdruecklich(self):
        self.schreibe_env("NUORB_SANDBOX_PREFIX=alt", "COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml:compose.user.yaml")
        (self.d / "compose.user.yaml").write_text("services: {}\n")
        r = self.lauf("CODING=0; " + self.EINRICHTEN + 'echo "D=$(coding_services)"')
        self.assertIn("D=nuorb\n", r.stdout, r.stderr)
        self.assertEqual(self.env("COMPOSE_FILE"), "compose.yaml:compose.user.yaml")
        self.assertEqual(self.env("NUORB_SANDBOX_PREFIX"), "alt", "Name bleibt für später")
        self.assertNotIn("volume rm", self.docker_log())

    def test_unsichere_voraussetzungen_aendern_nichts(self):
        self.schreibe_env("COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml")
        vorher = self.stand()
        for e, text in (({"FAKE_VERSION": "27.5.1"}, "28"), ({"FAKE_VERSION": ""}, "28"), ({"FAKE_VERSION": "kaputt"}, "28"),
                        ({"FAKE_SEC": '["name=cgroupns"]'}, "seccomp")):
            r = self.lauf("preflight; echo WEITER", **e)
            self.assertNotEqual(r.returncode, 0, e)
            self.assertIn(text, r.stderr)
            self.assertNotIn("WEITER", r.stdout)
            self.assertEqual(self.stand(), vorher)
        self.assertEqual(self.lauf("preflight", FAKE_VERSION="28.0.0").returncode, 0)

    def test_image_und_coding_schliessen_sich_aus(self):
        r = subprocess.run(["bash", str(INSTALL), "--image", "x:1", "--coding"], capture_output=True, text=True,
                           env=_ersatz.umgebung(_ersatz.werkzeuge(), HOME=str(self.t), NUORB_LIB_ONLY="1"), timeout=30)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--build", r.stderr)
        self.schreibe_env("COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml")
        r = self.lauf("IMAGE=x:1; preflight; echo WEITER")
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("Nothing was changed", r.stderr)

    def test_eigene_builds_und_testimages_nie_still_durch_ein_release_ersetzen(self):
        for v in ("dev-0123456789ab", "0.7.8-dev.3"):
            self.schreibe_env(f"NUORB_VERSION={v}")
            r = self.lauf('SOURCE=""; preflight; echo WEITER')
            self.assertNotIn("WEITER", r.stdout, v)
            self.assertIn("--switch-to-release", r.stderr)
            self.assertIn("WEITER", self.lauf('SOURCE=""; TO_RELEASE=1; preflight; echo WEITER').stdout)
        self.schreibe_env("NUORB_VERSION=0.7.7")
        self.assertIn("WEITER", self.lauf('SOURCE=""; preflight; echo WEITER').stdout)

    def test_aeltere_generation_bleibt_unveraendert(self):
        """v0.7.8 nur als Neuinstallation: eine Installation vor 0.7.8 (ohne Zustands-Volume) bricht ab, bevor etwas geschrieben wird."""
        faelle = [  # (.env-Version oder None ohne .env, Volumes, erlaubt)
            ("0.7.7", ["data"], False), ("0.7.7", ["data", "state"], False), ("0.7.1", [], False), ("", ["data"], False),
            (None, ["data"], False),
            ("0.7.8", ["data", "state"], True), ("0.7.8-dev.2", ["data", "state"], True), ("dev-0123456789ab", ["data", "state"], True),
            ("", [], True), (None, [], True), (None, ["data", "state"], True), ("", ["data", "state"], True), ("0.7.9", [], True)]
        for version, vols, erlaubt in faelle:
            with self.subTest(version=version, vols=vols):
                (self.d / ".env").unlink(missing_ok=True)
                if version is not None:
                    self.schreibe_env(f"NUORB_VERSION={version}")
                self.vols.write_text("".join(f"nuorb_{v}\n" for v in vols))
                vorher, log = self.stand(), self.log.read_text() if self.log.exists() else ""
                r = self.lauf('NAME=nuorb; VOL_PREFIX=nuorb; old_generation_check; echo WEITER')
                self.assertEqual("WEITER" in r.stdout, erlaubt, r.stderr)
                self.assertEqual(self.stand(), vorher)
                neu = (self.log.read_text() if self.log.exists() else "")[len(log):]
                self.assertNotRegex(neu, r"(?m)^(volume (rm|create)|compose|run|stop|start)")   # nur gelesen
                if not erlaubt:
                    self.assertIn("Nothing was changed", r.stderr)
                    self.assertIn("releases/download/v0.7.7/install.sh", r.stderr)
                    self.assertFalse((self.d / "update.log").exists())

    def test_nur_amd64(self):
        bin_ = self.t / "uname-bin"
        bin_.mkdir(exist_ok=True)
        for arch, erlaubt in (("x86_64", True), ("aarch64", False), ("armv7l", False)):
            (bin_ / "uname").write_text(f"#!/bin/sh\necho {arch}\n")
            (bin_ / "uname").chmod(0o755)
            r = self.lauf(f'PATH="{bin_}:$PATH"; BUILD=0; arch_check; echo WEITER')
            self.assertEqual("WEITER" in r.stdout, erlaubt, (arch, r.stderr))
            if not erlaubt:
                self.assertIn("amd64", r.stderr)
        r = self.lauf(f'PATH="{bin_}:$PATH"; BUILD=1; arch_check; echo WEITER')   # selbst bauen geht überall
        self.assertIn("WEITER", r.stdout)
        r = self.lauf(f'PATH="{bin_}:$PATH"; BUILD=0; IMAGE=meins/nuorb:arm; arch_check; echo WEITER')   # eigenes Image
        self.assertIn("WEITER", r.stdout)

    def test_aeltere_generation_wird_vor_jedem_anderen_schritt_geprueft(self):
        """Auch --rollback und --uninstall ändern eine ältere Installation nie (Review v0.7.8, Befund 2)."""
        haupt = INSTALL.read_text().split('if [ "${NUORB_LIB_ONLY:-}" = 1 ]; then return 0 2>/dev/null || exit 0; fi\n', 1)[1]
        zeilen = [z.strip() for z in haupt.splitlines() if z.strip() and not z.strip().startswith("#")]
        erste = next(i for i, z in enumerate(zeilen) if z.startswith("old_generation_check"))
        for schritt in ('[ "$UNINSTALL" = 1 ] && uninstall', '[ "$ROLLBACK" = 1 ] && rollback', "preflight", "backup_before_update",
                        "fetch_files", "configure", "start"):
            self.assertLess(erste, zeilen.index(schritt), schritt)
        vor = zeilen[:erste]
        self.assertEqual([z for z in vor if not z.startswith(("bootstrap", "printf", "check_docker", "old_install_check"))], [])

    def test_vorabversion_nur_ausdruecklich_auf_gleiche_oder_neuere(self):
        """v0.7.8-dev.3: Update von Vorabversion auf Vorabversion nur mit ausdrücklichem Tag, nie zurück, nie still auf ein Release."""
        faelle = [("0.7.8-dev.2", "v0.7.8-dev.3", True), ("0.7.8-dev.2", "v0.7.8-dev.2", True), ("0.7.8-dev.2", "v0.7.8-dev.10", True),
                  ("0.7.8-dev.9", "v0.7.9-dev.1", True), ("0.7.7", "v0.7.8-dev.3", True),
                  ("0.7.8-dev.3", "v0.7.8-dev.2", False), ("0.7.8-dev.3", "v0.7.7-dev.9", False), ("0.7.8-dev.3", "v0.7.7", False),
                  ("0.7.8-dev.3", "v0.7.8", False), ("0.7.8-dev.3", "", False), ("dev-0123456789ab", "v0.7.8-dev.3", False),
                  ("0.7.8-dev.3", "v0.7.8-dev.4x", False)]
        for jetzt, ziel, erlaubt in faelle:
            self.schreibe_env(f"NUORB_VERSION={jetzt}")
            vorher = self.stand()
            r = self.lauf(f'SOURCE=""; RELEASE="{ziel}"; preflight; echo WEITER')
            self.assertEqual("WEITER" in r.stdout, erlaubt, (jetzt, ziel, r.stderr))
            self.assertEqual(self.stand(), vorher)
            if not erlaubt:
                self.assertIn("Nothing was changed", r.stderr)
                rueck = ziel.startswith("v0.7") and "-dev." in ziel and ziel[-1].isdigit() and "-dev." in jetzt
                self.assertIn("--rollback" if rueck else "--switch-to-release", r.stderr, (jetzt, ziel))


class Dateien(Basis):
    def test_fehlt_eine_datei_bleibt_die_alte_installation(self):
        self.schreibe_env("COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml")
        (self.d / "compose.yaml").write_text("alt\n")
        (self.d / "control").mkdir()
        vorher = self.stand()
        (self.quelle / "sandbox/uds-relay.py").unlink()
        r = self.lauf("preflight; fetch_files; echo WEITER")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("WEITER", r.stdout)
        self.assertEqual(self.stand(), vorher)

    def test_eigene_erlaubte_ziele_bleiben(self):
        self.lauf("CODING=1; " + self.EINRICHTEN)
        f = self.d / "sandbox/egress/allowlist.txt"
        f.write_text("example.org\n")
        r = self.lauf("CODING=1; " + self.EINRICHTEN)
        self.assertEqual(f.read_text(), "example.org\n")
        self.assertEqual((self.d / "sandbox/egress/allowlist.txt.new").read_bytes(), (DOCKER / "sandbox/egress/allowlist.txt").read_bytes())
        self.assertIn("allowlist.txt.new", r.stdout)

    def test_eigene_override_datei_nie_loeschen_oder_ersetzen(self):
        self.schreibe_env("NUORB_VERSION=0.7.8")
        o = self.d / "compose.override.yaml"
        o.write_text("services: {nuorb: {cpus: 2}}\n")
        self.assertEqual(self.lauf(self.EINRICHTEN).returncode, 0)
        self.assertTrue(o.exists(), "eigene Datei gelöscht")
        self.assertIn("cpus", o.read_text())
        r = self.lauf("NAME=zwei; VOL_PREFIX=zwei; preflight; echo WEITER")
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("compose.user.yaml", r.stderr)
        o.write_text("# Written by install.sh (2026-01-01). Do not edit\n")
        self.assertEqual(self.lauf(self.EINRICHTEN).returncode, 0)
        self.assertFalse(o.exists())

    def test_fehlende_eigene_datei_meldet_sich_vorher(self):
        self.schreibe_env("COMPOSE_FILE=compose.yaml:weg.yaml")
        r = self.lauf("preflight; echo WEITER")
        self.assertIn("weg.yaml", r.stderr)
        self.assertNotIn("WEITER", r.stdout)


class Images(Basis):
    def test_richtiges_image_egal_in_welcher_reihenfolge(self):
        self.schreibe_env("NUORB_VERSION=0.7.8")
        r = self.lauf("for s in nuorb sandbox egress fehlt; do echo \"$s=$(svc_image $s)\"; done")
        self.assertIn("nuorb=ghcr.io/anarki-lnx/nuorb:0.7.8\nsandbox=ghcr.io/anarki-lnx/nuorb-sandbox:0.7.8\n"
                      "egress=ghcr.io/anarki-lnx/nuorb-egress:0.7.8\nfehlt=\n", r.stdout)
        self.assertNotIn("config --images", "\n".join(z for z in INSTALL.read_text().splitlines() if not z.startswith("#")))

    START = ('preflight; fetch_files; [ -f "$DIR/.env" ] || cp "$DIR/.env.example" "$DIR/.env"; '
             'check_image_attestation() { echo "PRUEF $1 [$2] $4"; return ${PRUEF_RC:-0}; }; start; echo "READY=$READY CODING=$CODING_READY"')

    def test_release_legt_alle_drei_digests_fest(self):
        for registry, name in (("", "ghcr.io/anarki-lnx"), ("docker.io/anarkilnx", "docker.io/anarkilnx")):
            with self.subTest(name):
                r = self.lauf(f'CODING=1; REGISTRY={registry}; fetch="$SOURCE"; preflight; fetch_files; '
                              '[ -f "$DIR/.env" ] || cp "$DIR/.env.example" "$DIR/.env"; SOURCE=""; RELEASE=v0.7.8; '
                              'check_image_attestation() { echo "PRUEF $1 [$2] $4"; }; start; echo "READY=$READY $CODING_READY"')
                self.assertEqual(r.returncode, 0, r.stderr)
                for h, n in (("aa", "nuorb"), ("55", "nuorb-sandbox"), ("ee", "nuorb-egress")):
                    self.assertIn(f"PRUEF sha256:{h * 32} [v0.7.8] {name}/{n}\n", r.stdout)
                self.assertEqual([self.env(x) for x in ("NUORB_VERSION", "NUORB_IMAGE_DIGEST", "NUORB_SANDBOX_DIGEST", "NUORB_EGRESS_DIGEST")],
                                 ["0.7.8", "@sha256:" + "aa" * 32, "@sha256:" + "55" * 32, "@sha256:" + "ee" * 32])
                self.assertIn("compose pull --quiet nuorb sandbox egress", self.docker_log())
                self.assertIn("READY=1 1", r.stdout)
        # Ein Update ohne --registry behält die Quelle
        self.lauf('SOURCE="$SOURCE"; ' + self.START)
        self.assertEqual(self.env("NUORB_REGISTRY"), "docker.io/anarkilnx")

    def test_falsche_herkunft_der_sandbox_startet_nichts(self):
        r = self.lauf('CODING=1; preflight; fetch_files; cp "$DIR/.env.example" "$DIR/.env"; SOURCE=""; RELEASE=v0.7.8; '
                      'check_image_attestation() { case "$4" in *sandbox) return 1 ;; esac; }; start; echo WEITER')
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("sandbox", r.stderr)
        self.assertNotIn("up -d", self.docker_log())

    def test_testimages_mit_herkunft_aber_ohne_git_tag(self):
        r = self.lauf("CODING=1; IMG_VERSION=0.7.8-dev.2; REGISTRY=docker.io/anarkilnx; " + self.START)
        self.assertIn(f"PRUEF sha256:{'55' * 32} [] docker.io/anarkilnx/nuorb-sandbox\n", r.stdout, r.stderr)
        self.assertEqual(self.env("NUORB_VERSION"), "0.7.8-dev.2")
        self.assertEqual(self.env("NUORB_EGRESS_DIGEST"), "@sha256:" + "ee" * 32)

    def test_eigener_build_kommt_nie_aus_dem_netz(self):
        for f in ("Dockerfile", "requirements.txt", "sandbox/Dockerfile", "sandbox/entrypoint.sh", "sandbox/gitconfig", "sandbox/sshd_config",
                  "sandbox/egress/Dockerfile", "sandbox/egress/squid.conf"):
            shutil.copy(DOCKER / f, self.quelle / f)
        for o in ("src", "app", "rootfs", "licenses", "patches"):
            (self.quelle / o).mkdir()
            (self.quelle / o / "datei").write_text(o)
        v = self.lauf("source_version").stdout.strip()
        self.assertRegex(v, r"^[0-9a-f]{12}$")
        subprocess.run(["chmod", "-R", "g+w", str(self.quelle)], check=True)
        self.assertEqual(self.lauf("source_version").stdout.strip(), v, "Rechte ändern die Version nicht")
        r = self.lauf("CODING=1; BUILD=1; preflight; build_images; " + self.START.replace("preflight; ", ""))
        self.assertIn("READY=1 CODING=1", r.stdout, r.stderr)
        self.assertEqual([self.env(x) for x in ("NUORB_REGISTRY", "NUORB_VERSION", "NUORB_PULL_POLICY", "NUORB_IMAGE_DIGEST")],
                         ["localhost", "dev-" + v, "never", ""])
        log = self.docker_log()
        for n in ("nuorb", "nuorb-sandbox", "nuorb-egress"):
            self.assertIn(f"-t localhost/{n}:dev-{v} ", log)
        self.assertNotIn(" pull ", log)
        (self.quelle / "app/datei").write_text("anders")
        self.assertNotEqual(self.lauf("source_version").stdout.strip(), v)
        # zurück auf veröffentlichte Images: die Quelle ist wieder die Vorgabe
        self.lauf('TO_RELEASE=1; CODING=1; preflight; fetch_files; SOURCE=""; RELEASE=v0.7.9; check_image_attestation() { :; }; start')
        self.assertEqual([self.env(x) for x in ("NUORB_REGISTRY", "NUORB_VERSION", "NUORB_PULL_POLICY")], ["", "0.7.9", "missing"])

    def test_testimage_mit_anderer_version_startet_nicht(self):
        for label in ("0.7.7", "", "0.7.8-dev.1"):
            self.log.unlink(missing_ok=True)
            r = self.lauf("IMG_VERSION=0.7.8-dev.2; " + self.START, FAKE_LABEL=label)
            self.assertNotIn("READY=", r.stdout, label)
            self.assertIn("not 0.7.8-dev.2", r.stderr)
            self.assertNotIn("up -d", self.docker_log())

    def test_herkunft_nur_aus_dem_eigenen_checkout(self):
        git = shutil.which("git")
        if not git:
            self.skipTest("git fehlt")
        def g(*a: str) -> str:
            return subprocess.run([git, "-C", str(self.t), "-c", "user.name=t", "-c", "user.email=t@example.org", *a], check=True,
                                  capture_output=True, text=True).stdout.strip()
        (self.quelle / "Dockerfile").write_text("FROM x\n")
        g("init", "-q")
        (self.t / ".gitignore").write_text("quelle/\n")
        g("add", ".gitignore")
        g("commit", "-qm", "fremd")
        bau = "source_version() { echo 0123456789ab; }; build_images"
        self.assertEqual(self.lauf(bau).returncode, 0)
        self.assertIn("image.revision=unknown ", self.docker_log(), "Archiv in einem fremden Checkout")
        self.log.unlink()
        g("add", "-f", "quelle/Dockerfile")
        g("commit", "-qm", "eigen")
        self.lauf(bau)
        self.assertIn(f"image.revision={g('rev-parse', 'HEAD')} ", self.docker_log())
        (self.quelle / "Dockerfile").write_text("FROM y\n")
        self.lauf(bau)
        self.assertIn("-modified ", self.docker_log())

    def test_build_fehler_vor_jeder_aenderung(self):
        text = INSTALL.read_text()
        ende = text[text.index("# ------------------------------------------------------------------ main"):]
        reihe = [ende.index(x) for x in ("\npreflight\n", "\n  build_images\n", "\nbackup_before_update\n", "\nfetch_files\n", "\nstart\n")]
        self.assertEqual(reihe, sorted(reihe))
        r = self.lauf("source_version() { echo 0123456789ab; }; build_images; echo WEITER", FAKE_BUILD_FAIL="1")
        self.assertNotIn("WEITER", r.stdout)
        self.assertEqual(self.stand(), {})


class Bereitschaft(Basis):
    def pruefe(self, **e: str) -> subprocess.CompletedProcess:
        self.schreibe_env("COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml")
        return self.lauf('CODING=1; CNAME_NOW=id-nuorb; sleep() { :; }; coding_check; echo "CODING=$CODING_READY"', **e)

    def test_abgeschottet_ist_bereit(self):
        r = self.pruefe()
        self.assertIn("CODING=1", r.stdout, r.stderr)
        self.assertNotIn("compose stop", self.docker_log())

    def test_jede_abweichung_schaltet_die_sandbox_aus(self):
        for e in ({"FAKE_NET": "false false true"}, {"FAKE_NET": "true true true"}, {"FAKE_NET": "true false <no value>"}, {"FAKE_NET": ""},
                  {"FAKE_NETS": "bridge nuorb_sandbox_internal "}, {"FAKE_NETS": ""}, {"FAKE_HEALTH": "healthy\nunhealthy\n"},
                  {"FAKE_RECHTE": "true true 10100:10100 [ALL] []"}, {"FAKE_RECHTE": "false false 10100:10100 [ALL] []"},
                  {"FAKE_RECHTE": "false true 0:0 [ALL] []"}, {"FAKE_RECHTE": "false true 10100:10100 [ALL] [NET_ADMIN]"},
                  {"FAKE_ROUTE": "1"}, {"FAKE_KEIN": "egress"}):
            with self.subTest(e):
                self.log.unlink(missing_ok=True)
                r = self.pruefe(**e)
                self.assertIn("CODING=0", r.stdout, r.stderr)
                self.assertIn("compose stop sandbox egress", self.docker_log())
                self.assertIn("stays OFF", r.stdout)

    def test_gateway_nicht_bereit_wird_genannt(self):
        r = self.pruefe(FAKE_GW="kein Proxy-Token")
        self.assertIn("CODING=0", r.stdout)
        self.assertIn("kein Proxy-Token", r.stdout)

    def test_bereit_nur_wenn_stabil(self):
        self.assertIn("JA", self.lauf('stable id-nuorb "$(run_state id-nuorb)" && echo JA').stdout)
        self.assertIn("JA", self.lauf('stable id-nuorb "$(run_state id-nuorb)" && echo JA', FAKE_RC="29").stdout,
                      "frühere Neustarts zählen nicht")
        for e in ({"FAKE_LOOP": "1"}, {"FAKE_NUORB": "unhealthy"}):
            self.assertNotIn("JA", self.lauf('stable id-nuorb "$(run_state id-nuorb)" && echo JA', **e).stdout, e)
        self.assertNotIn("JA", self.lauf('stable id-nuorb "" && echo JA').stdout)

    def test_neustartschleife_meldet_nie_bereit(self):
        self.schreibe_env("NUORB_HOSTS=192.168.1.50")
        r = self.lauf('CODING=0; IP=192.168.1.50; SOURCE="$SOURCE"; start; CNAME=id-nuorb; finish; echo "READY=$READY"', FAKE_LOOP="1")
        self.assertIn("READY=0", r.stdout, r.stderr)
        self.assertIn("NOT ready", r.stdout)
        self.assertIn("gateway slots not pinned (775): '/opt'", r.stdout)
        self.assertNotIn("   NuOrb is ready\n", r.stdout)
        self.assertNotIn("NuOrb is running", r.stdout)
        self.assertTrue(INSTALL.read_text().rstrip().endswith('[ "$READY" = 1 ] || [ "$UPDATE" = 1 ] || exit 1'))


class SicherungMitCoding(Basis):
    def setUp(self):
        super().setUp()
        self.schreibe_env("NUORB_VERSION=0.7.8", "NUORB_SANDBOX_PREFIX=p", "COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml:compose.user.yaml")
        (self.d / "compose.yaml").write_text("alt\n")
        (self.d / "compose.user.yaml").write_text("eigen alt\n")
        (self.d / "sandbox").mkdir()
        (self.d / "sandbox/compose.sandbox.yaml").write_text("overlay alt\n")
        self.vols.write_text("nuorb_data\nnuorb_state\np_coding\np_coding_pub\np_sandbox_work\np_sandbox_sock\np_sandbox_sshconf\nfremd_coding\n")

    def test_sichern_und_zurueck(self):
        r = self.lauf("backup_before_update")
        self.assertEqual(r.returncode, 0, r.stderr)
        (b,) = list((self.d / "backups").iterdir())
        for f in ("data.tar.gz", "state.tar.gz", "coding.tar.gz", "sandbox/compose.sandbox.yaml", "extra/compose.user.yaml"):
            self.assertTrue((b / f).is_file(), f)
        log = self.docker_log()
        self.assertIn("p_coding:/c:ro", log)
        self.assertNotIn("sandbox_work", log, "Projekte gehören nicht zur Sicherung")
        self.assertTrue(all("ghcr.io/anarki-lnx/nuorb:0.7.8 " in z for z in log.splitlines() if z.startswith("run ")), log)
        # das Update: anderes Overlay, Coding bleibt an
        self.schreibe_env("NUORB_VERSION=0.7.9", "NUORB_SANDBOX_PREFIX=p", "COMPOSE_FILE=compose.yaml:sandbox/compose.sandbox.yaml")
        (self.d / "sandbox/compose.sandbox.yaml").write_text("overlay neu\n")
        (self.d / "sandbox/nur-neu").write_text("")
        (self.d / "compose.user.yaml").write_text("eigen neu\n")
        r = self.lauf("rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.d / "sandbox/compose.sandbox.yaml").read_text(), "overlay alt\n")
        self.assertFalse((self.d / "sandbox/nur-neu").exists())
        self.assertEqual((self.d / "compose.user.yaml").read_text(), "eigen alt\n")
        self.assertIn("compose.user.yaml", self.env("COMPOSE_FILE") or "")
        log = self.docker_log()
        self.assertIn("tar xzf /b/coding.tar.gz", log)
        self.assertNotIn("sandbox_work", log)

    def test_beschaedigte_coding_sicherung_aendert_nichts(self):
        self.lauf("backup_before_update")
        (b,) = list((self.d / "backups").iterdir())
        (b / "coding.tar.gz").write_text("kaputt")
        vorher = self.stand()
        r = self.lauf("rollback")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.stand(), vorher)

    def test_alles_loeschen_nimmt_coding_mit_aber_nichts_fremdes(self):
        r = self.lauf("DEL_DATA=1; uninstall")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.vols.read_text(), "fremd_coding\n")

    def test_ohne_coding_wird_kein_coding_volume_angefasst(self):
        self.schreibe_env("NUORB_VERSION=0.7.8")
        self.vols.write_text("nuorb_data\nnuorb_state\nnuorb_coding\n")
        self.lauf("DEL_DATA=1; uninstall")
        self.assertEqual(self.vols.read_text(), "nuorb_coding\n")


class Zusammen(unittest.TestCase):
    def test_eine_version_fuer_alle_images(self):
        s = (DOCKER / "sandbox/compose.sandbox.yaml").read_text()
        bilder = re.findall(r"^    image: (.*)$", s, re.M)
        sb = "${NUORB_REGISTRY:-ghcr.io/anarki-lnx}/nuorb-sandbox:${NUORB_VERSION:-latest}${NUORB_SANDBOX_DIGEST:-}"
        self.assertEqual(bilder, [sb, sb, "${NUORB_REGISTRY:-ghcr.io/anarki-lnx}/nuorb-egress:${NUORB_VERSION:-latest}${NUORB_EGRESS_DIGEST:-}"])
        self.assertEqual(set(re.findall(r"^    pull_policy: (.*)$", s, re.M)), {"${NUORB_PULL_POLICY:-missing}"})

    def test_schutz_unveraendert(self):
        for f in ("compose.yaml", "sandbox/compose.sandbox.yaml"):
            t = "\n".join(z for z in (DOCKER / f).read_text().splitlines() if not z.lstrip().startswith("#"))
            for verboten in ("privileged", "docker.sock", "network_mode: host", "pid: host", "seccomp", "apparmor", "SYS_ADMIN", "devices:"):
                self.assertNotIn(verboten, t, f)
            self.assertEqual(t.count("read_only: true") >= 1, True)
            self.assertIn("no-new-privileges:true", t)
        s = (DOCKER / "sandbox/compose.sandbox.yaml").read_text()
        self.assertIn("    name: ${NUORB_SANDBOX_PREFIX:-nuorb}_sandbox_internal\n    internal: true\n    enable_ipv6: false\n", s)
        for muss in ('com.docker.network.bridge.inhibit_ipv4: "true"', 'user: "10100:10100"', 'dns: ["127.0.0.1"]'):
            self.assertIn(muss, s)

    def test_rechte_legt_der_build_fest_und_prueft_sie(self):
        d = (DOCKER / "Dockerfile").read_text()
        setzen = "RUN find /f -type d -exec chmod 0755 {} +"
        self.assertIn(setzen, d)
        self.assertLess(d.index("COPY rootfs/ /f/"), d.index(setzen))
        self.assertLess(d.index(setzen), d.index("FROM ${HERMES_IMAGE}"))
        # Den echten Befehl auf Dateien mit verschiedenen Rechten anwenden (Archiv 775/664, umask 077, normal)
        befehl = d[d.index(setzen) + 4:d.index("\n\nFROM ${HERMES_IMAGE}")].replace("\\\n", " ")
        t = Path(temp_ordner("rechte"))
        for m in (0o755, 0o775, 0o777, 0o700, 0o644, 0o664, 0o600, 0o640):
            (t / oct(m)).mkdir()
            (t / oct(m) / "datei").write_text("x")
            (t / oct(m) / "datei").chmod(m)
            (t / oct(m)).chmod(m | 0o700)
        subprocess.run(["sh", "-c", befehl.replace("/f ", f"{t} ")], check=True, timeout=30)
        for m in (0o755, 0o775, 0o777, 0o700, 0o644, 0o664, 0o600, 0o640):
            self.assertEqual((t / oct(m)).stat().st_mode & 0o777, 0o755)
            self.assertEqual((t / oct(m) / "datei").stat().st_mode & 0o777, 0o755 if m & 0o100 else 0o644, oct(m))
        self.assertLess(d.index("COPY --from=files /f/ /"), d.index("wrong owner or permissions in the image"))
        self.assertIn("/opt/nuorb/gateway-slot /etc/cont-init.d /etc/s6-overlay/s6-rc.d -xdev -type f", d, "Startskripte ausführbar")
        for p in (DOCKER / "rootfs").rglob("*"):   # die Regel des Builds gilt schon für die Quelle
            if p.is_file() and p.read_bytes()[:2] == b"#!":
                self.assertTrue(p.stat().st_mode & 0o100, p)
        self.assertIn("exit 1; fi", d[d.index("wrong owner or permissions in the image"):])

    def test_release_enthaelt_alle_dateien_fuer_coding(self):
        if REPO is None:
            self.skipTest("Workflows nur im öffentlichen Repo")
        w = (REPO / ".github/workflows/release-files.yml").read_text()
        for f in SBX:
            n = f.rsplit("/", 1)[-1]
            schritte = "\n".join(z for z in w.splitlines() if not z.lstrip().startswith("#"))
            self.assertEqual(schritte.count(n), 4, f"{n}: kopieren, Prüfsumme, Attestierung, hochladen")
            self.assertIn(f"            dist/{n}\n", w, "Attestierung")
        d = (REPO / ".github/workflows/docker.yml").read_text()
        for n in ("nuorb", "nuorb-sandbox", "nuorb-egress"):
            self.assertIn(f"subject-name: ghcr.io/anarki-lnx/{n}\n", d)
        # veröffentlicht wird nur mit der Plattformliste aus dem Versionsschritt (test_version_und_latest_im_workflow)
        schritte = d.split("\n      - ")
        for n in ("sandbox", "egress", "nuorb"):
            schritt = next(x for x in schritte if x.startswith(f"id: push_{n}\n"))
            self.assertIn("\n          platforms: ${{ steps.v.outputs.platforms }}\n          push: true\n", schritt)
        self.assertEqual((d.count("push: true"), d.count("platforms: linux/amd64\n"), d.count("platforms:")), (3, 3, 6))
        self.assertEqual(d.count("severity-cutoff: critical"), 3)
        self.assertGreater(d.index("id: push_nuorb"), d.index("id: push_egress"), "NuOrb zuletzt")
        self.assertGreater(d.index("id: push_sandbox"), d.rindex("severity-cutoff: critical"), "erst alles prüfen")

    def test_version_und_latest_im_workflow(self):
        if REPO is None or not shutil.which("bash"):
            self.skipTest("Workflows nur im öffentlichen Repo")
        w = (REPO / ".github/workflows/docker.yml").read_text()
        block = w[w.index("        name: Version and tags"):w.index("      - uses: docker/setup-qemu-action")]
        skript = re.sub(r"(?m)^ {10}", "", block[block.index("run: |\n") + 7:])
        d = Path(temp_ordner("wf"))
        for ereignis, name, dev, erwartet, latest in (
                ("push", "v0.7.8", "", "0.7.8", False), ("push", "v0.7.9", "", "0.7.9", False), ("push", "v0.7.8-rc.1", "", "0.7.8-rc.1", False),
                ("push", "v0.7.8-dev.1", "", "0.7.8-dev.1", False),
                ("workflow_dispatch", "work-next", "0.7.8-dev.1", "0.7.8-dev.1", False), ("workflow_dispatch", "main", "0.7.8", None, False),
                ("workflow_dispatch", "main", "latest", None, False), ("push", "vkaputt", "", None, False)):
            with self.subTest(name=name, dev=dev):
                out = d / "out"
                out.write_text("")
                r = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", skript], capture_output=True, text=True, timeout=30,
                                   env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(out), "GITHUB_REF_NAME": name, "DEV": dev,
                                        "EVENT": ereignis, "REF_TYPE": "tag" if ereignis == "push" else "branch"})
                text = out.read_text()
                if erwartet is None:
                    self.assertNotEqual(r.returncode, 0)
                    self.assertEqual(text, "")
                    continue
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(text.count(f":{erwartet}\n"), 6)
                self.assertEqual(text.count(":latest"), 6 if latest else 0)
                # ab v0.7.8 (Henry, 2026-12-03): nur amd64, das Image-Tag latest bleibt auf 0.7.7
                self.assertEqual([z for z in text.splitlines() if z.startswith("platforms=")], ["platforms=linux/amd64"])

    def test_testimages_nur_nach_allen_pruefungen(self):
        """Von Hand gestartet stoppt jeder rote Test die Veröffentlichung, auch die Migration. Ein Push veröffentlicht nie."""
        if REPO is None:
            self.skipTest("Workflows nur im öffentlichen Repo")
        d = (REPO / ".github/workflows/docker.yml").read_text()
        self.assertIn('on:\n  push:\n    tags: ["v*"]\n  workflow_dispatch:\n', d)
        self.assertNotIn("branches:", d)
        self.assertIn("  tests:\n    uses: ./.github/workflows/tests.yml\n  image:\n    needs: tests\n    runs-on:", d)
        t = (REPO / ".github/workflows/tests.yml").read_text()
        self.assertEqual([z.strip() for z in t.splitlines() if z.strip().startswith("continue-on-error:")],
                         ["continue-on-error: ${{ github.event_name != 'workflow_dispatch' }}"])
        self.assertNotIn("continue-on-error", d)
        migration = t[t.index("\n  migration:\n"):]
        self.assertIn("github.event_name == 'workflow_dispatch' ||", migration)
        e2e = t[t.index("\n  e2e:\n"):t.index("\n  migration:\n")]
        self.assertIn("if: github.event_name != 'push' || startsWith(github.ref, 'refs/tags/')", e2e)


if __name__ == "__main__":
    unittest.main()
