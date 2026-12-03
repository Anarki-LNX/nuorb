"""install.sh lädt nur aus einem Release und prüft gegen SHA256SUMS (audit P1.2). Mit einem nachgebauten Release-Server
auf 127.0.0.1 (latest leitet auf das Tag um, wie bei GitHub)."""
from __future__ import annotations

import hashlib
import http.server
import os
import pty
import re
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

import _ersatz
from _attest import FAKE_GH, Api, sha
from _lade import DOCKER, temp_ordner

INSTALL = next(p for p in (DOCKER / "install.sh", DOCKER.parent / "install.sh") if p.is_file())
T = temp_ordner("release")
DATEIEN = {"compose.yaml": "name: nuorb\n", "env.example": "NUORB_HOSTS=\n", "README.md": "# NuOrb\n",
           "install.sh": "#!/bin/sh\necho install\n", "ct-setup.sh": "#!/bin/sh\necho ct\n"}
PROXMOX = next((p for p in (DOCKER.parent / "proxmox", Path(os.environ.get("NUORB_TEST_PROXMOX", "/nicht/da")))
                if (p / "ct-setup.sh").is_file()), None)
API = Api()   # Attestierungen der nachgebauten Releases (ab v0.7.8 prüft install.sh sie immer, ohne gh: „gelistet“)
# Nachgebaute Attestierungen sind nicht signiert: ohne gh und ohne Terminal bricht install.sh ab (A5), hier Opt-out
API_ENV = {"NUORB_API_BASE": API.url, "NUORB_GH": "/nicht/vorhanden/gh", "NUORB_REQUIRE_ATTESTATION": "0"}


