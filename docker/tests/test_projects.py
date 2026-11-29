"""PK6: Projektregister (nuorb_projects.py). Läuft ohne Rechte und ohne Docker: Traversal, Symlinks, Austausch
zwischen Prüfung und Nutzung, Mount-Grenze (st_dev per Mock), manipulierte Registerdatei, Entfernen ohne Löschen,
Remote-Workspaces nur mit Host-Schlüssel."""
from __future__ import annotations

import base64
import json
import os
import re
import stat
import unittest
from pathlib import Path
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("projects")
pj = lade("nuorb_projects_test", APP / "nuorb_projects.py", {})

ED = base64.b64encode(b"\0\0\0\x0bssh-ed25519" + b"\0\0\0\x20" + bytes(range(32))).decode()
HOSTKEY = f"nas.example ssh-ed25519 {ED} kommentar"
_n = [0]


def umgebung() -> tuple[pj.Registry, Path, Path]:
    """Frischer Zustandsordner und Workspace-Wurzel je Test."""
    _n[0] += 1
    d = T / f"t{_n[0]}"
    (d / "state").mkdir(parents=True, mode=0o700)
    (d / "ws").mkdir()
    (d / "draussen").mkdir()
    (d / "draussen" / "geheim.txt").write_text("NICHT ANFASSEN")
    return pj.Registry(d / "state", local_root=str(d / "ws"), sandbox_root=""), d / "ws", d


def regdatei(d: Path) -> Path:
    return d / "state" / "projects" / "registry.json"


class Lexikalisch(unittest.TestCase):
    def test_traversal_und_absolute_pfade(self):
        for p in ("../x", "a/../b", "..", ".", "./a", "/etc", "/", "~/x", "", "a//b", "a/", "a\\b", "a\x00b",
                  "a\nb", "/".join(["d"] * 17), "x" * 256):
            with self.subTest(p=p), self.assertRaises(pj.ProjectError):
                pj.check_relpath(p)
        self.assertEqual(pj.check_relpath("a/b-c/d.e"), "a/b-c/d.e")

    def test_create_lehnt_traversal_ab_ohne_dateien_anzulegen(self):
        reg, ws, d = umgebung()
        for p in ("../draussen", "/etc", str(d / "draussen"), "a/../../draussen"):
            with self.subTest(p=p), self.assertRaises(pj.ProjectError):
                reg.create("X", "local", p)
        self.assertEqual(list(ws.iterdir()), [])
        self.assertEqual(reg.list(), [])

    def test_git_remote(self):
        for ok in ("https://github.com/a/b.git", "ssh://git@github.com/a/b", "git@github.com:a/b.git",
                   "ssh://git@[2001:db8::1]:2222/x", "https://git.example:8443/x"):
            self.assertEqual(pj.check_git_remote(ok), ok)
        for bad in ("-uhack", "ext::sh -c x", "file:///etc", "https://user:pw@github.com/x", "https://tok@github.com/x",
                    "git@-oProxy=x:y", "ftp://x/y", "https://github.com:99999/x", "/srv/repo", "a b"):
            with self.subTest(bad=bad), self.assertRaises(pj.ProjectError):
                pj.check_git_remote(bad)


