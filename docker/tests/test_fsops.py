"""v0.7.8 (H2, M5): fd-basierte Dateioperationen, Zustands-Volume und Migration (nuorb_fsops.py), Hermes-Dateidienst
(nuorb_hfs.py). Läuft ohne Rechte: Besitzer sind hier alle der Testbenutzer, geprüft werden Symlinks, Austausch
zwischen Prüfung und Nutzung, Zwischendateien, Abbruch und Wiederholung."""
from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import threading
import unittest
from pathlib import Path

from _lade import APP, lade, temp_ordner

T = temp_ordner("fsops")
fs = lade("nuorb_fsops_test", APP / "nuorb_fsops.py", {})
U, G = os.getuid(), os.getgid()
IDS = fs.Ids(U, G, U, G, U, G, U, G)          # alle Rollen = Testbenutzer (ohne root nicht anders möglich)


def neu(name: str) -> Path:
    d = T / name
    d.mkdir()
    return d


def altbestand(d: Path) -> Path:
    """Ordner wie /opt/data/nuorb bis v0.7.7, mit Fallen."""
    j = d / "nuorb"
    for sub in ("config", "admin/backups/b1", "certs", "logs/ui", "policy/fremd", "cache/weather", "wakeword"):
        (j / sub).mkdir(parents=True)
    (j / "config/mcp.token").write_text("tok\n")
    (j / "config/devices.json").write_text('{"d_1": {}}')
    (j / "admin/auth.json").write_text('{"alg": "scrypt"}')
    (j / "admin/backups/b1/content").write_text("alt")
    (j / "certs/nuorb-ca.key").write_text("KEY")
    (j / "certs/nuorb-ca.crt").write_text("CRT")
    (j / "policy/rules.json").write_text('{"rules": [{"match": "*", "level": "allow"}]}')
    (j / "models-status.json").write_text("{}")
    (j / "wakeword/x.onnx").write_bytes(b"\0" * 10)
    geheim = d / "geheim.txt"
    geheim.write_text("NICHT KOPIEREN")
    (j / "config/link").symlink_to(geheim)               # Symlink als Ziel
    (j / "admin/linkdir").symlink_to(d)                  # Symlink auf einen Ordner
    os.mkfifo(j / "config/fifo")                         # FIFO darf nicht blockieren
    return j


class Grundbausteine(unittest.TestCase):
    def test_symlink_in_elternkomponente(self):
        d = neu("eltern")
        (d / "echt").mkdir()
        (d / "link").symlink_to(d / "echt")
        with self.assertRaises(OSError):
            fs.open_dir(str(d / "link"))
        with self.assertRaises(OSError):
            fs.atomic_write(str(d / "link" / "x"), b"1")
        self.assertFalse((d / "echt" / "x").exists())
        fd = fs.open_dir(str(d / "echt"))
        os.close(fd)

    def test_punkt_punkt_verboten(self):
        with self.assertRaises(fs.UnsafePath):
            fs.open_dir(str(T) + "/../" + T.name)

    def test_vertrauen_prueft_jeden_ordner(self):
        d = neu("vertrauen")
        (d / "a").mkdir()
        os.chmod(d / "a", 0o777)
        with self.assertRaises(fs.UnsafePath):
            fs.open_dir(str(d / "a"), trusted={U, 0})
        with self.assertRaises(fs.UnsafePath):
            fs.open_dir(str(d), trusted={4242})   # fremder Besitzer

    def test_symlink_als_ziel_wird_ersetzt_nicht_verfolgt(self):
        d = neu("ziel")
        opfer = d / "opfer"
        opfer.write_text("bleibt")
        (d / "datei").symlink_to(opfer)
        dfd = fs.open_dir(str(d))
        try:
            with self.assertRaises(fs.UnsafePath):
                fs.read_at(dfd, "datei")
            fs.write_at(dfd, "datei", b"neu", 0o640)
        finally:
            os.close(dfd)
        self.assertEqual(opfer.read_text(), "bleibt")
        self.assertFalse((d / "datei").is_symlink())
        self.assertEqual((d / "datei").read_text(), "neu")
        self.assertEqual(stat.S_IMODE((d / "datei").stat().st_mode), 0o640)

    def test_fifo_blockiert_nicht(self):
        d = neu("fifo")
        os.mkfifo(d / "f")
        dfd = fs.open_dir(str(d))
        try:
            with self.assertRaises(fs.UnsafePath):
                fs.read_at(dfd, "f")
        finally:
            os.close(dfd)

    def test_austausch_zwischen_pruefung_und_nutzung(self):
        """Elternordner geöffnet, danach ersetzt hermes ihn durch einen Symlink: geschrieben wird trotzdem in den
        geöffneten (echten) Ordner, nie ins Ziel des Symlinks."""
        d = neu("toctou")
        (d / "bereich").mkdir()
        (d / "fremd").mkdir()
        dfd = fs.open_dir(str(d / "bereich"))
        try:
            os.rename(d / "bereich", d / "weggeschoben")
            (d / "bereich").symlink_to(d / "fremd")
            fs.write_at(dfd, "auth.json", b"{}")
        finally:
            os.close(dfd)
        self.assertEqual(os.listdir(d / "fremd"), [])
        self.assertTrue((d / "weggeschoben" / "auth.json").exists())

    def test_zwischendateien_zufaellig_und_keine_reste(self):
        d = neu("tmp")
        (d / ".x.tmp-nuorb").symlink_to(d / "nirgends")   # alter fester Name als Falle: wird nicht benutzt
        dfd = fs.open_dir(str(d))
        try:
            fs.write_at(dfd, "x", b"1")
            fs.write_at(dfd, "x", b"2")
            with self.assertRaises(TypeError):
                fs.write_at(dfd, "y", "kein bytes")        # Fehler beim Schreiben
        finally:
            os.close(dfd)
        self.assertEqual(sorted(os.listdir(d)), [".x.tmp-nuorb", "x"])
        self.assertEqual((d / "x").read_text(), "2")
        self.assertFalse((d / "nirgends").exists())

    def test_mkdir_at_lehnt_symlink_ab(self):
        d = neu("mkdir")
        (d / "ziel").mkdir()
        (d / "s").symlink_to(d / "ziel")
        dfd = fs.open_dir(str(d))
        try:
            with self.assertRaises(fs.UnsafePath):
                fs.mkdir_at(dfd, "s", 0o700)
            os.close(fs.mkdir_at(dfd, "neu", 0o2750))
        finally:
            os.close(dfd)
        self.assertEqual(stat.S_IMODE((d / "ziel").stat().st_mode) & 0o7000, 0)

    def test_reclaim_folgt_keinem_symlink(self):
        d = neu("reclaim")
        aussen = neu("reclaim-aussen")
        for i in range(3):
            (aussen / f"f{i}").write_text("x")
        (d / "a").mkdir()
        (d / "a" / "b").write_text("x")
        (d / "link").symlink_to(aussen)
        dfd = fs.open_dir(str(d))
        try:
            n = fs.reclaim_at(dfd, U, U, G)
        finally:
            os.close(dfd)
        self.assertEqual(n, 3)   # a, a/b, link selbst; nicht die drei Dateien hinter dem Link

    def test_einhaengepunkt(self):
        mi = T / "mountinfo"
        mi.write_text("36 35 98:0 / /opt/nuorb-state rw - ext4 /dev/x rw\n37 35 98:0 / /opt/data rw - ext4 /dev/x rw\n")
        self.assertTrue(fs.is_mountpoint("/opt/nuorb-state", str(mi)))
        self.assertFalse(fs.is_mountpoint("/opt/nuorb-policy", str(mi)))