def release_anlegen(tag: str, kaputt: str | None = None) -> None:
    d = T / "srv" / "download" / tag
    d.mkdir(parents=True, exist_ok=True)
    sums = []
    for name, inhalt in DATEIEN.items():
        sums.append(f"{hashlib.sha256(inhalt.encode()).hexdigest()}  {name}")
        (d / name).write_text(inhalt + ("manipuliert\n" if name == kaputt else ""))
    (d / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    API.attestiere((d / "SHA256SUMS").read_bytes())


class Handler(http.server.SimpleHTTPRequestHandler):
    latest = "v9.9.9"

    def __init__(self, *a, **k):
        super().__init__(*a, directory=str(T / "srv"), **k)

    def do_GET(self):  # noqa: N802
        if self.path == "/latest":
            self.send_response(302)
            self.send_header("Location", f"/tag/{self.latest}")
            self.end_headers()
        elif self.path.startswith("/tag/"):
            self.send_response(200)
            self.end_headers()
        else:
            super().do_GET()

    do_HEAD = do_GET

    def log_message(self, *a):
        pass


class ReleaseDateien(unittest.TestCase):
    base: str
    httpd: http.server.ThreadingHTTPServer

    @classmethod
    def setUpClass(cls):
        release_anlegen("v9.9.9")
        release_anlegen("v9.9.8")
        release_anlegen("v9.9.7", kaputt="compose.yaml")
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def holen(self, ziel: Path, *args: str) -> subprocess.CompletedProcess:
        skript = 'INST="$1"; ZIEL="$2"; PIN="${3:-}"; set --; NUORB_LIB_ONLY=1; . "$INST"; DIR="$ZIEL"; ' \
                 '[ -n "$PIN" ] && RELEASE="$PIN"; fetch_files; echo "RELEASE=$RELEASE"'
        env = {**os.environ, "NUORB_DL_BASE": self.base, **API_ENV, "HOME": str(T), "LANG": "C.UTF-8"}
        pin = args[1] if len(args) > 1 and args[0] == "--release" else ""
        return subprocess.run(["bash", "-c", skript, "_", str(INSTALL), str(ziel), pin], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_neuestes_release_mit_pruefsummen(self):
        ziel = T / "inst1"
        r = self.holen(ziel)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("RELEASE=v9.9.9", r.stdout)
        self.assertEqual((ziel / "compose.yaml").read_text(), DATEIEN["compose.yaml"])
        self.assertEqual((ziel / ".env.example").read_text(), DATEIEN["env.example"])

    def test_festes_release(self):
        r = self.holen(T / "inst2", "--release", "v9.9.8")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("RELEASE=v9.9.8", r.stdout)

    def test_manipulierte_datei_bricht_ab(self):
        ziel = T / "inst3"
        r = self.holen(ziel, "--release", "v9.9.7")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SHA256SUMS", r.stderr + r.stdout)
        self.assertFalse((ziel / "compose.yaml").exists())
        self.assertFalse((ziel / "compose.yaml.tmp").exists())

    def test_unbekanntes_release_bricht_ab(self):
        r = self.holen(T / "inst4", "--release", "v0.0.1")
        self.assertNotEqual(r.returncode, 0)

    def bash(self, skript: str, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "NUORB_DL_BASE": self.base, **API_ENV, "HOME": str(T), "LANG": "C.UTF-8"}
        return subprocess.run(["bash", "-c", skript, "_", *args], env=env, capture_output=True, text=True, timeout=60)

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_proxmox_container_helfer(self):
        """ct-setup.sh schreibt /usr/local/lib/nuorb/release.sh für update und den ersten Start."""
        assert PROXMOX is not None
        text = (PROXMOX / "ct-setup.sh").read_text()
        a = text.index("cat > /usr/local/lib/nuorb/release.sh <<'EOF'\n") + len("cat > /usr/local/lib/nuorb/release.sh <<'EOF'\n")
        helfer = T / "release.sh"
        helfer.write_text(text[a:text.index("\nEOF\n", a)] + "\n")
        ok = self.bash('. "$1"; t=$(nuorb_release_latest); echo "TAG=$t"; nuorb_fetch_install "$t" "$2" && cat "$2"', str(helfer), str(T / "i1.sh"))
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("TAG=v9.9.9", ok.stdout)
        self.assertIn("echo install", ok.stdout)
        release_anlegen("v9.9.6", kaputt="install.sh")
        boese = self.bash('. "$1"; nuorb_fetch_install v9.9.6 "$2"', str(helfer), str(T / "i2.sh"))
        self.assertNotEqual(boese.returncode, 0)
        self.assertFalse((T / "i2.sh").exists())

    def _heredoc(self, ziel: str) -> str:
        assert PROXMOX is not None
        text = (PROXMOX / "ct-setup.sh").read_text()
        a = text.index(f"cat > {ziel} <<'EOF'\n") + len(f"cat > {ziel} <<'EOF'\n")
        return text[a:text.index("\nEOF\n", a)] + "\n"

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_lxc_update_bleibt_bei_der_vorabversion(self):
        """update im Container: eine Vorabversion bleibt ohne Angabe auf sich selbst und geht nie still auf ein (älteres) Release,
        auch nicht über NUORB_RELEASE des Hosts (Skript von v0.7.7)."""
        d = T / "lxcupd"
        (d / "bin").mkdir(parents=True, exist_ok=True)
        (d / "bin" / "id").write_text("#!/bin/sh\necho 0\n")
        (d / "bin" / "apt-get").write_text('#!/bin/sh\necho APT; exit 7\n')   # hinter der Prüfung: hier anhalten
        for f in ("id", "apt-get"):
            (d / "bin" / f).chmod(0o755)
        (d / "release.sh").write_text("")
        upd = self._heredoc("/usr/local/bin/update").replace("/root/nuorb/.env", str(d / ".env")) \
                                                     .replace("/usr/local/lib/nuorb/release.sh", str(d / "release.sh"))
        (d / "update").write_text(upd)
        self.assertIn("NUORB_UPDATE_TOOL=2", upd)
        faelle = [("0.7.8-dev.2", {}, [], True), ("0.7.8-dev.2", {}, ["--coding"], True), ("dev-0123456789ab", {}, [], False),
                  ("dev-0123456789ab", {}, ["--release", "v0.7.8-dev.3"], True), ("0.7.8-dev.2", {"NUORB_RELEASE": "v0.7.7"}, [], False),
                  ("0.7.8-dev.2", {}, ["--release", "v0.7.7"], False), ("0.7.8-dev.2", {}, ["--release", "v0.7.8-dev.3"], True),
                  ("0.7.8-dev.2", {"NUORB_RELEASE": "v0.7.8-dev.3"}, [], True), ("0.7.8-dev.2", {}, ["--switch-to-release"], True),
                  ("0.7.7", {}, [], True), ("0.7.7", {}, ["--release", "v0.7.8-dev.3"], True),
                  ("0.7.7", {}, ["--release", "v0.7.8;rm"], False), ("0.7.8-dev.2", {}, ["--release"], False)]
        for jetzt, env, args, weiter in faelle:
            (d / ".env").write_text(f"NUORB_VERSION={jetzt}\n")
            e = {**os.environ, "PATH": f"{d / 'bin'}:{os.environ['PATH']}"}
            e.pop("NUORB_RELEASE", None)
            e.update(env)
            r = subprocess.run(["bash", str(d / "update"), *args], env=e, capture_output=True, text=True, timeout=30)
            self.assertEqual("APT" in r.stdout, weiter, (jetzt, env, args, r.stdout, r.stderr))
            if weiter and "-dev." in jetzt and not env and args in ([], ["--coding"]):
                self.assertIn("stays on it", r.stdout)   # bleibt auf der installierten Vorabversion
            if not weiter:
                self.assertNotEqual(r.returncode, 0)

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_lxc_erststart_nimmt_das_tag_des_templates_unverkuerzt(self):
        """Template einer Vorabversion: v0.7.8-dev.3 bleibt v0.7.8-dev.3 (früher wurde daraus v0.7.8.3), Ungültiges bricht ab."""
        fb = self._heredoc("/usr/local/sbin/nuorb-firstboot")
        a, b = fb.index("TAG=\"\"\n"), fb.index('nuorb_fetch_install "$TAG"')
        block = fb[a:b]
        for inhalt, erwartet in (("v0.7.8-dev.3\n", "TAG=v0.7.8-dev.3"), ("v0.7.7\n", "TAG=v0.7.7"), ("", "TAG=v9.9.9"),
                                 ("v0.7.8-dev.3; rm -rf /\n", "FAILED"), ("latest\n", "FAILED")):
            f = T / "release-tpl"
            f.write_text(inhalt)
            skript = ('failed() { echo FAILED; exit 1; }; nuorb_release_latest() { echo v9.9.9; }; '
                      + block.replace("/etc/nuorb/release", str(f)) + 'echo "TAG=$TAG"')
            r = subprocess.run(["bash", "-c", skript], capture_output=True, text=True, timeout=30)
            self.assertIn(erwartet, r.stdout, (inhalt, r.stdout, r.stderr))

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_lxc_host_update_laesst_aeltere_container_unveraendert(self):
        """v0.7.8 nur Neuinstallation: das Hostskript prüft die Generation im Container, bevor es dort etwas ändert."""
        assert PROXMOX is not None
        faelle = [("0.7.7", "data", False), ("0.7.7", "data state", False), ("", "data", False), ("0.7.8", "data state", True),
                  ("0.7.8-dev.3", "data state", True), ("dev-0123456789ab", "", True), ("", "data state", True), ("", "", True),
                  ("0.8.0", "", True), ("kaputt", "data state", False)]
        for version, vols, ok in faelle:
            skript = ('set --; NUORB_LIB_ONLY=1; . "$0"; '
                      'pct() { shift 3; case "$*" in "sed "*) [ -n "$V" ] && echo "$V"; return 0 ;; '
                      '"docker volume inspect nuorb_"*) case " $VOLS " in *" ${4#nuorb_} "*) return 0 ;; esac; return 1 ;; '
                      '*) echo "UNERWARTET $*"; return 9 ;; esac; }; '
                      'ct_generation_ok 120 && echo GUT || echo ALT "$CT_VERSION"')
            env = {**os.environ, "V": version, "VOLS": vols, "LANG": "C.UTF-8", "HOME": str(T)}
            r = subprocess.run(["bash", "-c", skript, str(PROXMOX / "nuorb-lxc.sh")], env=env, capture_output=True, text=True, timeout=30)
            self.assertNotIn("UNERWARTET", r.stdout)
            self.assertEqual("GUT" in r.stdout, ok, (version, vols, r.stdout, r.stderr))
        text = (PROXMOX / "nuorb-lxc.sh").read_text()
        a = text.index("cmd_update() {")
        self.assertLess(text.index('ct_generation_ok "$id"', a), text.index('setup_ct "$id"', a))   # vor jeder Änderung

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_proxmox_host_skript(self):
        assert PROXMOX is not None
        skript = 'set --; NUORB_LIB_ONLY=1; . "$0"; RELEASE=$REL; release_file ct-setup.sh "$ZIEL" && cat "$ZIEL"'
        env = {**os.environ, "NUORB_DL_BASE": self.base, **API_ENV, "HOME": str(T), "LANG": "C.UTF-8", "ZIEL": str(T / "ct1.sh"), "REL": "v9.9.9"}
        ok = subprocess.run(["bash", "-c", skript, str(PROXMOX / "nuorb-lxc.sh")], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("echo ct", ok.stdout)
        release_anlegen("v9.9.5", kaputt="ct-setup.sh")
        env.update(ZIEL=str(T / "ct2.sh"), REL="v9.9.5")
        boese = subprocess.run(["bash", "-c", skript, str(PROXMOX / "nuorb-lxc.sh")], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(boese.returncode, 0)
        self.assertFalse((T / "ct2.sh").exists())

    def alt_pruefen(self, env_text: str) -> subprocess.CompletedProcess:
        d = T / f"alt-{abs(hash(env_text))}"
        d.mkdir(exist_ok=True)
        (d / ".env").write_text(env_text)
        skript = 'INST="$1"; D="$2"; set --; NUORB_LIB_ONLY=1; . "$INST"; DIR="$D"; old_install_check; echo WEITER'
        return self.bash(skript, str(INSTALL), str(d))

    def test_installation_von_vor_070_wird_angehalten(self):
        r = self.alt_pruefen("ALT_HOSTS=192.168.1.50\nALT_LANG=de\nTZ=Europe/Berlin\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("nuorb-umzug-0.7.0.sh", r.stderr + r.stdout)

    def test_neue_installation_laeuft_weiter(self):
        for text in ("NUORB_HOSTS=192.168.1.50\nNUORB_LANG=de\n", "TZ=Europe/Berlin\n"):
            with self.subTest(text=text):
                r = self.alt_pruefen(text)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("WEITER", r.stdout)

    def ohne_docker_path(self) -> str:
        """PATH mit allen Programmen aus /usr/bin außer docker und den Proxmox-Werkzeugen: beide Skripte halten so
        an derselben Stelle an, ohne etwas zu installieren."""
        d = T / "bin-ohne-docker"
        if not d.exists():
            d.mkdir()
            for p in Path("/usr/bin").iterdir():
                if not (p.name.startswith("docker") or p.name in ("pct", "pveam", "pvesm", "pvesh", "pveversion")):
                    (d / p.name).symlink_to(p)
        return str(d)

    def gleiches_ergebnis(self, datei: Path, name: str, args: list[str]):
        tag = "v9.9.4"
        z = T / "srv" / "download" / tag
        z.mkdir(parents=True, exist_ok=True)
        text = datei.read_text()
        self.assertIn('\nNUORB_RELEASE=""\n', text)
        (z / name).write_text(text.replace('\nNUORB_RELEASE=""\n', f'\nNUORB_RELEASE="{tag}"\n', 1))
        (z / "SHA256SUMS").write_text(f"{hashlib.sha256((z / name).read_bytes()).hexdigest()}  {name}\n")
        API.attestiere((z / "SHA256SUMS").read_bytes())
        alt = T / f"main-{name}"     # wie vom Branch main geladen: ohne Tag, nicht in einem Checkout
        alt.write_text(text)
        env = {**os.environ, "NUORB_DL_BASE": self.base, **API_ENV, "HOME": str(T), "LANG": "C.UTF-8", "TMPDIR": str(T),
               "PATH": self.ohne_docker_path()}
        vorher, Handler.latest = Handler.latest, tag
        try:
            a = subprocess.run(["bash", str(alt), *args], env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            b = subprocess.run(["bash", str(z / name), *args], env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        finally:
            Handler.latest = vorher
        self.assertEqual(a.returncode, b.returncode, a.stderr + b.stderr)
        self.assertTrue((a.stdout + a.stderr).endswith(b.stdout + b.stderr) or b.stderr.strip() in a.stderr, (a.stdout, a.stderr, b.stdout, b.stderr))
        self.assertTrue(b.stderr.strip() or b.stdout.strip(), "das Skript hat etwas ausgegeben")
        return a, b

    def test_alter_einzeiler_install_sh(self):
        a, b = self.gleiches_ergebnis(INSTALL, "install.sh", ["--yes", "--lang", "de", "--dir", str(T / "nie")])
        self.assertIn("v9.9.4", a.stdout + a.stderr)
        self.assertIn("Docker", b.stderr)
        self.assertFalse((T / "nie").exists())

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_alter_einzeiler_nuorb_lxc(self):
        assert PROXMOX is not None
        a, b = self.gleiches_ergebnis(PROXMOX / "nuorb-lxc.sh", "nuorb-lxc.sh", ["--yes", "--lang", "de"])
        self.assertIn("root", b.stderr)

    def test_skript_laedt_nichts_vom_branch(self):
        text = INSTALL.read_text()
        self.assertNotIn("raw.githubusercontent.com", text)
        self.assertNotIn("/main/", text)


if __name__ == "__main__":
    unittest.main()


# Härtung 2, Phase 6: Sicherung vor dem Update und Rückkehr (install.sh --rollback). docker ist ein Stellvertreter,
# der jeden Aufruf protokolliert; „run“ legt die Sicherungsdatei an bzw. merkt sich die Wiederherstellung.
FAKE_DOCKER = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
vol() { [ -n "${FAKE_VOLS:-}" ] || { [ -z "${FAKE_NO_STATE:-}" ] || case "$1" in *_state) return 1 ;; esac; return 0; }; [ -e "$FAKE_VOLS/$1" ]; }
case "$*" in
  "compose config")   # wie Compose: alle Dienste, NuOrb nicht zuerst
    v=$(sed -n 's/^NUORB_VERSION=//p' .env 2>/dev/null | tail -1)
    printf 'name: nuorb\nservices:\n  egress:\n    image: ghcr.io/anarki-lnx/nuorb-egress:%s\n  nuorb:\n    environment:\n      image: falsch\n    image: ghcr.io/anarki-lnx/nuorb:%s\n  sandbox:\n    image: ghcr.io/anarki-lnx/nuorb-sandbox:%s\nvolumes:\n  nuorb:\n    image: falsch\n' "$v" "$v" "$v" ;;
  *"ps -q"*) echo abc123 ;;
  "image inspect"*|*" pull "*) [ -z "${FAKE_NO_IMAGE:-}" ] || exit 1 ;;
  "run "*)
    for a in "$@"; do case "$a" in *:/b|*:/b:ro) B="${a%%:/b*}" ;; esac; done
    case "$*" in
      *"NUORB-LOCKS"*)   # Sperrenprüfung der Rückkehr: Ausgabe vorgeben (FAKE_LOCKS) oder das Skript auf echten Dateien laufen lassen
        [ -z "${FAKE_LOCKS_FAIL:-}" ] || exit 1
        if [ -n "${FAKE_SROOT:-}" ]; then s="${*: -1}"; sh -c "${s//\/s\//$FAKE_SROOT/}"
        else echo "${FAKE_LOCKS-NUORB-LOCKS gate=open dev=open}"; fi ;;
      *"tar czf /b/state.tar.gz"*) [ -z "${FAKE_STATE_FAIL:-}" ] || exit 1; echo zustand | gzip > "$B/state.tar.gz" ;;
      *"tar czf"*) [ -z "${FAKE_DATA_FAIL:-}" ] || exit 1; echo daten | gzip > "$B/data.tar.gz" ;;
      *"/b/state.tar.gz"*) echo "RESTORE-STATE $B" >> "$FAKE_LOG" ;;
      *"tar xzf"*) echo "RESTORE $B" >> "$FAKE_LOG" ;;
      *"rolled-back-"*) echo "ASIDE" >> "$FAKE_LOG" ;;
    esac ;;
  "volume inspect "*) vol "$3" || exit 1 ;;
  "volume rm "*) [ -z "${FAKE_VOL_BUSY:-}" ] || exit 1; shift 2; for v in "$@"; do rm -f "$FAKE_VOLS/$v"; done ;;
  "inspect "*) [ -z "${FAKE_OWNER_DIR:-}" ] || echo "$FAKE_OWNER_DIR" ;;