class Dateisystem(unittest.TestCase):
    def test_leer_anlegen_und_aus_vorhandenem(self):
        reg, ws, _ = umgebung()
        p = reg.create("Neu", "local", "neu")
        self.assertTrue((ws / "neu").is_dir())
        self.assertEqual(p["ino"], (ws / "neu").stat().st_ino)
        with self.assertRaises(pj.ProjectError):      # vorhandener Ordner wird nicht still übernommen
            reg.create("Neu2", "local", "neu2x/../neu")
        (ws / "alt" / "sub").mkdir(parents=True)
        q = reg.create("Alt", "local", "alt/sub", existing=True)
        self.assertEqual(q["path"], "alt/sub")
        (ws / "da").mkdir()
        with self.assertRaises(pj.ProjectError):
            reg.create("Da", "local", "da")            # leer anlegen, gibt es schon
        with self.assertRaises(pj.ProjectError):
            reg.create("Fehlt", "local", "fehlt", existing=True)
        with self.assertRaises(pj.ProjectError):
            reg.create("Eltern fehlt", "local", "x/y")
        self.assertFalse((ws / "x").exists())

    def test_symlink_in_elternkomponente(self):
        reg, ws, d = umgebung()
        (ws / "echt" / "p").mkdir(parents=True)
        (ws / "link").symlink_to(ws / "echt")
        (ws / "raus").symlink_to(d / "draussen")
        for p in ("link/p", "raus", "link/neu"):
            with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace):
                reg.create(p.replace("/", "-"), "local", p, existing=p != "link/neu")
        self.assertFalse((ws / "echt" / "neu").exists())
        self.assertEqual(reg.list(), [])

    def test_symlink_als_wurzel(self):
        _, ws, d = umgebung()
        (d / "wslink").symlink_to(ws)
        (ws / "p").mkdir()
        reg = pj.Registry(d / "state", local_root=str(d / "wslink"))
        with self.assertRaises(OSError):
            reg.create("P", "local", "p", existing=True)

    def test_datei_fifo_geraet(self):
        reg, ws, _ = umgebung()
        (ws / "datei").write_text("x")
        os.mkfifo(ws / "fifo")
        for p in ("datei", "fifo", "datei/x"):
            with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace):
                reg.create(p.replace("/", "-"), "local", p, existing=True)
        if os.path.exists("/dev/null") and not os.path.islink("/dev") and os.path.isdir("/dev"):
            dev = pj.Registry(reg.state_dir, local_root="/dev")
            with self.assertRaises(pj.UnsafeWorkspace):
                dev.create("Gerät", "local", "null", existing=True)

    def test_symlink_tausch_zwischen_pruefung_und_nutzung(self):
        reg, ws, d = umgebung()
        p = reg.create("P", "local", "proj")
        fd = reg.open_project(p["id"])               # geprüft, Deskriptor gehalten
        try:
            os.rename(ws / "proj", ws / "weg")       # Angreifer tauscht den Namen gegen einen Symlink nach draußen
            (ws / "proj").symlink_to(d / "draussen")
            # Nutzung über den Deskriptor trifft weiter den geprüften Ordner, nicht das Ziel des Symlinks
            wfd = os.open("neu.txt", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            os.close(wfd)
        finally:
            os.close(fd)
        self.assertTrue((ws / "weg" / "neu.txt").exists())
        self.assertFalse((d / "draussen" / "neu.txt").exists())
        with self.assertRaises(pj.UnsafeWorkspace):  # erneutes Öffnen: Symlink erkannt
            reg.open_project(p["id"])
        det = reg.details(p["id"])
        self.assertFalse(det["verified"])
        self.assertIn("Symlink", det["error"])

    def test_ordner_tausch_wird_erkannt(self):
        reg, ws, _ = umgebung()
        p = reg.create("P", "local", "proj")
        os.rename(ws / "proj", ws / "alt")
        (ws / "proj").mkdir()                        # anderer echter Ordner unter dem Namen
        with self.assertRaises(pj.ProjectMoved):
            reg.open_project(p["id"])
        reg.rebind(p["id"])                          # nur bewusst
        os.close(reg.open_project(p["id"]))

    def test_mount_grenze_st_dev(self):
        reg, ws, _ = umgebung()
        (ws / "mnt" / "p").mkdir(parents=True)
        ziel = (ws / "mnt").stat().st_ino
        echt = os.fstat

        def falsch(fd):
            st = echt(fd)
            if st.st_ino == ziel:
                t = list(st[:10])
                t[stat.ST_DEV] = st.st_dev + 1
                return os.stat_result(t)
            return st
        with mock.patch.object(pj, "_fstat", falsch):
            for p in ("mnt", "mnt/p"):
                with self.subTest(p=p), self.assertRaises(pj.UnsafeWorkspace) as cm:
                    reg.create(p.replace("/", "-"), "local", p, existing=True)
                self.assertIn("Mount", str(cm.exception))
        self.assertEqual(reg.list(), [])

    def test_mount_grenze_mnt_id(self):
        reg, ws, _ = umgebung()
        (ws / "bind").mkdir()
        ziel = (ws / "bind").stat().st_ino
        echt = pj._mnt_id
        with mock.patch.object(pj, "_mnt_id", lambda fd: 4242 if os.fstat(fd).st_ino == ziel else echt(fd) or 1):
            with self.assertRaises(pj.UnsafeWorkspace):
                reg.create("B", "local", "bind", existing=True)

    def test_details_begrenzt_ohne_symlinks(self):
        reg, ws, d = umgebung()
        (ws / "p" / "a" / "b").mkdir(parents=True)
        (ws / "p" / "f1").write_bytes(b"12345")
        (ws / "p" / "a" / "f2").write_bytes(b"123")
        (ws / "p" / "a" / "b" / "f3").write_bytes(b"1")
        (ws / "p" / "raus").symlink_to(d / "draussen")
        (ws / "p" / "rausdatei").symlink_to(d / "draussen" / "geheim.txt")
        p = reg.create("P", "local", "p", existing=True)
        s = reg.details(p["id"])["stats"]
        self.assertEqual((s["files"], s["dirs"], s["bytes"], s["symlinks"], s["truncated"]), (3, 2, 9, 2, False))
        self.assertTrue(reg.details(p["id"], max_entries=2)["stats"]["truncated"])
        self.assertTrue(reg.details(p["id"], max_depth=0)["stats"]["truncated"])
        ziel = (ws / "p" / "a").stat().st_ino
        echt = os.fstat

        def falsch(fd):
            st = echt(fd)
            if st.st_ino == ziel:
                t = list(st[:10])
                t[stat.ST_DEV] = st.st_dev + 1
                return os.stat_result(t)
            return st
        with mock.patch.object(pj, "_fstat", falsch):
            s = reg.details(p["id"])["stats"]
        self.assertEqual((s["mounts"], s["files"]), (1, 1))


class Register(unittest.TestCase):
    def test_umbenennen_archivieren_liste(self):
        reg, ws, _ = umgebung()
        a = reg.create("Alpha", "local", "a", git_remote="git@github.com:x/a.git", model="ollama/qwen3:8b",
                       profile="coding")
        b = reg.create("Beta", "local", "b")
        with self.assertRaises(pj.ProjectError):
            reg.create("alpha", "local", "c")        # Name doppelt (ohne Groß/klein)
        with self.assertRaises(pj.ProjectError):
            reg.create("Gamma", "local", "a/innen")   # Überschneidung mit a
        with self.assertRaises(pj.ProjectError):
            reg.rename(b["id"], "ALPHA")
        reg.rename(a["id"], "Alpha 2")
        self.assertTrue((ws / "a").is_dir())         # Umbenennen ändert den Ordner nicht
        reg.archive(b["id"])
        self.assertEqual([p["name"] for p in reg.list()], ["Alpha 2", "Beta"])
        self.assertEqual([p["name"] for p in reg.list(include_archived=False)], ["Alpha 2"])
        reg.update(a["id"], model=None, description="Testprojekt")
        with self.assertRaises(pj.ProjectError):
            reg.update(a["id"], path="../x")
        self.assertEqual(reg.get(a["id"])["description"], "Testprojekt")

    def test_registerdatei_rechte(self):
        reg, _, d = umgebung()
        reg.create("P", "local", "p")
        self.assertEqual(stat.S_IMODE(regdatei(d).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(regdatei(d).parent.stat().st_mode), 0o700)
        data = json.loads(regdatei(d).read_text())
        self.assertEqual(data["schema"], pj.SCHEMA)
        self.assertEqual([x.name for x in regdatei(d).parent.iterdir()], ["registry.json"])  # keine Zwischendatei

    def test_entfernen_loescht_keine_dateien(self):
        reg, ws, _ = umgebung()
        p = reg.create("P", "local", "p")
        (ws / "p" / ".git").mkdir()
        (ws / "p" / "code.py").write_text("print(1)")
        r = reg.remove(p["id"])
        self.assertTrue(r["files_kept"])
        self.assertEqual(reg.list(), [])
        self.assertEqual((ws / "p" / "code.py").read_text(), "print(1)")
        self.assertTrue((ws / "p" / ".git").is_dir())
        q = reg.create("P neu", "local", "p", existing=True)   # wieder aufnehmbar
        self.assertEqual(q["path"], "p")

    def test_quelltext_ohne_loeschbefehle(self):
        """Kein Lösch- oder Umbenennungsaufruf im Modul (AST, Kommentare zählen nicht)."""
        import ast
        baum = ast.parse((APP / "nuorb_projects.py").read_text())
        namen = {n.attr for n in ast.walk(baum) if isinstance(n, ast.Attribute)} | \
            {n.id for n in ast.walk(baum) if isinstance(n, ast.Name)}
        for verboten in ("unlink", "rmdir", "remove", "removedirs", "rename", "renames", "replace", "rmtree",
                         "remove_tree_at", "shutil", "truncate", "ftruncate"):
            self.assertNotIn(verboten, namen, verboten)

    def manipuliert(self, inhalt: bytes | str, modus: int = 0o600) -> None:
        reg, ws, d = umgebung()
        reg.create("Echt", "local", "echt")
        f = regdatei(d)
        if isinstance(inhalt, str):
            inhalt = inhalt.encode()
        f.write_bytes(inhalt)
        os.chmod(f, modus)
        vorher = f.read_bytes()
        for op in (reg.list, lambda: reg.create("Neu", "local", "neu"), reg.remotes,
                   lambda: reg.add_remote("R", "nas.example", "dev", "/srv", HOSTKEY)):
            with self.assertRaises(pj.RegistryError):
                op()
        self.assertEqual(f.read_bytes(), vorher)     # fail closed: nichts überschrieben
        self.assertFalse((ws / "neu").exists())

    def test_manipuliertes_register(self):
        gut = {"schema": 1, "workspaces": {}, "projects": {}}
        pid = "p_" + "0" * 16
        proj = {"id": pid, "name": "X", "kind": "local", "workspace": "local", "path": "x", "git_remote": None,
                "model": None, "profile": None, "description": "", "created": 1, "archived": False,
                "archived_at": None, "ino": None}
        faelle = {
            "kein JSON": "{kaputt",
            "Liste": "[]",
            "Schema 2": json.dumps(dict(gut, schema=2)),
            "Schema als Text": json.dumps(dict(gut, schema="1")),
            "Schema true": json.dumps(dict(gut, schema=True)),
            "fremder Schlüssel": json.dumps(dict(gut, extra=1)),
            "doppelter Schlüssel": '{"schema": 1, "schema": 1, "workspaces": {}, "projects": {}}',
            "Traversal im Pfad": json.dumps(dict(gut, projects={pid: dict(proj, path="../draussen")})),
            "absoluter Pfad": json.dumps(dict(gut, projects={pid: dict(proj, path="/etc")})),
            "falsche ID": json.dumps(dict(gut, projects={pid: dict(proj, id="p_" + "1" * 16)})),
            "fremdes Feld": json.dumps(dict(gut, projects={pid: dict(proj, cmd="rm -rf /")})),
            "Typ unbekannt": json.dumps(dict(gut, projects={pid: dict(proj, kind="host")})),
            "Workspace falsch": json.dumps(dict(gut, projects={pid: dict(proj, workspace="sandbox")})),
            "Remote fehlt": json.dumps(dict(gut, projects={pid: dict(proj, kind="remote", workspace="r_" + "0" * 16)})),
            "Git-Remote ext": json.dumps(dict(gut, projects={pid: dict(proj, git_remote="ext::sh")})),
            "Überschneidung": json.dumps(dict(gut, projects={pid: proj, "p_" + "2" * 16: dict(
                proj, id="p_" + "2" * 16, name="Y", path="x/y")})),
            "Remote ohne Schlüssel": json.dumps(dict(gut, workspaces={"r_" + "0" * 16: {
                "id": "r_" + "0" * 16, "name": "R", "host": "nas", "port": 22, "user": "dev", "root": "/srv",
                "host_key": "", "created": 1}})),
            "zu groß": json.dumps(dict(gut)) + " " * (pj.MAX_REG + 1),
            "UTF-8 kaputt": b"\xff\xfe",
        }
        for name, inhalt in faelle.items():
            with self.subTest(fall=name):
                self.manipuliert(inhalt)

    def test_register_modus_und_symlink(self):
        with self.subTest("0644"):
            self.manipuliert(json.dumps({"schema": 1, "workspaces": {}, "projects": {}}), 0o644)
        reg, _, d = umgebung()
        reg.create("P", "local", "p")
        f = regdatei(d)
        fremd = d / "draussen" / "fremd.json"
        fremd.write_text(json.dumps({"schema": 1, "workspaces": {}, "projects": {}}))
        os.chmod(fremd, 0o600)
        f.unlink()
        f.symlink_to(fremd)
        with self.assertRaises(pj.RegistryError):
            reg.list()
        with self.subTest("Hardlink"):
            f.unlink()
            os.link(fremd, f)
            with self.assertRaises(pj.RegistryError):
                reg.list()

    def test_registerordner_symlink_oder_offen(self):
        reg, _, d = umgebung()
        (d / "draussen" / "projects").mkdir(mode=0o700)
        (d / "state" / "projects").symlink_to(d / "draussen" / "projects")
        with self.assertRaises(pj.RegistryError):
            reg.create("P", "local", "p")
        with self.assertRaises(pj.RegistryError):
            reg.list()
        reg2, _, d2 = umgebung()
        reg2.create("P", "local", "p")
        os.chmod(d2 / "state" / "projects", 0o755)
        with self.assertRaises(pj.RegistryError):
            reg2.list()
        with self.assertRaises(pj.RegistryError):       # Schreiben repariert den Modus nicht still
            reg2.create("Q", "local", "q")
        self.assertEqual(stat.S_IMODE((d2 / "state" / "projects").stat().st_mode), 0o755)


class Remote(unittest.TestCase):
    def test_ohne_host_schluessel_abgelehnt(self):
        reg, _, d = umgebung()
        for key in ("", None, "   ", "ssh-ed25519", "ssh-ed25519 !!!kaputt", "ssh-dss " + ED,
                    "@cert-authority *.example " + HOSTKEY.split(" ", 1)[1], "ssh-rsa " + ED,
                    "ssh-ed25519 " + base64.b64encode(b"\0\0\0\x0bssh-ed25519\0").decode(),
                    HOSTKEY + "\nzweite " + HOSTKEY):
            with self.subTest(key=key), self.assertRaises(pj.ProjectError):
                reg.add_remote("NAS", "nas.example", "dev", "/srv/code", key)
        self.assertEqual(reg.remotes(), [])
        self.assertFalse(regdatei(d).exists() and json.loads(regdatei(d).read_text())["workspaces"])

    def test_remote_datenmodell(self):
        reg, _, _ = umgebung()
        for bad in ({"host": "-oProxyCommand=x"}, {"host": "a b"}, {"user": "Root;id"}, {"root": "srv"},
                    {"root": "/srv/../etc"}, {"root": "/"}, {"port": 0}, {"port": "22"}):
            args = dict(name="NAS", host="nas.example", user="dev", root="/srv/code", host_key=HOSTKEY)
            args.update(bad)
            with self.subTest(bad=bad), self.assertRaises(pj.ProjectError):
                reg.add_remote(**args)
        w = reg.add_remote("NAS", "192.168.1.50", "dev", "/srv/code", HOSTKEY, port=2222)
        self.assertEqual(w["host_key"], f"ssh-ed25519 {ED}")      # Hosts und Kommentar entfernt
        self.assertTrue(re.match(r"^SHA256:[A-Za-z0-9+/]{43}$", w["fingerprint"]))
        self.assertEqual(pj.known_hosts_line(w), f"[192.168.1.50]:2222 ssh-ed25519 {ED}")
        with self.assertRaises(pj.ProjectError):
            reg.create("R", "remote", "app")                    # ohne Workspace
        with self.assertRaises(pj.ProjectError):
            reg.create("R", "remote", "app", workspace="r_" + "f" * 16)
        p = reg.create("R", "remote", "app", workspace=w["id"])
        self.assertIsNone(p["ino"])
        det = reg.details(p["id"])
        self.assertEqual(det["remote"]["fingerprint"], w["fingerprint"])
        self.assertIsNone(det["stats"])
        with self.assertRaises(pj.ProjectError):
            reg.create("R2", "remote", "../x", workspace=w["id"])
        with self.assertRaises(pj.ProjectError):
            reg.remove_remote(w["id"])                         # noch genutzt
        reg.remove(p["id"])
        reg.remove_remote(w["id"])
        self.assertEqual(reg.remotes(), [])

    def test_sandbox_ohne_wurzel_nur_lexikalisch(self):
        reg, _, _ = umgebung()
        p = reg.create("S", "sandbox", "proj")
        self.assertIsNone(p["ino"])
        self.assertFalse(reg.details(p["id"])["verified"])
        with self.assertRaises(pj.ProjectError):
            reg.create("S2", "sandbox", "../x")


if __name__ == "__main__":
    unittest.main()