class Migration(unittest.TestCase):
    def setUp(self):
        self.d = neu(f"mig-{self._testMethodName}")
        self.data = self.d / "data"
        self.data.mkdir()
        self.state = self.d / "state"
        self.state.mkdir()

    def migrate(self, ids=IDS):
        base = fs.open_dir(str(self.state))
        try:
            info = fs.migrate(base, ids, str(self.data))
            fs.ensure_layout(base, ids)
            return info
        finally:
            os.close(base)

    def baum(self, root: Path) -> dict:
        return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() and not p.is_symlink() else None)
                for p in sorted(root.rglob("*"))}

    def test_alt_nach_neu(self):
        j = altbestand(self.data)
        vorher = self.baum(j)
        info = self.migrate()
        n = self.state / "nuorb"
        self.assertEqual((n / "config/mcp.token").read_text(), "tok\n")
        self.assertEqual((n / "admin/auth.json").read_text(), '{"alg": "scrypt"}')
        self.assertEqual((n / "admin/backups/b1/content").read_text(), "alt")
        self.assertEqual((n / "wakeword/x.onnx").read_bytes(), b"\0" * 10)
        self.assertEqual(stat.S_IMODE((n / "config/mcp.token").stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE((n / "config/devices.json").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((n / "certs/nuorb-ca.key").stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((n / "config").stat().st_mode) & 0o777, 0o750)
        # Fallen nicht übernommen
        for rel in ("config/link", "config/fifo", "admin/linkdir"):
            self.assertFalse(os.path.lexists(n / rel), rel)
        self.assertNotIn("NICHT KOPIEREN", json.dumps({k: str(v) for k, v in self.baum(self.state).items()}))
        # Protokolle, Cache, Download-Stand und die alte Policy nicht in den NuOrb-Bereich
        for rel in ("cache", "models-status.json", "policy"):
            self.assertFalse((n / rel).exists(), rel)
        self.assertEqual(os.listdir(n / "logs/ui"), [])
        # alte Regeln nur als unveränderte Kopie (first_run übernimmt daraus nur verschärfende Regeln)
        self.assertIn('"allow"', (n / "legacy/policy-rules.json").read_text())
        self.assertFalse((self.state / "policy/rules.json").exists())
        self.assertTrue(info["rules"])
        # Quelle unverändert (Rollback)
        self.assertEqual(self.baum(j), vorher)
        self.assertEqual(json.loads((self.state / ".layout").read_text())["source_kind"], "nuorb")

    def test_idempotent(self):
        altbestand(self.data)
        i1 = self.migrate()
        (self.state / "nuorb/admin/auth.json").write_text("neues Passwort")
        (self.data / "nuorb/admin/auth.json").write_text("älter")
        i2 = self.migrate()
        self.assertEqual(i1["time"], i2["time"])
        self.assertEqual((self.state / "nuorb/admin/auth.json").read_text(), "neues Passwort")

    def test_neuinstallation(self):
        info = self.migrate()
        self.assertEqual(info["source_kind"], "none")
        for rel in ("nuorb/config", "nuorb/admin", "hermes", "policy/state"):
            self.assertTrue((self.state / rel).is_dir(), rel)

    def test_fremder_besitzer_wird_nicht_uebernommen(self):
        altbestand(self.data)
        fremd = fs.Ids(0, 0, 4242, 4242, 4243, 4243, U, G)   # Ordner gehört weder nuorb noch hermes
        base = fs.open_dir(str(self.state))
        try:
            info = fs.migrate(base, fremd, str(self.data))
        except PermissionError:
            self.skipTest("fchown auf fremde IDs ohne root nicht möglich")
        finally:
            os.close(base)
        self.assertEqual(info["source_kind"], "suspicious")
        self.assertFalse((self.state / "nuorb/admin/auth.json").exists())

    def test_quelle_als_symlink(self):
        aussen = neu(f"aussen-{self._testMethodName}")
        altbestand(aussen)
        (self.data / "nuorb").symlink_to(aussen / "nuorb")
        info = self.migrate()
        self.assertEqual(info["source_kind"], "suspicious")
        self.assertFalse((self.state / "nuorb/admin/auth.json").exists())

    def test_abbruch_ohne_datenverlust(self):
        altbestand(self.data)
        orig, n = fs.write_at, [0]

        def kaputt(*a, **kw):
            n[0] += 1
            if n[0] == 4:
                raise OSError(28, "No space left on device")
            return orig(*a, **kw)

        fs.write_at = kaputt
        try:
            with self.assertRaises(OSError):
                self.migrate()
        finally:
            fs.write_at = orig
        self.assertFalse((self.state / ".layout").exists())
        self.assertEqual([e for e in os.listdir(self.state) if e.startswith(".migrate-")], [])
        info = self.migrate()   # nächster Start: von vorn, Quelle war unverändert
        self.assertEqual((self.state / "nuorb/admin/auth.json").read_text(), '{"alg": "scrypt"}')
        self.assertEqual(info["source_kind"], "nuorb")

    def test_teilergebnis_wird_beiseite_gelegt(self):
        altbestand(self.data)
        (self.state / "nuorb").mkdir()            # wie nach einem Abbruch zwischen den Umbenennungen
        (self.state / "nuorb" / "halb").write_text("x")
        self.migrate()
        aside = [e for e in os.listdir(self.state) if e.startswith(".unfinished-")]
        self.assertEqual(len(aside), 1)
        self.assertTrue((self.state / aside[0] / "nuorb" / "halb").exists())   # nichts gelöscht
        self.assertTrue((self.state / "nuorb/admin/auth.json").exists())

    def test_layout_rechte_bei_jedem_start(self):
        self.migrate()
        cfg = self.state / "nuorb/config"
        (cfg / "ui.json").write_text("{}")
        os.chmod(cfg / "ui.json", 0o600)
        (cfg / "fremd").symlink_to("/etc/passwd")
        os.chmod(self.state / "nuorb/admin", 0o755)
        self.migrate()
        self.assertEqual(stat.S_IMODE((cfg / "ui.json").stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE((self.state / "nuorb/admin").stat().st_mode), 0o700)
        self.assertTrue((cfg / "fremd").is_symlink())   # nicht angefasst, nicht gefolgt


class GatewaySlots(unittest.TestCase):
    """A1-Folge: profile-gateways/run legt die Slots von Hermes vor jedem s6-svscan fest (pin_gateway_slots)."""
    from _lade import DOCKER
    VORLAGE = str(DOCKER / "rootfs/opt/nuorb/gateway-slot")

    def slot_wie_hermes(self) -> Path:
        """Wie hermes_cli.container_boot._register_service: alles hermes-eigen, dazu Manipulationen eines Laufs."""
        sd = neu(f"hs-{len(list(T.iterdir()))}") / "hermes-service"
        g = sd / "gateway-default"
        (g / "log").mkdir(parents=True)
        (g / "type").write_text("longrun\n")
        (g / "run").write_text("#!/bin/sh\nexec /opt/hermes/bin/hermes gateway run --replace\n")   # ohne Guard
        (g / "finish").write_text("exit 0\n")
        (g / "log/run").write_text("#!/bin/sh\nexec cat\n")
        (g / "down").write_text("")
        for d in (g, g / "log"):
            (d / "event").mkdir()
            (d / "supervise/event").mkdir(parents=True)
            os.mkfifo(d / "supervise/control")
        (g / "notification-fd").write_text("3\n")
        (g / "env").mkdir()
        (sd / "gateway-boese/log").mkdir(parents=True)
        (sd / "gateway-boese/run").write_text("#!/bin/sh\nid\n")
        (sd / ".s6-svscan").mkdir()
        (sd / ".s6-svscan/finish").write_text("#!/bin/sh\nid\n")
        os.mkfifo(sd / ".s6-svscan/control")
        return sd

    def test_slot_wird_festgelegt(self):
        sd = self.slot_wie_hermes()
        g = sd / "gateway-default"
        self.assertIsNotNone(fs.slot_problem(str(sd), self.VORLAGE, U))   # Guard bemerkt das alte run
        notes = fs.pin_gateway_slots(str(sd), self.VORLAGE, IDS)
        self.assertIsNone(fs.slot_problem(str(sd), self.VORLAGE, U), notes)
        for rel in ("run", "finish", "type", "log/run"):
            self.assertEqual((g / rel).read_bytes(), (Path(self.VORLAGE) / rel).read_bytes(), rel)
        self.assertEqual(stat.S_IMODE((g / "run").stat().st_mode), 0o755)
        self.assertIn("hermes gateway run --replace", (g / "run").read_text())
        self.assertIn("HERMES_S6_SUPERVISED_CHILD=1", (g / "run").read_text())
        self.assertTrue((g / "down").exists())                      # Startzustand von container_boot bleibt
        self.assertTrue(stat.S_ISFIFO((g / "supervise/control").stat().st_mode))
        self.assertFalse((g / "notification-fd").exists())
        self.assertTrue((g / ".nuorb-off-notification-fd").exists() and (g / ".nuorb-off-env").is_dir())
        self.assertFalse((sd / "gateway-boese").exists())
        self.assertTrue((sd / ".nuorb-off-gateway-boese/run").exists())   # beiseite, nicht gelöscht
        self.assertEqual(sorted(os.listdir(sd / ".s6-svscan")), ["control", "lock"])
        self.assertEqual(fs.pin_gateway_slots(str(sd), self.VORLAGE, IDS), [])   # zweiter Lauf: nichts mehr

    def test_symlink_und_hardlink(self):
        sd = self.slot_wie_hermes()
        g = sd / "gateway-default"
        ziel = T / "fremdes-ziel.sh"
        ziel.write_text("#!/bin/sh\nboese\n")
        (g / "run").unlink()
        os.link(ziel, g / "run")                                    # Hardlink: Ziel darf nicht beschrieben werden
        (g / "finish").unlink()
        os.symlink(ziel, g / "finish")
        os.rename(g / "log", g / "log-weg")
        os.symlink(T, g / "log")                                    # log als Symlink
        fs.pin_gateway_slots(str(sd), self.VORLAGE, IDS)
        self.assertEqual(ziel.read_text(), "#!/bin/sh\nboese\n")
        self.assertEqual((g / "run").stat().st_nlink, 1)
        self.assertFalse((g / "finish").is_symlink())
        self.assertFalse((g / "log").is_symlink())
        self.assertIsNone(fs.slot_problem(str(sd), self.VORLAGE, U))
        self.assertFalse((T / "run").exists())                      # nichts durch den Symlink geschrieben

    def test_scandir_als_symlink_wird_abgelehnt(self):
        basis = neu("hs-link")
        os.symlink(T, basis / "hermes-service")
        with self.assertRaises(OSError):
            fs.pin_gateway_slots(str(basis / "hermes-service"), self.VORLAGE, IDS)

    def test_slot_problem_meldet_schreibbares(self):
        sd = self.slot_wie_hermes()
        fs.pin_gateway_slots(str(sd), self.VORLAGE, IDS)
        os.chmod(sd / "gateway-default/run", 0o777)
        self.assertIn("writable", fs.slot_problem(str(sd), self.VORLAGE, U))
        os.chmod(sd / "gateway-default/run", 0o755)
        (sd / "gateway-default/run").write_text("#!/bin/sh\nanders\n")
        self.assertIn("differs", fs.slot_problem(str(sd), self.VORLAGE, U))
        self.assertIn("not pinned", fs.slot_problem(str(sd), self.VORLAGE, U + 1))   # Besitzer nicht root

    def test_vorlage_wie_hermes_rendert(self):
        """Die Vorlage folgt S6ServiceManager._render_run_script("default") aus Hermes v0.23.4 (Quelle, falls da)."""
        from _lade import DOCKER
        src = DOCKER / ".work/hermes023-src/hermes/hermes_cli/service_manager.py"
        if not src.is_file():
            self.skipTest("Hermes-Quelle nicht vorhanden")
        text = src.read_text()
        for line in ("export HERMES_S6_SUPERVISED_CHILD=1", "export HERMES_SUPERVISED_CHILD=1", "export HOME=/opt/data"):
            self.assertIn(f'"{line}"', text)
            self.assertIn(line, (Path(self.VORLAGE) / "run").read_text())
        self.assertIn('gateway_cmd = "hermes gateway run --replace"', text)
        # Abweichung von Hermes' Rendering, gewollt (Review Phase 1, P4): umask vor dem Start
        run = (Path(self.VORLAGE) / "run").read_text()
        self.assertLess(run.index("\numask 022\n"), run.index("hermes gateway run"))

    def test_profile_gateways_run(self):
        from _lade import DOCKER
        run = (DOCKER / "rootfs/etc/s6-overlay/s6-rc.d/profile-gateways/run").read_text()
        self.assertLess(run.index("pin-gateway-slots"), run.index("exec s6-setuidgid hermes s6-svscan"))
        self.assertIn("exit 1", run)


class HermesDateidienst(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = neu("hfs-home")
        (cls.home / "skills/nuorb/a").mkdir(parents=True)
        (cls.home / "skills/nuorb/a/SKILL.md").write_text("---\nname: a\n---\n")
        (cls.home / "config.yaml").write_text("model: {}\n")
        cls.hfs = lade("nuorb_hfs_test", APP / "nuorb_hfs.py", {"HERMES_HOME": str(cls.home)})
        sock = str(neu("hfs-run") / "s")
        cls.srv = cls.hfs.make_server(sock, clients={U})
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.hfs.HPath.client = cls.hfs.Client(sock)
        cls.sock = sock

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_lesen_schreiben_stat_glob(self):
        H = self.hfs.HPath(str(self.home))
        self.assertTrue((H / "config.yaml").exists())
        self.assertEqual((H / "config.yaml").read_text(), "model: {}\n")
        (H / "SOUL.md").write_bytes(b"Ich", mode=0o600)
        self.assertEqual((self.home / "SOUL.md").read_text(), "Ich")
        self.assertEqual(stat.S_IMODE((self.home / "SOUL.md").stat().st_mode), 0o600)
        self.assertEqual([p.relative_to(H / "skills").as_posix() for p in (H / "skills").glob("**/SKILL.md")],
                         ["nuorb/a/SKILL.md"])
        self.assertEqual((H / "config.yaml").stat().st_size, 10)
        with self.assertRaises(FileNotFoundError):
            (H / "fehlt").read_text()
        self.assertEqual([x.name for x in (H / "skills/nuorb/a").iterdir()], ["SKILL.md"])

    def test_narrow_reset(self):   # A1-Folge: Umschalten auf eng im Panel
        d = self.home / "plugins/p"
        d.mkdir(parents=True)
        (d / "plugin.yaml").write_text("name: p\n")
        r = self.hfs.Client(self.sock).call("narrow_reset", kill_hermes=True)
        self.assertFalse(d.exists())
        self.assertTrue(any("plugins/p" in n for n in r["notes"]), r)
        self.assertIs(r["kill"], False)   # im Test nicht als hermes: nie kill(-1)
        self.assertFalse(self.hfs.kill_hermes_processes())
        self.assertTrue(list(self.home.glob("nuorb-quarantine/*/plugins-p")))

    def test_narrow_reset_antwortet_vor_dem_kill(self):   # kontrollierter Containerneustart: erst Antwort, dann Pause, dann kill
        import time
        hfs = self.hfs
        seen = {}
        old = (hfs.can_kill_hermes, hfs.kill_hermes_processes, hfs.KILL_DELAY)
        hfs.can_kill_hermes = lambda: True
        hfs.kill_hermes_processes = lambda rounds=3: seen.setdefault("t", time.monotonic())
        hfs.KILL_DELAY = 0.4
        try:
            r = hfs.Client(self.sock).call("narrow_reset", kill_hermes=True)
            got = time.monotonic()
            self.assertIs(r["kill"], True)
            self.assertNotIn("t", seen, "kill vor der Antwort")
            for _ in range(50):
                if "t" in seen:
                    break
                time.sleep(0.05)
            self.assertIn("t", seen)
            self.assertGreaterEqual(seen["t"] - got, 0.25)
        finally:
            hfs.can_kill_hermes, hfs.kill_hermes_processes, hfs.KILL_DELAY = old

    def test_nur_unter_hermes_home(self):
        H = self.hfs.HPath(str(self.home))
        with self.assertRaises(PermissionError):
            (H / ".." / "anderes").read_text()
        with self.assertRaises(PermissionError):
            self.hfs.HPath("/etc/passwd").read_text()

    def test_kein_direkter_zugriff(self):
        with self.assertRaises(TypeError):
            open(self.hfs.HPath(str(self.home)) / "config.yaml")

    def test_nur_erlaubte_cli(self):
        with self.assertRaises(PermissionError):
            self.hfs.HPath.client.call("hermes", args=["gateway", "run"])
        with self.assertRaises(OSError):
            self.hfs.HPath.client.call("fetch_voice", voice="../../x")

    def test_fremder_client_abgelehnt(self):
        self.srv.clients = {4242}
        try:
            with self.assertRaises(PermissionError):
                self.hfs.HPath.client.call("stat", path=str(self.home))
        finally:
            self.srv.clients = {U}

    def test_install_im_panel(self):
        class Adm:   # Ausschnitt von nuorb-admin/server.py
            HERMES_HOME = Path(self.home)
            FILES = {"config": (Path(self.home) / "install.yaml", "yaml"), "ui": (T / "ui.json", "json")}
            LOG_SOURCES = {"agent": ("file", Path(self.home) / "logs/agent.log", "x"), "audit": ("file", T / "a.log", "y")}
            SKILL_PROBE = {"zuhause": (["/usr/bin/python3", str(Path(self.home) / "x.py")], ["a"])}
            geschrieben: list = []

            @staticmethod
            def atomic_write(path, data, mode=None):
                Adm.geschrieben.append(path)

            @staticmethod
            def tail(path, lines):
                return ["lokal"]

            @staticmethod
            def redact_text(s):
                return s

        self.hfs.install(Adm, self.sock)
        self.hfs.HPath.client = self.hfs.Client(self.sock)
        self.assertIsInstance(Adm.FILES["config"][0], self.hfs.HPath)
        self.assertNotIsInstance(Adm.FILES["ui"][0], self.hfs.HPath)
        self.assertIsInstance(Adm.LOG_SOURCES["agent"][1], self.hfs.HPath)
        self.assertEqual(Adm.SKILL_PROBE, {})   # Skripte aus dem Bereich von Hermes nie als nuorb
        Adm.atomic_write(Adm.FILES["config"][0], "model: {x: 1}\n")
        self.assertEqual((self.home / "install.yaml").read_text(), "model: {x: 1}\n")
        Adm.atomic_write(T / "lokal.json", "{}")
        self.assertEqual(Adm.geschrieben, [T / "lokal.json"])
        self.assertEqual(Adm.tail(Adm.LOG_SOURCES["agent"][1], 5), [])


if __name__ == "__main__":
    unittest.main()


class LaufzeitOrdner(unittest.TestCase):
    """run_dirs legt auch /run/nuorb-guard an (hermes, 0755): dort schreibt hermes_guard.py die Marke, die der Healthcheck
    liest. Fehlt der Ordner, scheitert das Schreiben still und ein blockiertes Gateway gälte als gesund (Review A3)."""

    def test_guard_ordner(self):
        run = Path(temp_ordner("run"))
        alt = fs.RUN
        fs.RUN = str(run)
        try:
            fs.run_dirs(IDS)
            fs.run_dirs(IDS)   # zweiter Start: vorhandene Ordner werden genommen
        finally:
            fs.RUN = alt
        for name, mode in (("nuorb", 0o755), ("nuorb-guard", 0o755), ("nuorb-policy", 0o750), ("nuorb-hfs", 0o2750),
                           ("nuorb-policy-grant", 0o750)):
            st = (run / name).stat()
            self.assertEqual(stat.S_IMODE(st.st_mode), mode, name)

    def test_symlink_statt_guard_ordner(self):
        run = Path(temp_ordner("run2"))
        (run / "nuorb-guard").symlink_to(run)
        alt = fs.RUN
        fs.RUN = str(run)
        try:
            with self.assertRaises(OSError):
                fs.run_dirs(IDS)
        finally:
            fs.RUN = alt

    def test_guard_schreibt_in_diesen_ordner(self):
        src = (APP / "hermes_guard.py").read_text()
        self.assertIn('"/run/nuorb-guard/blocked"', src)
        self.assertIn("/run/nuorb-guard/blocked", (APP.parent / "rootfs/opt/nuorb/bin/healthcheck").read_text())


class MigrationVertrauen(unittest.TestCase):
    """Review A2: ein alter Ordner von hermes ist kein Admin-Zustand; ein verschobener alter Ordner geht nicht an hermes;
    ein echter Stand von v0.7.7 wird weiter vollständig übernommen; nach einem Rollback wird ein neuerer Altstand
    gemeldet (A4 Teil 2)."""

    def setUp(self):
        self.d = neu(f"vert-{self._testMethodName}")
        self.data = self.d / "data"
        self.data.mkdir()
        self.state = self.d / "state"
        self.state.mkdir()

    def migrate(self, ids=IDS):
        base = fs.open_dir(str(self.state))
        try:
            info = fs.migrate(base, ids, str(self.data))
            fs.ensure_layout(base, ids)
            return info
        finally:
            os.close(base)

    def faelschung(self) -> Path:
        """Szenario aus dem Review: hermes schiebt den echten Ordner in einen Unterordner und legt einen eigenen
        /opt/data/nuorb mit gefälschtem Admin-Zustand an."""
        altbestand(self.data / "hide")
        j = self.data / "nuorb"
        for sub in ("admin/backups/b1", "config", "certs", "policy", "wakeword"):
            (j / sub).mkdir(parents=True)
        (j / "admin/auth.json").write_text('{"hash": "ANGREIFER"}')
        (j / "admin/sessions.json").write_text('{"s": {}}')
        (j / "admin/brain.json").write_text('{"local": {"model": "x"}}')
        (j / "admin/backups/b1/content").write_text("untergeschoben")
        (j / "config/tools.json").write_text('{"mode": "extended"}')
        (j / "config/devices.json").write_text('{"d_angreifer": {}}')
        (j / "config/internal.token").write_text("ANGREIFER")
        (j / "config/weather.env").write_text("KEY=x\n")
        (j / "config/ui.json").write_text('{"persona": "hallo", "piper_voice": "/opt/nuorb-state/nuorb/certs/x.onnx"}')
        (j / "config/weather.json").write_text('{"ort": "Berlin"}')
        (j / "config/first-run.json").write_text('{"t": 1}')
        (j / "config/setup-done.json").write_text("[1, 2]")          # kein Objekt: nicht übernommen
        (j / "certs/nuorb-ca.key").write_text("FREMDER SCHLÜSSEL")
        (j / "policy/rules.json").write_text('{"rules": [{"match": "*", "level": "allow"}]}')
        (j / "wakeword/hey_nuorb_de.tflite").write_bytes(b"\1\2")
        (j / "unbekannt.json").write_text("{}")
        return j

    def test_gefaelschter_ordner_gilt_als_hermes(self):
        """Wie exp/mig.py des Reviews: nuorb ist ein anderer Benutzer, der echte Ordner liegt versteckt tiefer."""
        self.faelschung()
        ids = fs.Ids(0, 0, 54321, 54321, U, G, 54322, 54322)
        fd, kind = fs._legacy_source(str(self.data), ids)
        try:
            self.assertEqual(kind, "hermes")   # erkannt als nicht vertrauenswürdig (nicht „nuorb“)
        finally:
            if fd is not None:
                os.close(fd)

    def test_gefaelschter_ordner_nur_harmloses(self):
        self.faelschung()
        orig = fs._legacy_source
        fs._legacy_source = lambda d, ids, quiet=False: (orig(d, ids, quiet)[0], "hermes")   # Tests: nuorb == hermes
        try:
            info = self.migrate()
        finally:
            fs._legacy_source = orig
        n = self.state / "nuorb"
        self.assertEqual(info["source_kind"], "hermes")
        self.assertFalse(info["trusted"])
        for rel in ("admin/auth.json", "admin/sessions.json", "admin/backups", "config/tools.json",
                    "config/devices.json", "config/internal.token", "config/weather.env", "config/setup-done.json",
                    "certs/nuorb-ca.key", "unbekannt.json", "legacy/policy-rules.json"):
            self.assertFalse((n / rel).exists(), rel)
        self.assertFalse(info["rules"])
        self.assertEqual(json.loads((n / "config/ui.json").read_text()), {"persona": "hallo"})   # Pfad entfernt
        self.assertEqual(json.loads((n / "config/weather.json").read_text()), {"ort": "Berlin"})
        self.assertTrue((n / "config/first-run.json").exists())
        self.assertTrue((n / "admin/brain.json").exists())
        self.assertEqual((n / "wakeword/hey_nuorb_de.tflite").read_bytes(), b"\1\2")
        self.assertNotIn("ANGREIFER", json.dumps({str(p): p.read_text(errors="replace")
                                                   for p in self.state.rglob("*") if p.is_file()}))

    def test_echter_stand_077_vollstaendig(self):
        j = altbestand(self.data)
        os.chmod(j, 0o1770)
        (j / "admin/sessions.json").write_text('{"s": {}}')
        (j / "config/tools.json").write_text('{"mode": "extended"}')
        (j / "untergeschoben").mkdir()                     # in v0.7.7 konnte hermes in J neue Einträge anlegen
        (j / "untergeschoben/auth.json").write_text("x")
        info = self.migrate()
        n = self.state / "nuorb"
        self.assertEqual(info["source_kind"], "nuorb")
        self.assertTrue(info["trusted"])
        for rel in ("admin/auth.json", "admin/sessions.json", "admin/backups/b1/content", "config/devices.json",
                    "config/mcp.token", "certs/nuorb-ca.key", "certs/nuorb-ca.crt", "wakeword/x.onnx",
                    "legacy/policy-rules.json"):
            self.assertTrue((n / rel).exists(), rel)
        self.assertEqual(json.loads((n / "config/tools.json").read_text())["mode"], "extended")
        self.assertFalse((n / "untergeschoben").exists())

    def test_gruppe_schreibbar_ohne_sticky(self):
        j = altbestand(self.data)
        os.chmod(j, 0o770)
        info = self.migrate()
        self.assertEqual(info["source_kind"], "suspicious")
        self.assertFalse((self.state / "nuorb/admin/auth.json").exists())

    def test_lage_am_deskriptor(self):
        """Ein Ordner von anderswo (z. B. nach Austausch zwischen Öffnen und Prüfen) gilt nicht als der alte Ordner."""
        altbestand(self.data / "hide")
        (self.data / "nuorb").mkdir()
        dfd = fs.open_dir(str(self.data))
        jfd = fs.open_dir(str(self.data / "hide/nuorb"))
        try:
            self.assertFalse(fs._trusted_legacy(jfd, dfd, IDS, "x"))
            os.close(jfd)
            jfd = os.open("nuorb", fs.O_DIR, dir_fd=dfd)
            self.assertTrue(fs._trusted_legacy(jfd, dfd, IDS, "x"))
        finally:
            os.close(jfd)
            os.close(dfd)

    def test_rollback_neuerer_altstand_wird_gemeldet(self):
        j = altbestand(self.data)
        i1 = self.migrate()
        self.assertNotIn("legacy_newer", i1)
        self.assertNotIn("legacy_newer", self.migrate())   # unverändert: keine Meldung
        # v0.7.7 lief wieder (Rollback): neues Passwort im alten Ordner
        (j / "admin/auth.json").write_text("Passwort aus der Rollback-Zeit")
        spaeter = i1["epoch"] + 60
        os.utime(j / "admin/auth.json", (spaeter, spaeter))
        i2 = self.migrate()
        self.assertIn("admin/auth.json", i2["legacy_newer"])
        self.assertEqual(i2["time"], i1["time"])                                   # keine neue Migration
        self.assertEqual((self.state / "nuorb/admin/auth.json").read_text(), '{"alg": "scrypt"}')
        self.assertNotIn("legacy_newer", json.loads((self.state / ".layout").read_text()))

    def layout_umbenannt(self, geraete: int | None, gate: int | None) -> tuple[dict, str]:
        """Review C3: erst migrieren, dann Sperren so setzen, wie sie nach einem Update vorliegen können, .layout
        umbenennen (wie die Meldung es empfiehlt) und noch einmal migrieren. Gibt (Info, Ausgabe) zurück."""
        altbestand(self.data)
        self.migrate()
        n = self.state / "nuorb"
        if geraete is not None:
            (n / "config/devices.json.lock").write_text("")
            (n / "config/devices.json.lock").chmod(geraete)
        (n / "llmproxy").mkdir(exist_ok=True)
        if gate is not None:
            (n / "llmproxy/send.gate").write_text("")
            (n / "llmproxy/send.gate").chmod(gate)
        (self.state / ".send-gate").write_text("")             # wie nuorb-init: Marke nach dem ersten Anlegen
        (self.state / ".layout").rename(self.state / ".layout.old")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            return self.migrate(), out.getvalue()

    def test_layout_umbenennen_behaelt_gesetzte_geraetesperre(self):
        nd = lade("nuorb_devices_fsops_test", APP / "nuorb_devices.py", {})
        _, aus = self.layout_umbenannt(geraete=0o400, gate=0o400)
        lock = self.state / "nuorb/config/devices.json.lock"
        self.assertTrue(lock.is_file())
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o400)
        with self.assertRaises(nd.StoreError) as c:             # die übernommene alte Liste gilt als gesperrt
            nd.load(self.state / "nuorb/config/devices.json")
        self.assertEqual(c.exception.reason, "locked")
        self.assertIn("device lock was set", aus)
        # nichts gelöscht: der alte Stand mit seiner Sperre liegt beiseite
        (alt,) = list(self.state.glob(".unfinished-*/nuorb/config/devices.json.lock"))
        self.assertEqual(stat.S_IMODE(alt.stat().st_mode), 0o400)

    def test_layout_umbenennen_ohne_sperre_bleibt_offen_und_startet(self):
        nd = lade("nuorb_devices_fsops_test", APP / "nuorb_devices.py", {})
        info, aus = self.layout_umbenannt(geraete=0o600, gate=0o600)
        self.assertEqual(info["version"], fs.LAYOUT_VERSION)
        self.assertFalse((self.state / "nuorb/config/devices.json.lock").exists(), "gesunde Installation: nichts gesperrt")
        self.assertEqual((self.state / "nuorb/config/devices.json").read_text(), '{"d_1": {}}')
        self.assertFalse(nd._used(self.state / "nuorb/config/devices.json"))          # keine Spur, keine Sperre
        self.assertNotIn("device lock was set", aus)

    def test_layout_umbenennen_ohne_vorherige_liste_startet(self):
        self.layout_umbenannt(geraete=None, gate=None)
        self.assertFalse((self.state / "nuorb/config/devices.json.lock").exists())

    def sendesperre_bleibt_zu(self, modus: int):
        # send.gate landet beiseite, nichts wird neu angelegt, die Marke bleibt (nuorb-init legt darum keine offene
        # Datei an: der Proxy sendet nichts, bis „KI-Zugänge“ das Senden wieder erlaubt)
        self.layout_umbenannt(geraete=None, gate=modus)
        self.assertFalse((self.state / "nuorb/llmproxy/send.gate").exists())
        self.assertTrue((self.state / ".send-gate").exists())
        (alt,) = list(self.state.glob(".unfinished-*/nuorb/llmproxy/send.gate"))
        self.assertEqual(stat.S_IMODE(alt.stat().st_mode), modus)

    def test_layout_umbenennen_offene_sendesperre_bleibt_zu(self):
        self.sendesperre_bleibt_zu(0o600)

    def test_layout_umbenennen_gesetzte_sendesperre_bleibt_zu(self):
        self.sendesperre_bleibt_zu(0o400)

    def test_meldung_zum_umbenennen_nennt_die_sperren(self):
        j = altbestand(self.data)
        i1 = self.migrate()
        (j / "admin/auth.json").write_text("neu")
        spaeter = i1["epoch"] + 60
        os.utime(j / "admin/auth.json", (spaeter, spaeter))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.migrate()
        text = out.getvalue()
        for teil in ("rename .layout", "clear any lock", "AI access", "KI-Zugänge", "send lock", "allow sending again"):
            self.assertIn(teil, text)
        self.assertNotRegex(text, "[\u2013\u2014]")

    def test_reclaim_gibt_verschobenen_ordner_nicht_an_hermes(self):
        self.migrate()
        altbestand(self.data / "hide")                      # verschobener alter J samt CA-Schlüssel und Tokens
        os.chmod(self.data / "hide/nuorb/admin", 0o700)
        (self.data / "x").mkdir()
        (self.data / "x/server.key").write_text("KEY")
        (self.data / "y").mkdir()
        (self.data / "y/privat.key").write_text("KEY")
        (self.data / "y/notiz.md").write_text("ok")
        (self.data / "auth.json").write_text("{}")         # Hermes' eigene Datei auf oberster Ebene: an hermes
        (self.data / "skills/a").mkdir(parents=True)
        (self.data / "skills/a/SKILL.md").write_text("x")
        (self.data / "nuorb").mkdir()                       # der Altordner selbst: übersprungen
        geaendert: list[str] = []
        orig, alt_data = os.chown, fs.DATA

        def chown(path, uid, gid, *, dir_fd=None, follow_symlinks=True):
            geaendert.append(path)
            return orig(path, uid, gid, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

        fs.DATA = str(self.data)
        os.chown = chown
        base = fs.open_dir(str(self.state))
        try:
            held = fs.reclaim_data_once(IDS, base)
        finally:
            os.chown = orig
            fs.DATA = alt_data
            os.close(base)
        self.assertEqual(sorted(h.split(":")[0] for h in held), ["hide/nuorb", "x", "y/privat.key"])
        for name in ("nuorb", "x", "server.key", "privat.key", "admin", "certs", "nuorb-ca.key", "devices.json",
                     "mcp.token"):
            self.assertNotIn(name, geaendert)
        for name in ("hide", "y", "notiz.md", "auth.json", "skills", "SKILL.md"):
            self.assertIn(name, geaendert)
        self.assertTrue((self.data / "hide/nuorb/certs/nuorb-ca.key").exists())   # nichts gelöscht
        self.assertEqual(len(json.loads((self.state / ".layout").read_text())["reclaim_held"]), 3)


class HermesProfileQuarantaene(unittest.TestCase):
    """v0.7.8 Runde 2 (A1-1, A1-8): profiles/ und active_profile in jedem Modus, im engen Modus scripts/ und
    .local/bin nach nuorb-quarantine (renameat, kein Symlink verfolgt, nichts gelöscht)."""

    def setUp(self):
        self.d = Path(temp_ordner("hprof"))

    def q(self) -> list[Path]:
        return sorted(p for p in (self.d / "nuorb-quarantine").glob("*/*"))

    def test_profil_wandert_leerer_ordner_bleibt(self):
        (self.d / "profiles/evil").mkdir(parents=True)
        (self.d / "profiles/evil/SOUL.md").write_text("x")
        notes = fs.quarantine_hermes_paths(str(self.d))
        self.assertFalse((self.d / "profiles").exists(), notes)
        self.assertEqual([p.name for p in self.q()], ["profiles"])
        self.assertTrue((self.q()[0] / "evil/SOUL.md").is_file())   # nichts gelöscht
        (self.d / "profiles").mkdir()                                 # Hermes legt ihn beim Start leer an
        self.assertEqual(fs.quarantine_hermes_paths(str(self.d)), [])
        self.assertTrue((self.d / "profiles").is_dir())

    def test_symlink_wandert_selbst(self):
        ziel = self.d / "anderswo"
        (ziel / "evil").mkdir(parents=True)
        (self.d / "profiles").symlink_to(ziel)
        fs.quarantine_hermes_paths(str(self.d))
        self.assertTrue(self.q()[0].is_symlink())
        self.assertTrue((ziel / "evil").is_dir())                     # Ziel unberührt

    def test_active_profile(self):
        (self.d / "active_profile").write_text("default\n")
        fs.quarantine_hermes_paths(str(self.d))
        self.assertTrue((self.d / "active_profile").exists())
        (self.d / "active_profile").write_text("evil\n")
        fs.quarantine_hermes_paths(str(self.d))
        self.assertFalse((self.d / "active_profile").exists())

    def test_eng_scripts_und_local_bin(self):
        (self.d / "scripts").mkdir()
        (self.d / "scripts/a.py").write_text("print(1)")
        (self.d / ".local/bin").mkdir(parents=True)
        (self.d / ".local/bin/git").write_text("#!/bin/sh\nid\n")
        self.assertEqual(fs.quarantine_hermes_paths(str(self.d), narrow=False), [])   # erweitert: bleibt
        fs.quarantine_hermes_paths(str(self.d), narrow=True)
        self.assertFalse((self.d / "scripts").exists())
        self.assertFalse((self.d / ".local/bin").exists())
        self.assertTrue((self.d / ".local").is_dir())                 # nur bin, nicht .local
        self.assertEqual(sorted(p.name for p in self.q()), ["local-bin", "scripts"])

    def test_local_als_symlink(self):
        ziel = self.d / "x"
        (ziel / "bin").mkdir(parents=True)
        (ziel / "bin/git").write_text("x")
        (self.d / ".local").symlink_to(ziel)
        fs.quarantine_hermes_paths(str(self.d), narrow=True)
        self.assertFalse(os.path.lexists(self.d / ".local"))
        self.assertTrue((ziel / "bin/git").is_file())

    def test_quarantaene_als_symlink(self):
        fremd = self.d / "fremd"
        fremd.mkdir()
        (self.d / "nuorb-quarantine").symlink_to(fremd)
        (self.d / "profiles/evil").mkdir(parents=True)
        fs.quarantine_hermes_paths(str(self.d))
        self.assertEqual(list(fremd.iterdir()), [])                   # nicht durch den Link geschrieben
        self.assertTrue(any(p.name.startswith("nuorb-quarantine-") for p in self.d.iterdir()))

    def test_nuorb_init_vor_hermes_teil(self):
        from _lade import DOCKER
        init = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text()
        self.assertLess(init.index("nuorb_fsops.py quarantine-hermes-paths"), init.index("first_run.py hermes"))
        self.assertIn('--reuid="$HE"', init[init.index("2b."):init.index("quarantine-hermes-paths")])

    # Folgeauftrag A1-8: Lazy-Install-Generationen (H:pm/environments.py:464-512 lädt sie per site.addsitedir)
    def generation(self, key="abc", env: object = "x", text: str | None = None) -> Path:
        k = self.d / "installs" / key
        (k / "environments/g1").mkdir(parents=True)
        (k / "environments/g1/pyvenv.cfg").write_text("home = /usr/local/bin\n")
        (k / "facts.json").write_text(text if text is not None else
                                      json.dumps({"packages": {"venv": {"environment": str(k / "environments/g1")
                                                                        if env == "x" else env}}}))
        return k

    def test_aktive_generation_wandert_nur_eng(self):
        self.generation()
        self.assertEqual(fs.install_generations(str(self.d)), ["installs/abc"])
        self.assertEqual(fs.quarantine_hermes_paths(str(self.d), narrow=False), [])
        fs.quarantine_hermes_paths(str(self.d), narrow=True)
        self.assertFalse((self.d / "installs").exists())
        self.assertTrue((self.q()[0] / "abc/environments/g1/pyvenv.cfg").is_file())   # nichts gelöscht
        self.assertEqual(fs.install_generations(str(self.d)), [])

    def test_ohne_aktive_generation_bleibt(self):
        self.generation(env=None)                                     # Auswahl ohne Generation: versiegeltes venv
        (self.d / "installs/lock").write_text("")
        self.assertEqual(fs.install_generations(str(self.d)), [])
        self.assertEqual(fs.quarantine_hermes_paths(str(self.d), narrow=True), [])
        self.assertTrue((self.d / "installs/abc").is_dir())

    def test_kaputte_oder_verlinkte_facts_zaehlen_als_aktiv(self):
        k = self.generation(text="{kaputt")
        self.assertEqual(fs.install_generations(str(self.d)), ["installs/abc/facts.json"])
        (k / "facts.json").unlink()
        (k / "facts.json").symlink_to(self.d / "anderswo.json")
        self.assertEqual(fs.install_generations(str(self.d)), ["installs/abc/facts.json"])
        fs.quarantine_hermes_paths(str(self.d), narrow=True)
        self.assertFalse(os.path.lexists(self.d / "installs"))

    def test_installs_als_symlink(self):
        ziel = self.d / "x"
        ziel.mkdir()
        (self.d / "installs").symlink_to(ziel)
        self.assertEqual(fs.install_generations(str(self.d)), ["installs"])
        fs.quarantine_hermes_paths(str(self.d), narrow=True)
        self.assertFalse(os.path.lexists(self.d / "installs"))
        self.assertTrue(ziel.is_dir())

    def test_basis_python_ohne_nutzer_site(self):
        from _lade import DOCKER
        self.assertIn("ENV PYTHONNOUSERSITE=1", (DOCKER / "Dockerfile").read_text())
        self.assertIn('"/usr/bin/python3", "-I", script', (APP / "nuorb_hfs.py").read_text())

    # Review final F1: vor Hermes' stage2 (cont-init 01) als root
    def test_boot_jede_auswahl_wandert_eng(self):
        self.generation(env=None, text=json.dumps({"packages": {"venv": {"extras": ["e2e-extra"]}}}))
        (self.d / "profiles/x").mkdir(parents=True)
        self.assertEqual(fs.install_generations(str(self.d)), [])            # zur Laufzeit nicht aktiv
        notes = fs.boot_quarantine(str(self.d), mode="narrow")
        self.assertFalse((self.d / "installs").exists(), notes)             # stage2 baute sonst die Auswahl neu
        self.assertFalse((self.d / "profiles").exists())
        self.assertEqual(sorted(p.name for p in self.q()), ["installs", "profiles"])
        self.assertTrue((self.q()[0] / "abc/facts.json").is_file())          # nichts gelöscht

    def test_boot_erweitert_nur_profile(self):
        self.generation(env=None, text=json.dumps({"packages": {"venv": {"extras": ["e2e-extra"]}}}))
        (self.d / "scripts").mkdir()
        (self.d / "scripts/a.py").write_text("x")
        (self.d / "profiles/x").mkdir(parents=True)
        fs.boot_quarantine(str(self.d), mode="extended")
        self.assertTrue((self.d / "installs/abc/facts.json").is_file())
        self.assertTrue((self.d / "scripts/a.py").is_file())
        self.assertFalse((self.d / "profiles").exists())

    def test_boot_frisch_ohne_installs(self):
        (self.d / "installs/abc").mkdir(parents=True)                        # nur Sperren o. ä., keine facts.json
        (self.d / "installs/abc/lock").write_text("")
        self.assertEqual(fs.boot_quarantine(str(self.d), mode="narrow"), [])
        self.assertTrue((self.d / "installs/abc").is_dir())
        self.assertFalse((self.d / "nuorb-quarantine").exists())

    def test_boot_nur_als_root(self):
        if os.geteuid() == 0:
            self.skipTest("läuft als root")
        self.assertEqual(fs.main(["nuorb_fsops.py", "boot-quarantine", str(self.d)]), 2)

    def test_cont_init_vor_hermes(self):
        from _lade import DOCKER
        f = DOCKER / "rootfs/etc/cont-init.d/00-nuorb-quarantine"
        self.assertTrue(os.stat(f).st_mode & 0o111, f"{f} nicht ausführbar")   # Bits, nicht os.access (noexec-tmpfs)
        self.assertIn("nuorb_fsops.py boot-quarantine", f.read_text())
        self.assertIn("-I", f.read_text())
        namen = sorted([f.name, "01-hermes-setup", "015-supervise-perms", "02-reconcile-profiles"],
                       key=lambda n: n.encode())                                 # s6-sort: Bytefolge
        self.assertEqual(namen[0], f.name)


class HermesOrdner(unittest.TestCase):
    """Befund B (v0.7.8): logs/stt, cache/weather, voices, stt legt nuorb-init als hermes über nuorb_fsops.py hermes-dirs
    an. Symlink, Datei oder Ordner mit falschem Modus an der Stelle: beiseite bzw. Modus fest, nichts gelöscht, Ziele
    von Symlinks unberührt, idempotent."""

    d: Path
    area: Path
    models: Path
    fremd: Path

    def setUp(self):
        self.d = neu(f"hermesdirs-{self._testMethodName}")
        self.area, self.models = self.d / "state-hermes", self.d / "models"
        self.area.mkdir()
        self.models.mkdir()
        self.fremd = self.d / "nuorb-admin"          # wie /opt/nuorb-state/nuorb/admin
        self.fremd.mkdir(mode=0o700)
        (self.fremd / "auth.json").write_text("GEHEIM")

    def lauf(self) -> list[str]:
        return fs.ensure_hermes_dirs(str(self.area), str(self.models))

    def pruefe(self):
        for p in (self.area / "logs/stt", self.area / "cache/weather", self.area / "logs", self.area / "cache",
                  self.models / "voices", self.models / "stt"):
            st = os.lstat(p)
            self.assertTrue(stat.S_ISDIR(st.st_mode), p)
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o755, p)
            self.assertEqual(st.st_uid, U, p)

    def test_neu(self):
        self.assertEqual(self.lauf(), [])
        self.pruefe()

    def test_symlink_wird_beiseitegelegt(self):
        (self.area / "logs").mkdir(mode=0o755)
        (self.area / "logs/stt").symlink_to(self.fremd)
        notes = self.lauf()
        self.pruefe()
        self.assertTrue(os.path.islink(self.area / "logs/.nuorb-off-stt"))        # beiseite, nicht gelöscht
        self.assertEqual(sorted(os.listdir(self.fremd)), ["auth.json"])          # Ziel unberührt
        self.assertEqual(stat.S_IMODE(self.fremd.stat().st_mode), 0o700)
        self.assertTrue(any("symlink" in n for n in notes), notes)

    def test_symlink_in_elternkomponente(self):
        (self.area / "logs").symlink_to(self.fremd)
        self.lauf()
        self.pruefe()
        self.assertEqual(sorted(os.listdir(self.fremd)), ["auth.json"])          # nichts im Ziel angelegt
        self.assertTrue(os.path.islink(self.area / ".nuorb-off-logs"))

    def test_symlink_auf_datei_und_falscher_typ(self):
        (self.area / "cache").mkdir(mode=0o755)
        (self.area / "cache/weather").write_text("datei")
        ziel = self.d / "shadow"
        ziel.write_text("x")
        os.chmod(ziel, 0o600)
        (self.models / "voices").symlink_to(ziel)
        os.mkfifo(self.models / "stt")
        notes = self.lauf()
        self.pruefe()
        self.assertEqual((self.area / "cache/.nuorb-off-weather").read_text(), "datei")
        self.assertTrue(stat.S_ISFIFO(os.lstat(self.models / ".nuorb-off-stt").st_mode))
        self.assertEqual(stat.S_IMODE(ziel.stat().st_mode), 0o600)
        self.assertEqual(ziel.read_text(), "x")
        self.assertEqual(len([n for n in notes if "set aside" in n]), 3, notes)

    def test_ordner_777_bekommt_sollmodus(self):
        (self.area / "logs/stt").mkdir(parents=True)
        (self.area / "logs/stt/current").write_text("protokoll")
        os.chmod(self.area / "logs/stt", 0o777)
        (self.models / "voices").mkdir()
        os.chmod(self.models / "voices", 0o777)
        notes = self.lauf()
        self.pruefe()
        self.assertEqual((self.area / "logs/stt/current").read_text(), "protokoll")  # Inhalt bleibt
        self.assertTrue(any("mode 777" in n for n in notes), notes)

    def test_umask_null_ergibt_trotzdem_0755(self):
        alt = os.umask(0)
        try:
            self.lauf()
        finally:
            os.umask(alt)
        self.pruefe()

    def test_fremder_besitzer_wird_beiseitegelegt(self):
        (self.area / "cache/weather").mkdir(parents=True)
        if os.geteuid() == 0:   # als root (Test-Image): neu anlegen gelingt mit dem erwarteten Besitzer
            fs.ensure_hermes_dirs(str(self.area), str(self.models), uid=U + 1)
            self.assertEqual((self.area / "cache/weather").stat().st_uid, U + 1)
        else:
            with self.assertRaises(OSError):   # ohne root: beiseite, neu anlegen scheitert (kein chown)
                fs.ensure_hermes_dirs(str(self.area), str(self.models), uid=U + 1)
        self.assertTrue((self.area / ".nuorb-off-cache/weather").is_dir())     # beiseite, nicht gelöscht

    def test_idempotent(self):
        (self.area / "logs").mkdir(mode=0o755)
        (self.area / "logs/stt").symlink_to(self.fremd)
        os.chmod(self.models, 0o755)
        self.lauf()
        vorher = sorted((str(p.relative_to(self.d)), os.lstat(p).st_mode) for p in self.d.rglob("*"))
        self.assertEqual(self.lauf(), [])                                        # zweiter Lauf: nichts zu tun
        self.assertEqual(sorted((str(p.relative_to(self.d)), os.lstat(p).st_mode) for p in self.d.rglob("*")), vorher)
        self.pruefe()

    def test_fehlendes_volume_wird_uebersprungen(self):
        notes = fs.ensure_hermes_dirs(str(self.area), str(self.d / "fehlt"))
        self.assertTrue(any("not available" in n for n in notes), notes)
        self.assertTrue((self.area / "logs/stt").is_dir())

    def test_nuorb_init_ohne_mkdir_p(self):
        from _lade import DOCKER
        init = (DOCKER / "rootfs/opt/nuorb/bin/nuorb-init").read_text()
        code = "\n".join(l for l in init.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn('mkdir -p "$H', code)
        self.assertNotIn("$NUORB_MODELS/", code)
        self.assertRegex(code, r'setpriv --reuid="\$HE" --regid="\$HE" --init-groups --inh-caps=-all \\\n'
                               r'  \$PY -I /opt/nuorb/app/nuorb_fsops.py hermes-dirs\n')
        self.assertLess(code.index("umask 022"), code.index("nuorb_fsops.py init"))
        stt_log = (DOCKER / "rootfs/etc/s6-overlay/s6-rc.d/nuorb-stt-log/run").read_text()
        self.assertLess(stt_log.index("umask 022"), stt_log.index("exec s6-setuidgid"))
        self.assertIn("\numask 022\n", (DOCKER / "rootfs/opt/nuorb/bin/nuorb-env").read_text())