esac
exit 0
'''


class ImageDigest(unittest.TestCase):
    """A5-Rest (Runde 2): nach dem Pull per Tag prüft install.sh den Digest des Images gegen seine Attestierung aus
    docker.yml für genau dieses Tag (Bundle über die öffentliche API, gh mit --bundle) und legt ihn in der .env fest."""
    DIG = "sha256:" + "ab" * 32

    def setUp(self):
        self.api = Api()
        self.addCleanup(self.api.stop)
        self.d = Path(temp_ordner("imgpin"))
        (self.d / ".env").write_text("NUORB_VERSION=0.7.8\nNUORB_IMAGE_DIGEST=\n")
        _ersatz.schreibe(self.d / "docker", '#!/usr/bin/env bash\necho "$*" >> "$FAKE_LOG"\ncase "$*" in\n'
                         '  "compose config") printf "services:\\n  egress:\\n    image: %s\\n  nuorb:\\n    image: %s\\n" "${FAKE_EGRESS:-x/falsch:1}" "${FAKE_REF:-ghcr.io/anarki-lnx/nuorb:0.7.8}" ;;\n'
                         '  "image inspect"*) printf \'%s\\n\' $FAKE_DIGESTS ;;\nesac\n')
        (self.d / "gh").write_text(FAKE_GH)
        (self.d / "gh").chmod(0o755)
        self.gh_log = self.d / "gh.log"

    def attestiere(self, dig=DIG, repo_id=None):
        from _attest import REPO_ID, antwort
        self.api.routes[f"/repos/Anarki-LNX/nuorb/attestations/{dig}"] = (200, antwort(dig[7:], repo_id or REPO_ID))

    def lauf(self, gh=True, digests=None, **env):
        skript = (f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DIR="{self.d}"; DOCKER=("{self.d}/docker"); YES=1; '
                  f'RELEASE=v0.7.8; pin_image && echo GEPINNT')
        e = {**_ersatz.umgebung(_ersatz.werkzeuge()), "LANG": "C.UTF-8", "TMPDIR": str(self.d), "NUORB_API_BASE": self.api.url,
             "GH_CALLS": str(self.gh_log), "FAKE_LOG": str(self.d / "docker.log"),
             "FAKE_DIGESTS": " ".join(digests if digests is not None else
                                      ["anarkilnx/nuorb@sha256:" + "cd" * 32, f"ghcr.io/anarki-lnx/nuorb@{self.DIG}"]),
             "NUORB_GH": str(self.d / "gh") if gh else "/nicht/vorhanden/gh"}
        for k in ("NUORB_REQUIRE_ATTESTATION", "NUORB_LISTED_CONFIRMED"):
            e.pop(k, None)
        e.update(env)
        _ersatz.pruefe(e, self.d / "docker", im_pfad=False)
        return subprocess.run(["bash", "-c", skript], env=e, capture_output=True, text=True, timeout=60,
                              start_new_session=True)

    def digest(self):
        return re.findall(r"^NUORB_IMAGE_DIGEST=(.*)$", (self.d / ".env").read_text(), re.M)

    def test_gepruefter_digest_wird_festgelegt(self):
        self.attestiere()
        r = self.lauf()
        self.assertIn("GEPINNT", r.stdout, r.stderr)
        self.assertEqual(self.digest(), ["@" + self.DIG])
        args = self.gh_log.read_text()
        for teil in (f"attestation verify oci://ghcr.io/anarki-lnx/nuorb@{self.DIG}", "--bundle",
                     "--signer-workflow Anarki-LNX/nuorb/.github/workflows/docker.yml", "--source-ref refs/tags/v0.7.8",
                     "--deny-self-hosted-runners", "--repo Anarki-LNX/nuorb"):
            self.assertIn(teil, args)

    def test_falsche_oder_fehlende_attestierung_startet_nicht(self):
        for fall in ("gh", "404", "repo"):
            self.api.routes.clear()
            if fall != "404":
                self.attestiere(repo_id=4711 if fall == "repo" else None)
            r = self.lauf(FAKE_GH_RC="1")
            self.assertNotIn("GEPINNT", r.stdout, fall)
            self.assertIn("no valid attestation", r.stderr, fall)
            self.assertEqual(self.digest(), [""], fall)

    def test_ohne_digest_aus_ghcr_kein_start(self):
        r = self.lauf(digests=["anarkilnx/nuorb@sha256:" + "cd" * 32, "ghcr.io/anarki-lnx/nuorb@sha256:kurz"])
        self.assertNotIn("GEPINNT", r.stdout)
        self.assertIn("has no digest", r.stderr)

    def test_ohne_gh_wie_bei_sha256sums(self):
        self.attestiere()
        r = self.lauf(gh=False)                                   # --yes ohne Opt-out: Abbruch
        self.assertNotIn("GEPINNT", r.stdout)
        self.assertIn("NOT verified", r.stdout)
        self.assertEqual(self.digest(), [""])
        r = self.lauf(gh=False, NUORB_REQUIRE_ATTESTATION="0")    # Opt-out: festgelegt, mit Warnung
        self.assertIn("GEPINNT", r.stdout, r.stderr)
        self.assertEqual(self.digest(), ["@" + self.DIG])
        r = self.lauf(gh=False, NUORB_LISTED_CONFIRMED="x")       # schon bestätigt (SHA256SUMS dieses Laufs)
        self.assertIn("GEPINNT", r.stdout, r.stderr)

    def test_repository_aus_der_compose_yaml(self):
        # lokaler Rückweg-Test (tools/rollback-e2e.sh): Registry auf 127.0.0.1, Repository wie in der compose.yaml
        self.attestiere()
        lokal = "127.0.0.1:5000/nuorb"
        r = self.lauf(FAKE_REF=f"{lokal}:9.9.8", digests=[f"ghcr.io/anarki-lnx/nuorb@sha256:{'ef' * 32}", f"{lokal}@{self.DIG}"])
        self.assertIn("GEPINNT", r.stdout, r.stderr)
        self.assertEqual(self.digest(), ["@" + self.DIG])
        self.assertIn(f"oci://{lokal}@{self.DIG}", self.gh_log.read_text())
        r = self.lauf(FAKE_REF=f"{lokal}:9.9.8", digests=[f"{lokal}x@{self.DIG}"])   # nur ähnlicher Name: kein Digest
        self.assertIn("has no digest", r.stderr)

    def test_compose_haengt_den_digest_an(self):
        zeile = next(z for z in (DOCKER / "compose.yaml").read_text().splitlines() if "image:" in z and "/nuorb:" in z)
        self.assertEqual(zeile.strip(), "image: ${NUORB_REGISTRY:-ghcr.io/anarki-lnx}/nuorb:${NUORB_VERSION:-latest}${NUORB_IMAGE_DIGEST:-}")
        text = INSTALL.read_text()
        start = text[text.index("start() {"):]
        self.assertLess(start.index('set_env NUORB_IMAGE_DIGEST ""'), start.index('dc pull --quiet "${svcs[@]}"'))
        self.assertLess(start.index('dc pull --quiet "${svcs[@]}"'), start.index("&& pin_image"))
        self.assertLess(start.index("&& pin_image"), start.index("dc up -d"))


class SicherungUndRueckkehr(unittest.TestCase):
    def setUp(self):
        self.d = Path(temp_ordner("update"))
        self.log = self.d / "docker.log"
        _ersatz.schreibe(self.d / "docker", FAKE_DOCKER)
        (self.d / ".env").write_text("NUORB_VERSION=0.7.1\nNUORB_LANG=de\n")
        (self.d / "compose.yaml").write_text("name: nuorb\n# 0.7.1\n")

    def lauf(self, befehle: str) -> subprocess.CompletedProcess:
        skript = (f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DIR="{self.d}"; DOCKER=("{self.d}/docker"); YES=1; '
                  f'cd "{self.d}"; {befehle}')
        env = _ersatz.umgebung(_ersatz.werkzeuge(), FAKE_LOG=str(self.log), HOME=str(self.d), LANG="C.UTF-8")
        _ersatz.pruefe(env, self.d / "docker", im_pfad=False)
        return subprocess.run(["bash", "-c", skript], env=env, capture_output=True, text=True, timeout=60)

    def test_erstinstallation_sichert_nichts(self):
        (self.d / ".env").unlink()
        r = self.lauf("backup_before_update; echo FERTIG")
        self.assertIn("FERTIG", r.stdout, r.stderr)
        self.assertFalse((self.d / "backups").exists())

    def test_update_sichert_einstellungen_und_daten(self):
        r = self.lauf("backup_before_update")
        self.assertEqual(r.returncode, 0, r.stderr)
        (b,) = list((self.d / "backups").iterdir())
        self.assertTrue(b.name.endswith("-0.7.1"))
        for f in (".env", "compose.yaml", "data.tar.gz"):
            self.assertTrue((b / f).is_file(), f)
        self.assertEqual((self.d / "backups").stat().st_mode & 0o077, 0, "Sicherung nur für den Besitzer")
        log = self.log.read_text()
        self.assertIn("stop nuorb", log)
        self.assertIn("start nuorb", log)   # NuOrb läuft weiter, bis das Update wirklich startet
        self.assertIn("backup", (self.d / "update.log").read_text())

    def test_hoechstens_fuenf_sicherungen(self):
        for i in range(7):
            (self.d / "backups" / f"20260101-00000{i}-0.6.{i}").mkdir(parents=True)
        self.lauf("backup_before_update")
        self.assertEqual(len(list((self.d / "backups").iterdir())), 5)

    def test_rueckkehr_stellt_alte_version_und_daten_her(self):
        self.lauf("backup_before_update")
        (self.d / ".env").write_text("NUORB_VERSION=0.7.2\nNUORB_LANG=de\n")   # das Update
        (self.d / "compose.yaml").write_text("name: nuorb\n# 0.7.2\n")
        r = self.lauf("rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("NUORB_VERSION=0.7.1", (self.d / ".env").read_text())
        self.assertIn("# 0.7.1", (self.d / "compose.yaml").read_text())
        log = self.log.read_text()
        self.assertIn("RESTORE", log)
        self.assertIn("up -d", log)
        self.assertIn("rollback", (self.d / "update.log").read_text())

    def test_update_sichert_zustands_volume(self):
        r = self.lauf("backup_before_update")
        self.assertEqual(r.returncode, 0, r.stderr)
        (b,) = list((self.d / "backups").iterdir())
        self.assertTrue((b / "state.tar.gz").is_file())
        log = self.log.read_text()
        self.assertIn("nuorb_state:/s:ro", log)
        self.assertIn("--numeric-owner", log)

    def test_ohne_zustands_volume_nur_daten(self):
        r = self.lauf("FAKE_NO_STATE=1; export FAKE_NO_STATE; backup_before_update")
        self.assertEqual(r.returncode, 0, r.stderr)
        (b,) = list((self.d / "backups").iterdir())
        self.assertTrue((b / "data.tar.gz").is_file())
        self.assertFalse((b / "state.tar.gz").exists())

    def test_rueckkehr_stellt_zustand_her(self):
        self.lauf("backup_before_update")
        r = self.lauf("rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.log.read_text()
        self.assertIn("RESTORE-STATE", log)
        self.assertNotIn("ASIDE", log)

    def test_rueckkehr_vor_078_legt_zustand_beiseite(self):
        # Sicherung einer Version ohne Zustands-Volume, danach gibt es das Volume (Update auf v0.7.8)
        self.lauf("FAKE_NO_STATE=1; export FAKE_NO_STATE; backup_before_update")
        r = self.lauf("rollback")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.log.read_text()
        self.assertIn("ASIDE", log)          # beiseitegelegt, nicht gelöscht: das nächste Update migriert neu
        self.assertNotIn("RESTORE-STATE", log)
        self.assertNotIn("volume rm", log)

    def test_rueckkehr_ohne_zustandskopie_einer_neueren_version_laesst_zustand(self):
        """v0.7.8-dev.3: Der Einzeiler von v0.7.7 über einer Vorabversion sichert nur die Daten (sein Installer kennt das
        Zustands-Volume nicht). Der Rückweg darf den Zustand dieser Version dann nicht beiseitelegen: Anmeldung, Geräte und
        Heim-CA gingen sonst verloren (lokal nachgestellt)."""
        for version in ("0.7.8-dev.3", "0.7.8", "0.7.9", "dev-0123456789ab", "1.0.0"):
            (self.d / ".env").write_text(f"NUORB_VERSION={version}\nNUORB_LANG=de\n")
            for b in (self.d / "backups").glob("*") if (self.d / "backups").exists() else []:
                shutil.rmtree(b)
            self.log.write_text("")
            self.lauf("FAKE_NO_STATE=1; export FAKE_NO_STATE; backup_before_update")
            r = self.lauf("rollback")
            self.assertEqual(r.returncode, 0, r.stderr)
            log = self.log.read_text()
            self.assertNotIn("ASIDE", log, version)
            self.assertNotIn("RESTORE-STATE", log, version)
            self.assertIn("state stays", r.stdout + r.stderr, version)
        for version in ("0.7.7", "0.7.1", ""):
            self.assertNotEqual(self.lauf(f'state_era "{version}"').returncode, 0, version)

    def test_neuinstallation_mit_alten_volumes_meldet_sie(self):
        (self.d / ".env").unlink()
        r = self.lauf("leftover_volumes; echo WEITER")
        self.assertIn("WEITER", r.stdout, r.stderr)           # --yes: weitermachen, aber nicht still
        self.assertIn("nuorb_data nuorb_state", r.stdout)
        self.assertIn("docker volume rm nuorb_data nuorb_state", r.stdout)
        self.assertIn("existing volumes", (self.d / "update.log").read_text())

    def test_neuinstallation_ohne_alte_volumes_still(self):
        (self.d / ".env").unlink()
        vols = self.volumes()
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; leftover_volumes; echo WEITER')
        self.assertIn("WEITER", r.stdout, r.stderr)
        self.assertNotIn("nuorb_", r.stdout)

    def test_update_fragt_nicht_nach_alten_volumes(self):
        r = self.lauf("leftover_volumes; echo WEITER")
        self.assertIn("WEITER", r.stdout, r.stderr)
        self.assertNotIn("nuorb_state", r.stdout)

    def volumes(self, *namen):
        v = self.d / "vols"
        v.mkdir(exist_ok=True)
        for n in namen:
            (v / n).write_text("")
        return v

    def test_sicherung_scheitert_beim_zustand_bricht_ab(self):
        # Review A4: halbe Sicherung (Daten ohne Zustand) hieße Rückkehr mit nicht zusammenpassenden Ständen
        r = self.lauf("FAKE_STATE_FAIL=1; export FAKE_STATE_FAIL; backup_before_update; echo WEITER")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("WEITER", r.stdout)
        self.assertEqual(list((self.d / "backups").iterdir()), [], "halbe Sicherung bleibt nicht liegen")
        self.assertIn("start nuorb", self.log.read_text())   # NuOrb läuft wieder
        self.assertIn("backup failed", (self.d / "update.log").read_text())

    def test_sicherung_scheitert_bei_den_daten_bricht_ab(self):
        r = self.lauf("FAKE_DATA_FAIL=1; export FAKE_DATA_FAIL; backup_before_update; echo WEITER")
        self.assertNotIn("WEITER", r.stdout)
        self.assertEqual(list((self.d / "backups").iterdir()), [])

    def test_ohne_image_keine_stille_halbe_sicherung(self):
        r = self.lauf("FAKE_NO_IMAGE=1; export FAKE_NO_IMAGE; backup_before_update; echo WEITER")
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("pull", self.log.read_text())          # erst versucht, das Image zu holen
        self.assertEqual(list((self.d / "backups").iterdir()), [])

    def test_sicherung_daten_und_zustand_bei_gestopptem_container(self):
        self.lauf("backup_before_update")
        log = self.log.read_text().splitlines()
        i_stop = next(i for i, z in enumerate(log) if "stop nuorb" in z)
        i_start = next(i for i, z in enumerate(log) if "start nuorb" in z)
        tars = [i for i, z in enumerate(log) if "tar czf" in z]
        self.assertEqual(len(tars), 2)
        self.assertTrue(all(i_stop < i < i_start for i in tars), "beide Volumes zum selben Zeitpunkt")

    # Review C1: Rückkehr nie über eine gesetzte oder unklare Sperre, ohne dass vorher nichts geändert wurde
    def rollback_vorbereiten(self):
        self.lauf("backup_before_update")
        (self.d / ".env").write_text("NUORB_VERSION=0.7.2\nNUORB_LANG=de\n")   # das Update
        (self.d / "compose.yaml").write_text("name: nuorb\n# 0.7.2\n")
        self.log.write_text("")
        return (self.d / ".env").read_text(), (self.d / "compose.yaml").read_text()

    def nichts_geaendert(self, env, compose):
        self.assertEqual((self.d / ".env").read_text(), env)
        self.assertEqual((self.d / "compose.yaml").read_text(), compose)
        log = self.log.read_text()
        self.assertNotRegex(log, r"(?m)^compose (stop|down|up|start|pull)")
        self.assertNotRegex(log, r"(?m)^(RESTORE|ASIDE)")
        self.assertNotIn("tar xzf", log)
        self.assertNotIn("rm -rf", log)

    ZUSTAENDE = {
        "gate gesperrt": "NUORB-LOCKS gate=locked dev=open", "gate verloren": "NUORB-LOCKS gate=lost dev=open",
        "gate unklar": "NUORB-LOCKS gate=unclear dev=open", "geraete gesperrt": "NUORB-LOCKS gate=open dev=locked",
        "geraete verloren": "NUORB-LOCKS gate=first dev=lost", "geraete unklar": "NUORB-LOCKS gate=open dev=unclear",
        "beide": "NUORB-LOCKS gate=locked dev=locked", "Ausgabe leer": "", "Ausgabe Müll": "gate=open dev=open",
        "unbekannter Wert": "NUORB-LOCKS gate=offen dev=open", "Zusatzzeile": "NUORB-LOCKS gate=open dev=open x",
    }

    def test_rueckkehr_bricht_bei_gesetzter_oder_unklarer_sperre_ab(self):
        for name, ausgabe in self.ZUSTAENDE.items():
            with self.subTest(name):
                env, compose = self.rollback_vorbereiten()
                r = self.lauf(f"FAKE_LOCKS='{ausgabe}'; export FAKE_LOCKS; rollback")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.nichts_geaendert(env, compose)
                self.assertIn("nothing was changed", r.stderr)
                self.assertIn("nuorb_devices.py unlock --confirm", r.stdout)
                self.assertIn("docker exec -u nuorb nuorb ", r.stdout)
                self.assertIn("AI access", r.stdout)
                self.assertNotRegex(r.stdout + r.stderr, "[\u2013\u2014]")

    def test_rueckkehr_abbruch_nennt_die_sperre_deutsch(self):
        env, compose = self.rollback_vorbereiten()
        r = self.lauf("export LANG=de_DE.UTF-8; UL=de; FAKE_LOCKS='NUORB-LOCKS gate=open dev=locked'; export FAKE_LOCKS; rollback")
        self.assertEqual(r.returncode, 1)
        self.nichts_geaendert(env, compose)
        self.assertIn("Gerätesperre (devices.json.lock): locked", r.stdout)
        self.assertNotIn("send.gate", r.stdout)
        self.assertIn("KI-Zugänge", r.stdout)
        self.assertIn("Zugänge und Geräte wieder gültig", r.stdout)
        self.assertIn("es wurde nichts geändert", r.stderr)
        self.assertNotRegex(r.stdout + r.stderr, "[\u2013\u2014]")

    def test_rueckkehr_abbruch_wenn_pruefung_scheitert(self):
        for was in ("FAKE_LOCKS_FAIL=1", "FAKE_NO_IMAGE=1"):
            with self.subTest(was):
                env, compose = self.rollback_vorbereiten()
                r = self.lauf(f"{was}; export {was.split('=')[0]}; rollback")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.nichts_geaendert(env, compose)
                self.assertIn("unclear", r.stdout)

    def test_rueckkehr_geht_weiter_wenn_nichts_gesperrt_ist(self):
        for name, ausgabe in (("offen", "NUORB-LOCKS gate=open dev=open"), ("Ersteinrichtung", "NUORB-LOCKS gate=first dev=open")):
            with self.subTest(name):
                self.rollback_vorbereiten()
                r = self.lauf(f"FAKE_LOCKS='{ausgabe}'; export FAKE_LOCKS; rollback")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn("RESTORE-STATE", self.log.read_text())
                self.assertIn("NUORB_VERSION=0.7.1", (self.d / ".env").read_text())

    def test_rueckkehr_vor_078_ohne_zustands_volume_wird_nicht_geprueft(self):
        self.lauf("FAKE_NO_STATE=1; export FAKE_NO_STATE; backup_before_update")
        self.log.write_text("")
        r = self.lauf("FAKE_NO_STATE=1; export FAKE_NO_STATE; FAKE_LOCKS_FAIL=1; export FAKE_LOCKS_FAIL; rollback")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("NUORB-LOCKS", self.log.read_text())

    def test_rueckkehr_im_terminal_nur_mit_eigener_rueckfrage(self):
        # erste Antwort: die allgemeine Bestätigung. Danach die eigene Frage, Standard Nein.
        for antwort, weiter in (("j\n\n", False), ("j\nn\n", False), ("j\nj\n", True)):
            with self.subTest(antwort):
                env, compose = self.rollback_vorbereiten()
                master, slave = pty.openpty()
                try:
                    os.write(master, antwort.encode())
                    r = self.lauf(f"FAKE_LOCKS='NUORB-LOCKS gate=lost dev=open'; export FAKE_LOCKS; YES=0; "
                                  f'TTY="{os.ttyname(slave)}"; rollback')
                finally:
                    os.close(master)
                    os.close(slave)
                if weiter:
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertIn("RESTORE-STATE", self.log.read_text())
                    self.assertIn("continued despite lock", (self.d / "update.log").read_text())
                else:
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.nichts_geaendert(env, compose)

    def sperren_pruefen(self, gate=None, marke=False, geraete=None, liste=False, link=False):
        """Echte Dateien im Aufbau des Zustands-Volumes, das Prüfskript läuft darauf (Ersatz-docker, ohne Container)."""
        root = self.d / "zustand"
        shutil.rmtree(root, ignore_errors=True)
        (root / "nuorb/llmproxy").mkdir(parents=True)
        (root / "nuorb/config").mkdir(parents=True)
        if gate is not None:
            (root / "nuorb/llmproxy/send.gate").write_text("")
            (root / "nuorb/llmproxy/send.gate").chmod(gate)
        if marke:
            (root / ".send-gate").write_text("")
        if geraete is not None:
            (root / "nuorb/config/devices.json.lock").write_text("")
            (root / "nuorb/config/devices.json.lock").chmod(geraete)
        if liste:
            (root / "nuorb/config/devices.json").write_text("{}")
        if link:
            (root / "nuorb/config/devices.json.lock").unlink(missing_ok=True)
            (root / "nuorb/config/devices.json.lock").symlink_to("/nicht/da")
        r = self.lauf(f'FAKE_SROOT="{root}"; export FAKE_SROOT; lock_state IMG')
        return r.stdout.strip()

    def test_pruefskript_auf_echten_dateien(self):
        f = self.sperren_pruefen
        self.assertEqual(f(), "NUORB-LOCKS gate=first dev=open")                                  # Ersteinrichtung
        self.assertEqual(f(gate=0o600, marke=True, geraete=0o600, liste=True), "NUORB-LOCKS gate=open dev=open")
        self.assertEqual(f(gate=0o600, geraete=0o600, liste=True), "NUORB-LOCKS gate=open dev=open")   # Marke fehlte nur
        self.assertEqual(f(gate=0o400, marke=True), "NUORB-LOCKS gate=locked dev=open")
        self.assertEqual(f(gate=0o640), "NUORB-LOCKS gate=locked dev=open")                       # nicht genau 0600
        self.assertEqual(f(marke=True), "NUORB-LOCKS gate=lost dev=open")                         # Marke da, Datei weg
        self.assertEqual(f(gate=0o600, geraete=0o400, liste=True), "NUORB-LOCKS gate=open dev=locked")
        self.assertEqual(f(gate=0o600, geraete=0o600), "NUORB-LOCKS gate=open dev=lost")          # Sperrdatei ohne Liste
        self.assertEqual(f(gate=0o600, liste=True), "NUORB-LOCKS gate=open dev=open")             # Liste, noch keine Sperrdatei
        self.assertEqual(f(gate=0o600, link=True), "NUORB-LOCKS gate=open dev=unclear")           # Symlink statt Sperrdatei

    def test_rueckkehr_mit_beschaedigter_sicherung_aendert_nichts(self):
        self.lauf("backup_before_update")
        (b,) = list((self.d / "backups").iterdir())
        (b / "state.tar.gz").write_text("kaputt")
        (self.d / ".env").write_text("NUORB_VERSION=0.7.2\n")
        r = self.lauf("rollback")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("NUORB_VERSION=0.7.2", (self.d / ".env").read_text())
        self.assertNotIn("RESTORE", self.log.read_text())

    def test_alles_loeschen_ohne_terminal_nur_mit_option(self):
        vols = self.volumes("nuorb_data", "nuorb_state", "nuorb_models", "nuorb_ollama")
        (self.d / "control" / "status").mkdir(parents=True)
        (self.d / "certs").mkdir()
        (self.d / ".update-helper").mkdir()
        (self.d / "backups" / "20260101-000000-0.7.1").mkdir(parents=True)
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; DEL_DATA=1; uninstall')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p.name for p in vols.iterdir()), ["nuorb_models", "nuorb_ollama"])  # Modelle bleiben
        for f in (".env", "control", "certs", ".update-helper"):
            self.assertFalse((self.d / f).exists(), f)
        self.assertTrue((self.d / "backups" / "20260101-000000-0.7.1").is_dir(), "Sicherungen nur nach Rückfrage")
        self.assertIn("down", self.log.read_text())

    def test_alles_loeschen_mit_modellen_und_sicherungen(self):
        vols = self.volumes("nuorb_data", "nuorb_state", "nuorb_models", "nuorb_ollama")
        (self.d / "backups" / "20260101-000000-0.7.1").mkdir(parents=True)
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; DEL_DATA=1; DEL_MODELS=1; DEL_BACKUPS=1; uninstall')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(list(vols.iterdir()), [])
        self.assertFalse((self.d / "backups").exists())
        self.assertTrue((self.d / "compose.yaml").exists(), "Ordner nur nach eigener Rückfrage (--yes: bleibt)")

    def test_ohne_option_mit_yes_bleibt_alles(self):
        vols = self.volumes("nuorb_data", "nuorb_state")
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; uninstall')
        self.assertEqual(r.returncode, 0)
        self.assertEqual(len(list(vols.iterdir())), 2)
        self.assertTrue((self.d / ".env").exists())
        self.assertFalse(self.log.exists() and "volume rm" in self.log.read_text())

    def test_loeschen_meldet_volume_in_benutzung(self):
        vols = self.volumes("nuorb_data", "nuorb_state")
        r = self.lauf(f'FAKE_VOLS="{vols}"; FAKE_VOL_BUSY=1; export FAKE_VOLS FAKE_VOL_BUSY; DEL_DATA=1; uninstall')
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("nuorb_data nuorb_state", r.stderr)
        self.assertNotIn("Data deleted", r.stdout)

    def test_alles_loeschen_im_terminal(self):
        vols = self.volumes("nuorb_data", "nuorb_state", "nuorb_models")
        (self.d / "backups" / "20260101-000000-0.7.1").mkdir(parents=True)
        master, slave = pty.openpty()
        try:   # Container entfernen: j, LÖSCHEN, Modelle: n, Sicherungen: j, Ordner: n
            os.write(master, "j\nLÖSCHEN\nn\nj\nn\n".encode())
            r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; YES=0; TTY="{os.ttyname(slave)}"; uninstall')
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([p.name for p in vols.iterdir()], ["nuorb_models"])
        self.assertFalse((self.d / "backups").exists())
        self.assertFalse((self.d / ".env").exists())
        self.assertTrue((self.d / "compose.yaml").exists())

    def test_loeschoptionen_nur_mit_uninstall(self):
        r = subprocess.run(["bash", str(INSTALL), "--delete-data"], env={**os.environ, "HOME": str(self.d)},
                           capture_output=True, text=True, timeout=30)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--uninstall", r.stderr)

    def test_neuinstallation_mit_fremdem_namen_bricht_ab(self):
        # Review A4 (e): --name einer Installation in einem anderen Ordner nie übernehmen
        (self.d / ".env").unlink()
        r = self.lauf("FAKE_OWNER_DIR=/srv/andere/nuorb; export FAKE_OWNER_DIR; leftover_volumes; echo WEITER")
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("/srv/andere/nuorb", r.stderr)

    def test_neuinstallation_im_eigenen_ordner_geht(self):
        (self.d / ".env").unlink()
        r = self.lauf(f'FAKE_OWNER_DIR="{self.d}"; export FAKE_OWNER_DIR; leftover_volumes; echo WEITER')
        self.assertIn("WEITER", r.stdout, r.stderr)

    def test_zweite_instanz_beruehrt_die_erste_nie(self):
        # Review A4 (e): Sicherung und Löschen einer Instanz --name nuorb2 nur mit nuorb2_*
        vols = self.volumes("nuorb_data", "nuorb_state", "nuorb_models", "nuorb2_data", "nuorb2_state", "nuorb2_models")
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; NAME=nuorb2; VOL_PREFIX=nuorb2; backup_before_update')
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.lauf(f'FAKE_VOLS="{vols}"; export FAKE_VOLS; NAME=nuorb2; VOL_PREFIX=nuorb2; '
                      'DEL_DATA=1; DEL_MODELS=1; DEL_BACKUPS=1; uninstall')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in vols.iterdir()), ["nuorb_data", "nuorb_models", "nuorb_state"])
        for z in self.log.read_text().splitlines():
            self.assertNotRegex(z, r"(^| |-v )nuorb_(data|state|models|ollama)\b", z)

    def test_alles_loeschen_nimmt_state_mit(self):
        text = INSTALL.read_text()
        block = text[text.index("uninstall() {"):text.index("# ---", text.index("uninstall() {"))]
        self.assertIn("for v in data state", block)
        self.assertIn("volume rm", block)

    def test_rueckkehr_ohne_sicherung_bricht_ab(self):
        r = self.lauf("rollback")
        self.assertNotEqual(r.returncode, 0)


class Attestierung(unittest.TestCase):
    """verify_sums (ab v0.7.8): Attestierung von SHA256SUMS immer über die öffentliche API, ohne Anmeldung.
    Mit gh kryptografisch (--bundle), ohne gh nur „gelistet“. Keine oder falsche Attestierung: Abbruch.
    API nicht erreichbar: Warnung, mit NUORB_REQUIRE_ATTESTATION=1 Abbruch.
    Ab A5: „gelistet“ nur nach Nachfrage im Terminal oder mit NUORB_REQUIRE_ATTESTATION=0, sonst Abbruch."""

    def setUp(self):
        self.api = Api()
        self.addCleanup(self.api.stop)
        self.d = Path(temp_ordner("attest"))
        self.sums = b"x  install.sh\n"
        (self.d / "sums").write_bytes(self.sums)
        g = self.d / "bin" / "gh"
        g.parent.mkdir()
        g.write_text(FAKE_GH)
        g.chmod(0o755)
        self.gh_calls = self.d / "gh.log"

    def lauf(self, release: str, gh: str | None, require: str = "", api: str = "", tty: str = "", yes: bool = False,
             **extra) -> subprocess.CompletedProcess:
        # ohne steuerndes Terminal (eigene Sitzung); tty: Gerät, das install.sh als Terminal nehmen soll
        vor = f'TTY="{tty}"; ' if tty else ""
        skript = (f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; {vor}{"YES=1; " if yes else ""}RELEASE={release}; '
                  f'verify_sums "{self.d}/sums"; echo WEITER')
        env = {**os.environ, "LANG": "C.UTF-8", "NUORB_REQUIRE_ATTESTATION": require, "TMPDIR": str(self.d),
               "NUORB_API_BASE": api or self.api.url, "GH_CALLS": str(self.gh_calls), "FAKE_GH_RC": gh or "0",
               "NUORB_GH": str(self.d / "bin" / "gh") if gh is not None else "/nicht/vorhanden/gh", **extra}
        env.pop("NUORB_LISTED_CONFIRMED", None)
        env.update(extra)
        return subprocess.run(["bash", "-c", skript], env=env, capture_output=True, text=True, timeout=30,
                              start_new_session=True)

    def mit_antwort(self, antwort: str, **kw) -> subprocess.CompletedProcess:
        """verify_sums mit einem Pseudo-Terminal, in das vorher die Antwort getippt wurde."""
        master, slave = pty.openpty()
        try:
            os.write(master, antwort.encode() + b"\n")
            return self.lauf("v0.7.2", None, tty=os.ttyname(slave), **kw)
        finally:
            os.close(master)
            os.close(slave)

    def test_gueltige_attestierung(self):
        self.api.attestiere(self.sums)
        r = self.lauf("v0.7.2", "0")
        self.assertIn("WEITER", r.stdout)
        self.assertIn("--bundle", self.gh_calls.read_text())
        self.assertIn("--source-ref refs/tags/v0.7.2", self.gh_calls.read_text())

    def test_falsche_attestierung_bricht_ab(self):
        self.api.attestiere(self.sums)
        r = self.lauf("v0.7.2", "1")
        self.assertNotIn("WEITER", r.stdout)
        self.assertNotEqual(r.returncode, 0)

    def test_aeltere_releases_ohne_attestierung(self):
        self.assertIn("WEITER", self.lauf("v0.7.1", "1").stdout)
        self.assertEqual(self.api.calls, [])

    def test_ohne_gh_gelistet_ausser_pflicht(self):
        self.api.attestiere(self.sums)
        r = self.lauf("v0.7.2", None, "0")                      # Opt-out: weiter, aber mit Warnung
        self.assertIn("WEITER", r.stdout)
        self.assertIn("only listed", r.stdout)
        self.assertIn("NOT verified", r.stdout)
        self.assertNotIn("WEITER", self.lauf("v0.7.2", None, "1").stdout)

    def test_gelistet_ohne_terminal_bricht_ab(self):
        self.api.attestiere(self.sums)
        for kw in ({}, {"yes": True}, {"yes": True, "tty": "/dev/null"}):
            r = self.lauf("v0.7.2", None, **kw)
            self.assertNotIn("WEITER", r.stdout, kw)
            self.assertNotEqual(r.returncode, 0, kw)
            self.assertIn("NUORB_REQUIRE_ATTESTATION=0", r.stderr, kw)
            self.assertIn("only listed", r.stdout, kw)

    def test_gelistet_mit_nachfrage(self):
        self.api.attestiere(self.sums)
        r = self.mit_antwort("y")
        self.assertIn("WEITER", r.stdout, r.stderr)
        r = self.mit_antwort("")                                # Vorgabe ist Nein
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("Nothing was changed", r.stderr)
        self.assertNotIn("WEITER", self.mit_antwort("n").stdout)

    def test_bestaetigung_gilt_nur_fuer_diese_pruefsummen(self):
        self.api.attestiere(self.sums)
        self.assertIn("WEITER", self.lauf("v0.7.2", None, NUORB_LISTED_CONFIRMED=sha(self.sums)).stdout)
        self.assertNotIn("WEITER", self.lauf("v0.7.2", None, NUORB_LISTED_CONFIRMED="0" * 64).stdout)

    def test_altes_gh_wie_ohne_gh(self):
        self.api.attestiere(self.sums)
        r = self.lauf("v0.7.2", "1", FAKE_GH_OLD="1")          # altes gh würde scheitern, wird aber gar nicht gefragt
        self.assertNotIn("no valid attestation", r.stderr)
        self.assertIn("only listed", r.stdout)
        self.assertFalse(self.gh_calls.exists())
        self.assertIn("WEITER", self.lauf("v0.7.2", "1", "0", FAKE_GH_OLD="1").stdout)

    def test_ohne_attestierung_bricht_ab(self):
        for gh in (None, "0"):
            r = self.lauf("v0.7.2", gh)
            self.assertNotIn("WEITER", r.stdout, gh)
            self.assertIn("no valid attestation", r.stderr)

    def test_fremdes_repo_bricht_ab(self):
        self.api.attestiere(self.sums, repo_id=4711)
        self.assertNotIn("WEITER", self.lauf("v0.7.2", None).stdout)

    def test_api_nicht_erreichbar_nur_mit_opt_out_oder_ja(self):
        # A5: wie „gelistet“: Warnung, ohne Terminal oder mit --yes Abbruch, außer NUORB_REQUIRE_ATTESTATION=0
        weg = "http://127.0.0.1:9"
        for gh in (None, "0"):
            for kw in ({}, {"yes": True}):
                r = self.lauf("v0.7.2", gh, api=weg, **kw)
                self.assertNotIn("WEITER", r.stdout, (gh, kw))
                self.assertIn("could not be checked", r.stdout)
                self.assertIn("NOT verified", r.stdout)
                self.assertIn("Nothing was changed", r.stderr)
            r = self.lauf("v0.7.2", gh, "0", api=weg)
            self.assertIn("WEITER", r.stdout, gh)
            self.assertIn("NUORB_REQUIRE_ATTESTATION=0", r.stdout)
            self.assertNotIn("WEITER", self.lauf("v0.7.2", gh, "1", api=weg).stdout, gh)
        self.assertIn("WEITER", self.mit_antwort("j", api=weg).stdout)
        self.assertNotIn("WEITER", self.mit_antwort("", api=weg).stdout)   # Vorgabe Nein

    def test_api_fehler_wie_nicht_erreichbar(self):
        self.api.attestiere(self.sums, code=403)                 # z. B. Ratenlimit
        r = self.lauf("v0.7.2", "0")
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("could not be checked", r.stdout)
        self.assertIn("WEITER", self.lauf("v0.7.2", "0", "0").stdout)


KEY_NEU, KEY_ALT = "7F38BBB59D064DBCB3D84D725612B36462313325", "2C6106201985B60E6C7AC87323F3D4EA75716059"
ECHT_CURL = shutil.which("curl") or "/usr/bin/curl"


class GhImLxc(unittest.TestCase):
    """N1 (Runde 2): Im Proxmox-LXC holen ct-setup.sh (update, erster Start) und install.sh eine aktuelle gh aus dem
    apt-Repo von cli.github.com, Schlüssel per Fingerabdruck geprüft. Fakes für curl (nur cli.github.com), gpg, dpkg,
    apt-get und id; gh ist vorher ein altes Debian-gh, nach apt-get install ein aktuelles."""

    def setUp(self):
        self.d = Path(temp_ordner("ghlxc"))
        self.bin = self.d / "bin"
        self.bin.mkdir()
        self.root = self.d / "root"
        self.mark = self.d / "release.sh"
        self.mark.write_text("# ct-setup\n")
        self.apt = self.d / "apt.log"
        fakes = {
            "curl": f"""#!/usr/bin/env bash
case "$*" in *cli.github.com*) ;; *) exec {ECHT_CURL} "$@" ;; esac
echo "$*" >> "{self.d}/curl.log"
[ -n "${{FAKE_CURL_RC:-}}" ] && exit "$FAKE_CURL_RC"
while [ $# -gt 0 ]; do [ "$1" = -o ] && echo SCHLUESSEL > "$2"; shift; done
""",
            "gpg": """#!/usr/bin/env bash
for f in ${FAKE_FPRS-""" + KEY_NEU + " " + KEY_ALT + """}; do echo "pub:-:x:::"; echo "fpr:::::::::$f:"; echo "sub:-:y:::"; echo "fpr:::::::::SUB$f:"; done
""",
            "dpkg": '#!/usr/bin/env bash\n[ "$1" = --print-architecture ] && echo amd64\n',
            "id": '#!/usr/bin/env bash\nif [ "${1:-}" = -u ]; then echo "${FAKE_UID:-0}"; else exec /usr/bin/id "$@"; fi\n',
            "apt-get": f"""#!/usr/bin/env bash
echo "$*" >> "{self.apt}"
case "$*" in *install*gh*) [ -n "${{FAKE_APT_RC:-}}" ] && exit "$FAKE_APT_RC"; touch "{self.d}/gh-neu" ;; esac
exit 0
""",
            # vorher altes gh (ohne --source-ref), nach apt-get install das aktuelle
            "gh": f"""#!/usr/bin/env bash
if [ ! -f "{self.d}/gh-neu" ]; then export FAKE_GH_OLD=1; fi
""" + FAKE_GH.split("\n", 1)[1],
        }
        for name, text in fakes.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "LANG": "C.UTF-8", "TMPDIR": str(self.d),
                    "NUORB_GH_ROOT": str(self.root), "NUORB_LXC_MARK": str(self.mark), "GH_CALLS": str(self.d / "gh.log")}
        for k in ("NUORB_GH", "NUORB_REQUIRE_ATTESTATION", "NUORB_LISTED_CONFIRMED"):
            self.env.pop(k, None)

    def install_sh(self, befehl="lxc_ensure_gh", **env):
        skript = f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; if {befehl}; then echo rc=0; else echo "rc=$?"; fi'
        return subprocess.run(["bash", "-c", skript], env={**self.env, **env}, capture_output=True, text=True, timeout=60,
                              start_new_session=True)

    def dateien(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file()) if self.root.exists() else []

    def pruefe_faelle(self, lauf):
        """lauf(**env) -> (rc, Ausgabe). Gemeinsame Fälle für install.sh und das release.sh von ct-setup.sh."""
        rc, out = lauf()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.dateien(), ["etc/apt/keyrings/githubcli-archive-keyring.gpg",
                                          "etc/apt/preferences.d/nuorb-github-cli",
                                          "etc/apt/sources.list.d/github-cli.list"])
        # F3: von cli.github.com nur gh (500), alles andere 100: ein dist-upgrade ersetzt dort keine Systempakete
        pin = (self.root / "etc/apt/preferences.d/nuorb-github-cli").read_text()
        saetze = [b.strip().splitlines() for b in pin.split("\n\n")]
        saetze = [[z for z in b if not z.startswith("#")] for b in saetze]
        self.assertEqual(saetze, [["Package: gh", "Pin: origin cli.github.com", "Pin-Priority: 500"],
                                  ["Package: *", "Pin: origin cli.github.com", "Pin-Priority: 100"]])
        self.assertIn("signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages",
                      (self.root / "etc/apt/sources.list.d/github-cli.list").read_text())
        rc, out = lauf()                                         # jetzt aktuell: nichts mehr zu tun
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.apt.read_text().count("install"), 1)
        for env in ({"FAKE_FPRS": "DEADBEEF" * 5}, {"FAKE_FPRS": f"{KEY_NEU} {'AB' * 20}"},   # fremd oder zusätzlich
                    {"FAKE_FPRS": KEY_ALT}, {"FAKE_FPRS": ""},                                  # nur der alte, keiner
                    {"FAKE_CURL_RC": "22"}, {"FAKE_APT_RC": "100"}):
            (self.d / "gh-neu").unlink(missing_ok=True)
            shutil.rmtree(self.root, ignore_errors=True)
            self.apt.unlink(missing_ok=True)
            rc, out = lauf(**env)
            self.assertNotEqual(rc, 0, (env, out))
            self.assertEqual(self.dateien(), [], env)            # nichts halb installiert
            if "FAKE_APT_RC" not in env:
                self.assertFalse(self.apt.exists() and "install" in self.apt.read_text(), env)
            self.assertIn("install_linux.md", out, env)
        # Quelle schon da (z. B. von Hand eingerichtet), Pinning fehlt: wird nachgezogen, auch wenn gh schon passt
        (self.d / "gh-neu").touch()
        liste = self.root / "etc/apt/sources.list.d/github-cli.list"
        liste.parent.mkdir(parents=True, exist_ok=True)
        liste.write_text("deb https://cli.github.com/packages stable main\n")
        rc, out = lauf()
        self.assertEqual(rc, 0, out)
        self.assertIn("Pin-Priority: 100", (self.root / "etc/apt/preferences.d/nuorb-github-cli").read_text())

    def test_install_sh_holt_gh(self):
        def lauf(**env):
            r = self.install_sh(**env)
            m = re.search(r"rc=(\d+)", r.stdout)
            return (int(m.group(1)) if m else 99), r.stdout + r.stderr
        self.pruefe_faelle(lauf)

    def test_install_sh_nur_im_lxc_als_root(self):
        for env in ({"NUORB_LXC_MARK": str(self.d / "fehlt")}, {"FAKE_UID": "1000"}):
            r = self.install_sh(**env)
            self.assertIn("rc=1", r.stdout, env)
            self.assertFalse((self.d / "curl.log").exists(), env)
            self.assertEqual(self.dateien(), [])

    def test_update_im_alten_lxc_mit_yes(self):
        # altes update-Skript: install.sh --yes, im Container nur das alte Debian-gh. Danach volle Prüfung, keine Frage.
        api = Api()
        self.addCleanup(api.stop)
        sums = b"x  install.sh\n"
        (self.d / "sums").write_bytes(sums)
        api.attestiere(sums)
        r = self.install_sh(f'YES=1; RELEASE=v0.7.8; verify_sums "{self.d}/sums" && echo WEITER', NUORB_API_BASE=api.url)
        self.assertIn("WEITER", r.stdout, r.stderr)
        self.assertIn("attested by the NuOrb release workflow (verified)", r.stdout)
        self.assertIn("--source-ref refs/tags/v0.7.8", (self.d / "gh.log").read_text())
        # ohne LXC-Merkmal kein apt: dann wie bisher Abbruch (fail closed)
        (self.d / "gh-neu").unlink()
        shutil.rmtree(self.root)
        r = self.install_sh(f'YES=1; RELEASE=v0.7.8; verify_sums "{self.d}/sums" && echo WEITER', NUORB_API_BASE=api.url,
                            NUORB_LXC_MARK=str(self.d / "fehlt"))
        self.assertNotIn("WEITER", r.stdout)
        self.assertIn("Nothing was changed", r.stderr)

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_ct_setup_holt_gh(self):
        assert PROXMOX is not None
        text = (PROXMOX / "ct-setup.sh").read_text()
        kopf = "# ------------------------------------------------------------------ GitHub CLI"
        teil = text[text.index(kopf):text.index("# ------------------------------------------------------------------ release helper")]
        (self.d / "teil.sh").write_text("say() { printf ':: %s\\n' \"$*\"; }\nARCH=amd64\n" + teil + "echo FERTIG\n")

        def lauf(**env):
            r = subprocess.run(["bash", "-c", f'set -Eeuo pipefail; . "{self.d}/teil.sh"'],
                               env={**self.env, **env}, capture_output=True, text=True, timeout=60)
            rc = r.returncode if r.returncode or "FERTIG" in r.stdout else 98
            return rc, r.stdout + r.stderr
        self.pruefe_faelle(lauf)

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_ct_setup_sichert_gh_vor_install_sh(self):
        # Einrichtung (auch das Template) holt gh, bevor update, erster Start oder nuorb-lxc.sh install.sh --yes
        # aufrufen; fehlt gh später, holt install.sh sie selbst (Merkmal: die release.sh, die ct-setup.sh schreibt)
        assert PROXMOX is not None
        text = (PROXMOX / "ct-setup.sh").read_text()
        i = text.index("if ! ensure_gh; then")
        self.assertLess(i, text.index("cat > /usr/local/lib/nuorb/release.sh"))
        self.assertLess(i, text.index("cat > /usr/local/bin/update"))
        self.assertLess(i, text.index('if [ "$TEMPLATE" = 1 ]; then\n  say "installing the first boot service"'))
        self.assertIn('${NUORB_LXC_MARK:-/usr/local/lib/nuorb/release.sh}', INSTALL.read_text())

    @unittest.skipUnless(PROXMOX, "proxmox/ nur im öffentlichen Repo")
    def test_gleiche_schluessel_in_install_sh_und_ct_setup(self):
        assert PROXMOX is not None
        zeile = re.compile(r'^NUORB_GH_KEY_FPRS="([0-9A-F ]+)"', re.M)
        a = zeile.findall(INSTALL.read_text())
        b = zeile.findall((PROXMOX / "ct-setup.sh").read_text())
        self.assertEqual(a, [f"{KEY_NEU} {KEY_ALT}"])
        self.assertEqual(a, b)


class Abschluss(unittest.TestCase):
    """finish(): Adresse und Update-Befehl gehören zu genau dieser Installation, nie zur Standardinstallation."""

    def ausgabe(self, werte: str, env: str = "") -> str:
        d = Path(temp_ordner("abschluss"))
        (d / ".env").write_text(env)
        skript = (f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DOCKER=(true); CNAME=x; IP=192.168.1.50; ADMIN_PORT=8444; '
                  f'DIR="{d}"; {werte}; finish')
        r = subprocess.run(["bash", "-c", skript], env={**os.environ, "HOME": str(d.parent), "LANG": "C.UTF-8"},
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_adresse_bei_bind(self):
        for bind, host in (("127.0.0.1", "127.0.0.1"), ("", "192.168.1.50"), ("0.0.0.0", "192.168.1.50"),
                           ("::", "192.168.1.50"), ("::1", "[::1]"), ("[::1]", "[::1]")):
            with self.subTest(bind=bind):
                self.assertIn(f"https://{host}:8444", self.ausgabe("NAME=nuorb", f"NUORB_BIND={bind}\n"))

    def test_update_befehl(self):
        lokal = self.ausgabe('NAME=probe; SOURCE=/q; IMAGE=probe:local')
        self.assertNotIn("curl -fsSL", lokal)
        self.assertIn("--name, --dir", lokal)
        zweite = self.ausgabe('NAME=probe; DIR="$DIR/mit leer"')
        self.assertIn("| bash -s -- --name probe --dir ", zweite)
        self.assertIn("mit\\ leer", zweite)
        standard = self.ausgabe('NAME=nuorb; DIR="$HOME/nuorb"')
        self.assertRegex(standard, r"install\.sh \| bash\n")


class ZweiteInstanz(unittest.TestCase):
    """install.sh --name: compose.override.yaml benennt alle Volumes um, auch das Zustands-Volume (ab v0.7.8).
    Sonst teilten sich zwei Instanzen nuorb_state (Admin-Zugang, Geräte, Zertifikate)."""

    def test_override_benennt_state_um(self):
        d = Path(temp_ordner("zweite"))
        skript = (f'set --; NUORB_LIB_ONLY=1; . "{INSTALL}"; DIR="{d}"; NAME=nuorb2; VOL_PREFIX=nuorb2; '
                  f'SOURCE="{DOCKER}"; fetch_files')
        r = subprocess.run(["bash", "-c", skript], env={**os.environ, "HOME": str(d), "LANG": "C.UTF-8"},
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        o = (d / "compose.override.yaml").read_text()
        for v in ("data", "models", "state", "ollama"):
            self.assertIn(f"  {v}:\n    name: nuorb2_{v}\n", o)
        # jedes Volume aus compose.yaml muss im Override stehen
        import re
        comp = (DOCKER / "compose.yaml").read_text().split("\nvolumes:\n", 1)[1]
        self.assertEqual(set(re.findall(r"^  (\w+):$", comp, re.M)), {"data", "models", "state", "ollama"})
