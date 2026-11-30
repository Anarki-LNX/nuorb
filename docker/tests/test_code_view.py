"""Code-Ansicht (nuorb_code_view.py): nur künstliche Projekte in Temp-Ordnern. Pfadtricks, Symlinks, Hardlinks, FIFOs,
Sockets, Austausch während des Öffnens, Grenzen, Geheimnisse, Diff, Kommandoausgaben und Routen. Läuft auch als root."""
from __future__ import annotations

import ast
import json
import os
import re
import select
import socket
import stat
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _lade import APP, SRC, lade, temp_ordner

if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))
T = temp_ordner("code-view")
cv: Any = lade("nuorb_code_view", APP / "nuorb_code_view.py", {})
pj = cv.pj
_n = [0]
GEHEIM = "STRENG-GEHEIM-DRAUSSEN"
PEM = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"   # geteilt, damit der Scan auf Schlüssel nicht anschlägt


class Basis(unittest.TestCase):
    def setUp(self):
        _n[0] += 1
        self.d = T / f"t{_n[0]}"
        (self.d / "state").mkdir(parents=True, mode=0o700)
        (self.d / "ws").mkdir()
        self.aussen = self.d / "draussen"
        self.aussen.mkdir()
        (self.aussen / "geheim.txt").write_text(GEHEIM)
        self.reg = pj.Registry(self.d / "state", local_root=str(self.d / "ws"), sandbox_root="")
        self.pid = self.reg.create("P", "local", "p")["id"]
        self.p = self.d / "ws" / "p"
        self.audit: list[str] = []

    def run_(self, op: str, **body) -> dict:
        return cv.run(self.reg, self.pid, op, body, self.audit.append)

    def fehler(self, code: str, op: str, **body):
        with self.assertRaises(cv.ViewError) as c:
            self.run_(op, **body)
        self.assertEqual(c.exception.code, code)

    def namen(self, path: str = "") -> dict[str, dict]:
        return {e["name"]: e for e in self.run_("list", path=path)["entries"]}

    def fds(self) -> int:
        return len(os.listdir("/proc/self/fd"))


class Pfade(Basis):
    def test_pfadtricks(self):
        for p in ("..", "../draussen/geheim.txt", "a/../../draussen/geheim.txt", "/etc/passwd", ".", "./a", "a//b", "a/",
                  "a\0b", "a\nb", "x" * 256, "/".join("d" * 33), "/".join(["e" * 200] * 11), "\ud800", "a/\udcff", None, 5,
                  ["a"], {"a": 1}, True):
            with self.subTest(p=p):
                self.fehler("bad_path", "read", path=p)
                self.fehler("bad_path", "list", path=p)
        self.fehler("bad_path", "read", path="")
        self.fehler("not_found", "read", path="..%2f..%2fetc")   # nichts wird dekodiert

    def test_projektregister_lehnt_surrogate_ab(self):
        """nuorb_projects.check_relpath: ProjectError statt UnicodeEncodeError (im Panel sonst Fehler 500)."""
        vorher = sorted(os.listdir(self.d / "ws"))
        for p in ("\ud800", "a/\udfff", "a\udcff"):
            with self.subTest(p=ascii(p)):
                with self.assertRaises(pj.ProjectError):
                    pj.check_relpath(p)
                with self.assertRaises(pj.ProjectError):
                    pj.api(self.reg, "create", {"name": "X", "kind": "local", "path": p})
        self.assertEqual(sorted(os.listdir(self.d / "ws")), vorher, "kein Ordner bleibt liegen")
        self.assertEqual(pj.check_relpath("ä/😀"), "ä/😀")

    def test_unbekannte_felder_und_ids(self):
        self.fehler("bad_request", "list", path="", root="/")
        self.fehler("bad_request", "write", path="a")
        for pid in ("p_x", "../p", "p_" + "0" * 16 + "\n", None, 3):
            with self.subTest(pid=pid), self.assertRaises(cv.ViewError) as c:
                cv.run(self.reg, pid, "list", {}, self.audit.append)
            self.assertEqual(c.exception.code, "project")

    def test_git_innen_wird_nicht_ausgeliefert(self):
        (self.p / ".git").mkdir()
        (self.p / ".git" / "config").write_text("[remote]\nurl = https://nutzer:passwort@example.org/x\n")
        e = self.namen()[".git"]
        self.assertEqual((e["type"], e["open"]), ("vcs", False))
        for p in (".git", ".git/config", "a/.GIT/config", ".g\u200bit/config"):
            self.fehler("internal", "read", path=p)
            self.fehler("internal", "list", path=p)
        self.assertEqual(self.run_("search", q="passwort")["hits"], [])


class Dateisystem(Basis):
    def test_typen_werden_angezeigt_und_nie_geoeffnet(self):
        (self.p / "text.txt").write_text("hallo\n")
        (self.p / "ordner").mkdir()
        (self.p / "bild.png").write_bytes(b"\x89PNG")
        os.symlink(self.aussen / "geheim.txt", self.p / "link")
        os.symlink(self.aussen, self.p / "linkdir")
        os.mkfifo(self.p / "fifo")
        os.link(self.aussen / "geheim.txt", self.p / "hart.txt")
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        alt = os.open(".", os.O_RDONLY)          # kurzer Name: Pfade für Unix-Sockets sind auf 108 Byte begrenzt
        try:
            os.chdir(self.p)
            s.bind("sock")
        finally:
            os.fchdir(alt)
            os.close(alt)
        n = self.namen()
        self.assertEqual({k: v["type"] for k, v in n.items()},
                         {"text.txt": "file", "ordner": "dir", "bild.png": "binary", "link": "symlink",
                          "linkdir": "symlink", "fifo": "fifo", "hart.txt": "hardlink", "sock": "socket"})
        self.assertEqual({k for k, v in n.items() if v["open"]}, {"text.txt", "ordner"})
        self.assertEqual(self.run_("list", path="")["entries"][0]["name"], "ordner", "Ordner zuerst")
        vorher = self.fds()
        echt, offen = os.open, []

        def spion(name, flags, *a, **k):
            offen.append((name, flags))
            return echt(name, flags, *a, **k)
        with mock.patch.object(cv.os, "open", spion):
            for name, code in (("link", "unsafe"), ("linkdir", "unsafe"), ("fifo", "unsafe"), ("sock", "unsafe"),
                               ("ordner", "unsafe"), ("hart.txt", "hardlink"), ("bild.png", "binary"),
                               ("linkdir/geheim.txt", "unsafe"), ("text.txt/x", "unsafe"), ("fifo/x", "unsafe")):
                with self.subTest(name=name):
                    self.fehler(code, "read", path=name)
            self.fehler("unsafe", "list", path="linkdir")
            self.fehler("unsafe", "list", path="fifo")
            res = self.run_("search", q="GEHEIM")
        self.assertEqual(res["hits"], [])
        self.assertEqual(res["skipped"], {"special": 5, "binary": 1})
        for name, flags in offen:
            if name in ("link", "linkdir", "fifo", "sock", "hart.txt"):
                self.assertTrue(flags & (os.O_PATH | os.O_DIRECTORY), f"{name} wurde wirklich geöffnet")
                self.assertTrue(flags & os.O_NOFOLLOW)
        self.assertEqual(self.fds(), vorher, "kein Deskriptor bleibt offen")

    def test_fifo_wird_auch_im_rennen_nicht_geoeffnet(self):
        """Der Name ist beim Öffnen schon ein FIFO (so, wie er nach einem Tausch seit dem Auflisten wäre; der Tausch
        selbst läuft hier nicht gleichzeitig). Geprüft: open_regular ruft _reopen nicht auf, und ein Schreiber, der in
        einem eigenen Prozess auf einen Leser wartet, wartet nach allen Anfragen immer noch. Gegenprobe: Ein echter
        Leser weckt ihn sofort. Jedes Warten hat eine harte Zeitgrenze."""
        os.mkfifo(self.p / "a.txt")
        with cv.open_base(self.reg, self.pid) as base:
            with mock.patch.object(cv, "_reopen") as wieder, self.assertRaises(cv.ViewError) as c:
                cv.open_regular(base.fd, "a.txt", base, 1000)
        self.assertEqual(c.exception.code, "unsafe")
        wieder.assert_not_called()
        kind = subprocess.Popen([sys.executable, "-I", "-c", "import os, sys; print('da', flush=True); "
                                 "os.open(sys.argv[1], os.O_WRONLY)", str(self.p / "a.txt")], stdout=subprocess.PIPE)
        try:
            self.assertTrue(select.select([kind.stdout], [], [], 20)[0], "Schreiber startet nicht")
            ende = time.monotonic() + 0.5        # wiederholt, damit der Schreiber sicher schon im open() wartet
            while time.monotonic() < ende:
                self.fehler("unsafe", "read", path="a.txt")
                self.assertEqual(self.run_("search", q="xx")["skipped"], {"special": 1})
                self.assertEqual(self.namen()["a.txt"]["type"], "fifo")
                time.sleep(0.02)
            self.assertIsNone(kind.poll(), "der Schreiber hat einen Leser bemerkt")
            leser = os.open(self.p / "a.txt", os.O_RDONLY | os.O_NONBLOCK)
            try:
                self.assertEqual(kind.wait(timeout=20), 0, "Gegenprobe: ein echter Leser weckt den Schreiber")
            finally:
                os.close(leser)
        finally:
            kind.kill()
            kind.wait(timeout=20)
            assert kind.stdout is not None
            kind.stdout.close()

    @unittest.skipUnless(os.geteuid() == 0, "Gerätedateien anlegen darf nur root")
    def test_geraet(self):
        try:
            os.mknod(self.p / "null", 0o666 | stat.S_IFCHR, os.makedev(1, 3))
        except PermissionError:
            self.skipTest("ohne CAP_MKNOD")
        self.assertEqual(self.namen()["null"]["type"], "device")
        with mock.patch.object(cv, "_reopen") as wieder:
            self.fehler("unsafe", "read", path="null")
        wieder.assert_not_called()

    def test_geraet_und_block_nach_stat(self):
        for mode, want in ((stat.S_IFCHR, "device"), (stat.S_IFBLK, "device"), (stat.S_IFIFO, "fifo"),
                           (stat.S_IFSOCK, "socket"), (stat.S_IFLNK, "symlink"), (0, "other")):
            self.assertEqual(cv._kind(SimpleNamespace(st_mode=mode, st_dev=1, st_nlink=1), 1), want)
        self.assertEqual(cv._kind(SimpleNamespace(st_mode=stat.S_IFDIR, st_dev=2, st_nlink=2), 1), "mount")

    def test_rennen_name_wird_nach_pruefung_ersetzt(self):
        """Nach der Prüfung zeigt der Name auf einen Symlink nach draußen: gelesen wird die geprüfte Inode."""
        (self.p / "a.txt").write_text("drinnen\n")
        echt = cv._reopen

        def tausch(pfd):
            os.rename(self.p / "a.txt", self.p / "weg.txt")
            os.symlink(self.aussen / "geheim.txt", self.p / "a.txt")
            return echt(pfd)
        with mock.patch.object(cv, "_reopen", tausch):
            try:
                text = "".join(self.run_("read", path="a.txt")["lines"])
            except cv.ViewError as exc:          # Umbenennen ändert die ctime: „geändert“ ist auch richtig
                self.assertEqual(exc.code, "changed")
                text = ""
        self.assertNotIn(GEHEIM, text)
        self.fehler("unsafe", "read", path="a.txt")

    def test_rennen_vor_der_pruefung_symlink(self):
        """Symlink taucht erst beim Öffnen auf (nach dem Auflisten)."""
        (self.p / "b.txt").write_text("x")
        self.assertTrue(self.namen()["b.txt"]["open"])
        os.unlink(self.p / "b.txt")
        os.symlink("/etc/passwd", self.p / "b.txt")
        self.fehler("unsafe", "read", path="b.txt")

    def test_rennen_elternordner_wird_symlink(self):
        (self.p / "a" / "b").mkdir(parents=True)
        (self.p / "a" / "b" / "geheim.txt").write_text("drinnen")
        echt = cv.open_subdir

        def tausch(dfd, name, base):
            fd = echt(dfd, name, base)
            if name == "a":                      # a ist schon offen, jetzt wird der Name a umgebogen
                os.rename(self.p / "a", self.p / "alt")
                os.symlink(self.aussen, self.p / "a")
                (self.aussen / "b").mkdir()
                (self.aussen / "b" / "geheim.txt").write_text(GEHEIM)
            return fd
        with mock.patch.object(cv, "open_subdir", tausch):
            self.assertEqual(self.run_("read", path="a/b/geheim.txt")["lines"], ["drinnen"])
        self.fehler("unsafe", "read", path="a/b/geheim.txt")

    def test_rennen_in_der_suche(self):
        (self.p / "unter").mkdir()
        (self.p / "unter" / "x.txt").write_text("nadel drinnen")
        (self.aussen / "x.txt").write_text("nadel " + GEHEIM)
        echt = cv.open_subdir

        def tausch(dfd, name, base):
            os.rename(self.p / "unter", self.p / "weg")
            os.symlink(self.aussen, self.p / "unter")
            return echt(dfd, name, base)
        with mock.patch.object(cv, "open_subdir", tausch):
            res = self.run_("search", q="nadel")
        self.assertEqual(res["hits"], [])
        self.assertEqual(res["skipped"], {"special": 1})

    def test_inode_getauscht_beim_wiederoeffnen(self):
        (self.p / "a.txt").write_text("a")
        with mock.patch.object(cv, "_reopen", lambda _: os.open(self.aussen / "geheim.txt", os.O_RDONLY)):
            vorher = self.fds()
            self.fehler("unsafe", "read", path="a.txt")
            self.assertEqual(self.fds(), vorher)

    def test_hardlink_entsteht_waehrend_des_oeffnens(self):
        (self.p / "a.txt").write_text("a")
        echt = cv._reopen

        def tausch(pfd):
            os.link(self.p / "a.txt", self.aussen / "zweiter")
            return echt(pfd)
        with mock.patch.object(cv, "_reopen", tausch):
            self.fehler("hardlink", "read", path="a.txt")

    def test_mount_grenze_und_fehlendes_proc(self):
        (self.p / "sub").mkdir()
        (self.p / "sub" / "a.txt").write_text("nadel")
        echt = pj._mnt_id
        # Anderer Einhängepunkt ab dem zweiten Deskriptor (der erste ist das Projekt selbst)
        with cv.open_base(self.reg, self.pid) as base:
            with mock.patch.object(pj, "_mnt_id", lambda fd: (echt(fd) or 0) + 1):
                with self.assertRaises(cv.ViewError) as c:
                    cv.walk(base, ["sub"])
                self.assertEqual(c.exception.code, "unsafe")
                self.assertEqual(cv.search(base, "nadel")["hits"], [])
            fd = cv.walk(base, ["sub"])
            try:
                with mock.patch.object(pj, "_mnt_id", lambda fd: None), self.assertRaises(cv.ViewError):
                    cv.open_regular(fd, "a.txt", base, 1000)
            finally:
                os.close(fd)
            with self.assertRaises(cv.ViewError):
                cv.walk(cv.Base(base.fd, base.dev + 1, base.mnt, True), ["sub"])
        with mock.patch.object(pj, "_mnt_id", lambda fd: None):
            self.fehler("unsafe", "list", path="")

    def test_projektordner_ausgetauscht_oder_symlink(self):
        (self.p / "a.txt").write_text("a")
        os.rename(self.p, self.d / "ws" / "alt")
        self.p.mkdir()
        self.fehler("moved", "list", path="")
        os.rmdir(self.p)
        os.symlink(self.aussen, self.p)
        self.fehler("unsafe", "read", path="geheim.txt")
        os.unlink(self.p)
        self.fehler("project", "list", path="")

    def test_register_gesperrt_und_entferntes_projekt(self):
        self.reg.remove(self.pid)
        self.fehler("project", "list", path="")
        (self.d / "state/projects/registry.json").write_text("{")
        self.fehler("registry", "list", path="")

    def test_sandbox_projekt(self):
        """Sandbox: ohne Volume oder Ordner eine klare Meldung. Vor dem ersten Festhalten der Inode pinned: false."""
        pid = self.reg.create("S", "sandbox", "s")["id"]
        with self.assertRaises(cv.ViewError) as c:
            cv.run(self.reg, pid, "list", {}, self.audit.append)
        self.assertEqual(c.exception.code, "project")
        (self.d / "sbx" / "s").mkdir(parents=True)
        (self.d / "sbx" / "s" / "a").write_text("x")
        vorher = (self.d / "state/projects/registry.json").read_bytes()
        reg = pj.Registry(self.d / "state", local_root=str(self.d / "ws"), sandbox_root=str(self.d / "sbx"))
        r = cv.run(reg, pid, "list", {}, self.audit.append)
        self.assertEqual(([e["name"] for e in r["entries"]], r["pinned"]), (["a"], False))
        self.assertEqual((self.d / "state/projects/registry.json").read_bytes(), vorher, "Lesen ändert das Register nicht")
        reg.details(pid)                         # die Seite „Projekte“ hält die Inode fest
        self.assertTrue(cv.run(reg, pid, "list", {}, self.audit.append)["pinned"])

    def test_namen_mit_steuerzeichen_und_kaputtem_utf8(self):
        roh = os.fsencode(self.p)
        for n in (b"a\nb", b"\xff\xfe", "rechts\u202elinks.py".encode()):
            with open(roh + b"/" + n, "w") as f:
                f.write("nadel")
        e = self.namen()
        self.assertFalse(e["a\\x0ab"]["open"])
        self.assertFalse(e["\\udcff\\udcfe"]["open"])
        self.assertTrue(e["rechts\u202elinks.py"]["open"])   # die Seite macht das Zeichen sichtbar
        res = self.run_("search", q="nadel")
        self.assertEqual([h["path"] for h in res["hits"]], ["rechts\u202elinks.py"])
        self.assertEqual(res["skipped"], {"name": 2})
        cv.reply(self.run_("list", path=""))

    @unittest.skipIf(os.geteuid() == 0, "root darf alles lesen")
    def test_keine_rechte(self):
        (self.p / "a.txt").write_text("a")
        (self.p / "a.txt").chmod(0)
        self.fehler("denied", "read", path="a.txt")
        self.assertEqual(self.run_("search", q="aa")["skipped"], {"unreadable": 1})

    def test_ordner_grenzen(self):
        for i in range(12):
            (self.p / f"f{i}").touch()
        with mock.patch.object(cv, "LIST_ENTRIES", 10):
            r = self.run_("list", path="")
        self.assertEqual((len(r["entries"]), r["truncated"]), (10, True))
        with mock.patch.object(cv, "LIST_SECONDS", -1):
            self.assertTrue(self.run_("list", path="")["truncated"])


class Lesen(Basis):
    def alles(self, path: str, **k) -> tuple[list[str], int]:
        """Datei über alle Abschnitte lesen, Teilstücke einer Zeile zusammensetzen."""
        lines: list[str] = []
        body: dict[str, Any] = {"path": path, **k}
        runden = 0
        while True:
            r = self.run_("read", **body)
            runden += 1
            self.assertEqual(r["line"], max(1, len(lines)) if r["starts_mid"] else len(lines) + 1)
            for i, x in enumerate(r["lines"]):
                if i == 0 and r["starts_mid"]:
                    lines[-1] += x
                else:
                    lines.append(x)
            if r["next"] is None:
                return lines, runden
            self.assertGreater(r["next"], r["offset"], "immer Fortschritt")
            body.update(offset=r["next"], line=r["next_line"], version=r["version"])

    def test_abschnitte(self):
        want = [f"Zeile {i} ä€😀" for i in range(5000)]
        (self.p / "a.py").write_text("\n".join(want) + "\n")
        got, runden = self.alles("a.py")
        self.assertEqual(got, want)
        self.assertEqual(runden, 3, "höchstens CHUNK_LINES Zeilen je Abschnitt")
        with mock.patch.object(cv, "CHUNK", 1000):
            self.assertEqual(self.alles("a.py")[0], want)

    def test_genau_an_der_zeilengrenze(self):
        for n in (cv.CHUNK_LINES - 1, cv.CHUNK_LINES, cv.CHUNK_LINES + 1):
            for ende in ("", "\n"):
                with self.subTest(n=n, ende=ende):
                    want = [str(i) for i in range(n)]
                    (self.p / "z.txt").write_text("\n".join(want) + ende)
                    self.assertEqual(self.alles("z.txt")[0], want)

    def test_leer_crlf_und_kaputtes_utf8(self):
        (self.p / "leer").touch()
        r = self.run_("read", path="leer")
        self.assertEqual((r["lines"], r["next"], r["size"]), ([], None, 0))
        (self.p / "crlf").write_bytes(b"a\r\nb\rc\r\n\xff\n\n")
        r = self.run_("read", path="crlf")
        self.assertEqual(r["lines"], ["a", "b\rc", "�", ""])
        self.assertTrue(r["crlf"] and r["invalid_utf8"])

    def test_sehr_lange_zeile_ohne_zeichen_zu_zerschneiden(self):
        (self.p / "lang").write_text("€" * 3000 + "\nkurz")
        r = self.run_("read", path="lang")
        self.assertEqual((len(r["lines"][0]), r["long"], r["lines"][1]), (cv.MAX_LINE, [0], "kurz"))
        with mock.patch.object(cv, "CHUNK", 1000):
            self.assertEqual(self.alles("lang")[0], ["€" * 3000, "kurz"])
        for text in ("ä", "€", "😀"):
            b = ("x" + text).encode()
            for k in range(1, len(b) + 1):
                self.assertEqual(b[:cv._utf8_end(b[:k])].decode(), "x" if k < len(b) else "x" + text)

    def test_binaer_und_groesse(self):
        (self.p / "b").write_bytes(b"abc\0def")
        self.fehler("binary", "read", path="b")
        (self.p / "spaet").write_bytes(b"a\n" * 10000 + b"\0")
        self.fehler("binary", "read", path="spaet")
        with open(self.p / "gross", "wb") as f:
            f.truncate(1 << 40)                  # dünn belegt, kostet keinen Platz
        self.fehler("too_large", "read", path="gross")
        self.assertEqual(self.run_("search", q="aa")["skipped"], {"binary": 2, "large": 1})

    def test_falsche_werte(self):
        (self.p / "a").write_text("a")
        for k, v in (("offset", -1), ("offset", "0"), ("offset", True), ("offset", 1.5), ("offset", 1 << 60),
                     ("line", -1), ("version", "x"), ("version", 5), ("version", "../../../../../x"), ("reveal", 1),
                     ("reveal", "true")):
            with self.subTest(k=k, v=v):
                self.fehler("bad_request", "read", path="a", **{k: v})
        self.assertEqual(self.run_("read", path="a", offset=500)["lines"], [])

    def test_geaendert_zwischen_und_waehrend_der_abschnitte(self):
        (self.p / "a").write_text("eins\n" * 5000)
        r = self.run_("read", path="a")
        (self.p / "a").write_text("zwei\n" * 5001)
        self.fehler("changed", "read", path="a", offset=r["next"], line=r["next_line"], version=r["version"])
        echt = cv._pread

        def schreibt(fd, size, offset):
            with open(self.p / "a", "a") as f:
                f.write("x")
            return echt(fd, size, offset)
        with mock.patch.object(cv, "_pread", schreibt):
            self.fehler("changed", "read", path="a")


class Geheimnisse(Basis):
    def test_namen(self):
        for p in (".env", "a/.env", ".ENV", ".env.local", ".env.production", "prod.env", ".env.bak", ".env~", " .env ",
                  ".e\u200bnv", "．env", ".npmrc", ".netrc", ".git-credentials", ".aws/credentials", ".ssh/config",
                  "x/.kube/config", ".docker/config.json", "secrets.yml", "Secrets.JSON", "credentials.json", "x.tfvars",
                  "terraform.tfstate.backup", "service-account-prod.json", "passwords.txt", ".git/config", "kubeconfig"):
            self.assertEqual(cv.sensitive(p), "secret", p)
        for p in ("id_rsa", "a/id_ed25519", "ID_ECDSA", "id_ed25519_sk", ".ssh/id_rsa", "server.key", "x.pem", "x.PEM.old",
                  "a.p12", "a.kdbx", "k.ppk", "release.keystore", "id_rsa.bak~", ".gnupg/private-keys-v1.d/ab"):
            self.assertEqual(cv.sensitive(p), "key", p)
        for p in ("", "a.py", "id_rsa.pub", ".env.example", "env.py", "environment.ts", "keys.py", "token.py",
                  "secrets_test.py", "monkey", "README.md", "config.json"):
            self.assertIsNone(cv.sensitive(p), p)

    def test_zugangsdaten_nur_mit_bestaetigung_und_audit(self):
        (self.p / ".env").write_text("API_TOKEN=abcdef\n")
        e = self.namen()[".env"]
        self.assertEqual((e["type"], e["secret"], e["open"]), ("file", "secret", True))
        self.fehler("secret", "read", path=".env")
        self.fehler("secret", "read", path=".env", reveal=False)
        self.assertEqual(self.audit, [])
        r = self.run_("read", path=".env", reveal=True)
        self.assertEqual((r["lines"], r["secret"], self.audit), (["API_TOKEN=abcdef"], "secret", [".env"]))

        def kaputt(_):
            raise cv.ViewError("audit")
        with self.assertRaises(cv.ViewError) as c:   # ohne Audit kein Inhalt
            cv.run(self.reg, self.pid, "read", {"path": ".env", "reveal": True}, kaputt)
        self.assertEqual(c.exception.code, "audit")
        res = self.run_("search", q="API_TOKEN")
        self.assertEqual((res["hits"], res["skipped"]), ([], {"secret": 1}))

    def test_reveal_ohne_geheimnis_steht_nicht_im_audit(self):
        (self.p / "a").write_text("a")
        self.run_("read", path="a", reveal=True)
        self.assertEqual(self.audit, [])

    def test_schluessel_nie(self):
        (self.p / "id_rsa").write_text("x")
        self.fehler("key", "read", path="id_rsa", reveal=True)
        for i, kopf in enumerate(("", "\ufeff", "\n\n  ")):
            (self.p / f"harmlos{i}.txt").write_text(f"{kopf}{PEM}\nnadel\n")
            self.fehler("key", "read", path=f"harmlos{i}.txt", reveal=True)
        (self.p / "putty").write_text("PuTTY-User-Key-File-3: x\nnadel")
        self.fehler("key", "read", path="putty", reveal=True)
        self.assertEqual(self.audit, [])
        (self.p / "test.py").write_text(f"K = '''\n{PEM}\nnadel\n'''\n")   # mitten in der Datei: nur nach Klick
        self.fehler("secret", "read", path="test.py")
        self.assertEqual(self.run_("read", path="test.py", reveal=True)["secret"], "secret")
        self.assertEqual(self.run_("search", q="nadel")["hits"], [])


class GanzeDatei(Basis):
    """Security-Review Bündel B5: Schlüssel werden in der ganzen Datei gesucht, in genau den ausgelieferten Bytes."""

    def test_abschnitt_hinter_dem_kopf(self):
        kopf = "x" * cv.SNIFF + "\n" + PEM + "\n"
        (self.p / "a.txt").write_text(kopf + "GEHEIMNADEL\n" + "y\n" * cv.CHUNK)
        for offset in (0, len(kopf), len(kopf) + 5, cv.CHUNK, 2 * cv.CHUNK):
            self.fehler("secret", "read", path="a.txt", offset=offset)
        self.assertEqual(self.audit, [])
        self.assertEqual(self.run_("read", path="a.txt", offset=len(kopf), reveal=True)["lines"][0], "GEHEIMNADEL")
        self.assertEqual(self.audit, ["a.txt"])
        self.assertEqual(self.run_("search", q="GEHEIMNADEL")["skipped"], {"secret": 1})

    def test_marke_weit_hinten_auch_nur_das_ende(self):
        ende = "-----END " + "RSA PRIVATE KEY-----"
        for i, marke in enumerate((PEM, ende, "PuTTY-User-Key-File-3: x", PEM.replace("BEGIN", "BE​GIN"))):
            (self.p / f"f{i}").write_text("nadel\n" + "z\n" * cv.CHUNK + "  # " + marke + "\n", encoding="utf-8")
            self.fehler("secret", "read", path=f"f{i}")
        self.assertEqual(self.run_("search", q="nadel")["hits"], [])

    def test_schluessel_in_json(self):
        (self.p / "dienst.txt").write_text(json.dumps({"private_key": PEM + "\nNADEL\n"}))
        self.fehler("secret", "read", path="dienst.txt")
        self.assertEqual(self.run_("search", q="NADEL")["hits"], [])

    def test_jede_stueckgrenze(self):
        for marke in (PEM, "\x1b[1m".join(PEM), "​".join(PEM)):
            roh = marke.encode()
            for schnitt in range(len(roh) + 1):
                s = cv.KeyScan()
                s.feed(b"a" * 300 + roh[:schnitt])
                s.feed(roh[schnitt:], True)
                self.assertEqual(s.result, "secret", (marke[:20], schnitt))
        s = cv.KeyScan()
        for teil in (b"a-----BE\x1b]" + b"x" * 1990, b"\x07GIN RSA PRIVATE KEY-----"):     # angefangene Steuerfolge
            s.feed(teil)
        s.feed(b"", True)
        self.assertEqual(s.result, "secret")
        s = cv.KeyScan()
        s.feed(b"a")
        for b in PEM.encode():      # mehr Unsichtbares als der aufgehobene Rest
            s.feed(bytes([b]) + "​".encode() * 500)
        s.feed(b"", True)
        self.assertEqual(s.result, "secret")
        s = cv.KeyScan()
        s.feed(b"-----BEGIN " + b"RSA PUBLIC KEY-----", True)
        self.assertIsNone(s.result)

    def test_gleiche_version_anderer_inhalt(self):
        f = self.p / "a.txt"
        f.write_bytes(b"x" * 99 + b"\n" + b"y" * 100)
        with mock.patch.object(cv, "_version", lambda st: "0" * 16):     # wie zwei Änderungen mit demselben Zeitstempel
            self.assertEqual(self.run_("read", path="a.txt", offset=100)["lines"], ["y" * 100])
            f.write_bytes(b"x\n" + PEM.encode().ljust(97) + b"\n" + b"K" * 100)
            self.fehler("secret", "read", path="a.txt", offset=100, version="0" * 16)

    def test_ausgeliefert_wird_was_geprueft_wurde(self):
        f = self.p / "a.txt"
        f.write_bytes(b"x" * 99 + b"\n" + b"y" * 100)
        echt, stand = cv._pread, []

        def tauschen(fd, size, offset):      # nach jedem Lesen steht etwas anderes in der Datei
            data = echt(fd, size, offset)
            stand.append(data)
            f.write_bytes(b"GEHEIMER-KOERPER".ljust(200, b"!"))
            return data
        with mock.patch.object(cv, "_version", lambda st: "0" * 16), mock.patch.object(cv, "_pread", tauschen):
            r = self.run_("read", path="a.txt", offset=100)
        self.assertEqual(r["lines"], ["y" * 100])
        self.assertEqual(len(stand), 1)

    def test_suche_nur_in_ganz_gelesenen_unveraenderten_dateien(self):
        f = self.p / "a.txt"
        f.write_text("sauber\n")
        echt = cv._pread

        def waechst(fd, size, offset):
            data = echt(fd, size, offset)
            with f.open("a") as h:
                h.write("mehr\n")
            return data
        with mock.patch.object(cv, "_pread", waechst):
            r = self.run_("search", q="sauber")
        self.assertEqual((r["hits"], r["skipped"]), ([], {"unreadable": 1}))

    def test_nicht_fertig_geprueft_braucht_den_klick(self):
        (self.p / "gross").write_text("a\n" * cv.SCAN_STEP)
        with mock.patch.object(cv, "SCAN_SECONDS", -1):
            self.fehler("secret", "read", path="gross")
            self.assertEqual(self.run_("read", path="gross", reveal=True)["secret"], "secret")
        self.assertEqual(self.audit, ["gross"])
        self.assertIsNone(self.run_("read", path="gross")["secret"], "ein Abbruch wird nicht gemerkt")

    def test_groesste_datei_bleibt_schnell(self):
        teil = "ä\n" * ((1 << 20) // 3)
        with (self.p / "gross").open("w", encoding="utf-8") as h:
            for _ in range(cv.MAX_VIEW >> 20):
                h.write(teil)
        t = time.monotonic()
        self.assertIsNone(self.run_("read", path="gross", offset=cv.CHUNK)["secret"])
        self.assertLess(time.monotonic() - t, 8)

    def test_hinweis_auf_klartext(self):
        js = (APP / "pages/coding.js").read_text(encoding="utf-8")
        html = (APP / "pages/parts/coding-code.html").read_text(encoding="utf-8")
        self.assertIn("stehen hier und in der Suche im Klartext", js)
        for text in (js, html):
            self.assertIn("are shown here and in the search as they are", text)


class Suche(Basis):
    def test_einfacher_text_kein_muster(self):
        (self.p / "a.py").write_text("eins\nx = (a+)+$ # Punkt.\n")
        (self.p / "b.py").write_text("aaaa\nXPunktX\n")
        self.assertEqual([h["path"] for h in self.run_("search", q="(a+)+$")["hits"]], ["a.py"])
        self.assertEqual([h["path"] for h in self.run_("search", q="Punkt.")["hits"]], ["a.py"])
        self.assertEqual(self.run_("search", q=".*")["hits"], [])
        self.assertNotIn("re.compile(q", (APP / "nuorb_code_view.py").read_text(encoding="utf-8"))

    def test_gross_klein_umlaute(self):
        (self.p / "a").write_text("STRASSE Öl\r\n")
        for q in ("straße", "ÖL", "öl"):
            self.assertEqual(self.run_("search", q=q)["hits"][0]["text"], "STRASSE Öl")
        self.assertEqual(self.run_("search", q="öl", case=True)["hits"], [])

    def test_treffer_fuehrt_zum_richtigen_abschnitt(self):
        for n in (1, 5, 11, 12, 300):
            (self.p / "a").write_text("".join(f"Zeile ä {i}\n" for i in range(1, n)) + "nadel\nende\n")
            h = self.run_("search", q="nadel")["hits"][0]
            self.assertEqual(h["line"], n)
            r = self.run_("read", path="a", offset=h["offset"], line=h["from_line"])
            self.assertFalse(r["starts_mid"])
            self.assertEqual(r["lines"][h["line"] - r["line"]], "nadel")
            self.assertEqual(h["line"] - h["from_line"], min(n - 1, cv.SEARCH_CONTEXT))

    def test_ungueltige_eingaben(self):
        for q in (None, "", "a", "x" * 201, "a\nb", "a\0b", 5, ["ab"], "a\ud800"):
            with self.subTest(q=q):
                self.fehler("bad_query", "search", q=q)
        self.fehler("bad_request", "search", q="ab", case="ja")

    def test_grenzen(self):
        for i in range(4):
            (self.p / f"f{i}").write_text("nadel\n" * 30)
        r = self.run_("search", q="nadel")
        self.assertEqual((len(r["hits"]), r["skipped"], r["stopped"]), (80, {"more": 4}, None))   # 4 Dateien mit weiteren Treffern
        with mock.patch.object(cv, "SEARCH_HITS", 25):
            r = self.run_("search", q="nadel")
        self.assertEqual((len(r["hits"]), r["stopped"]), (25, "hits"))
        with mock.patch.object(cv, "SEARCH_ENTRIES", 2):
            r = self.run_("search", q="nadel")
        self.assertEqual((r["files"], r["stopped"]), (2, "entries"))
        with mock.patch.object(cv, "SEARCH_BYTES", 400):
            r = self.run_("search", q="nadel")
        self.assertEqual((r["files"], r["stopped"]), (2, "bytes"))
        with mock.patch.object(cv, "SEARCH_SECONDS", -1):
            r = self.run_("search", q="nadel")
        self.assertEqual((r["hits"], r["stopped"]), ([], "time"))

    def test_lange_zeile_wird_ausschnitt(self):
        (self.p / "min.js").write_text("x" * 5000 + "NaDeL" + "y" * 5000)
        t = self.run_("search", q="nadel")["hits"][0]["text"]
        self.assertEqual(len(t), cv.SEARCH_SNIPPET)
        self.assertIn("NaDeL", t)

    def test_tiefe_und_uebersprungene_ordner(self):
        tief = self.p
        for _ in range(cv.MAX_DEPTH + 3):
            tief = tief / "d"
            tief.mkdir()
            (tief / "f").write_text("nadel")
        (self.p / "node_modules").mkdir()
        (self.p / "node_modules" / "x").write_text("nadel")
        r = self.run_("search", q="nadel")
        self.assertEqual(r["skipped"], {"folder": 1, "deep": 1})
        self.assertEqual(len(r["hits"]), cv.MAX_DEPTH - 1)
        for h in r["hits"]:                      # was die Suche zeigt, lässt sich auch öffnen
            self.run_("read", path=h["path"])

    def test_boesartige_eingabe_bleibt_schnell(self):
        (self.p / "a").write_text("a" * (cv.SEARCH_FILE - 1))
        t = time.monotonic()
        self.run_("search", q="a" * 199 + "b")
        self.assertLess(time.monotonic() - t, 3)
        for v in ("\x1b[" * 4000, "\x1b[" + ";" * 8000, " " * 8000 + "-----BEGIN " * 100):
            t = time.monotonic()
            self.assertIsNotNone(cv._text(v).text)
            cv.sensitive_content(v.encode())
            self.assertLess(time.monotonic() - t, 1)

    def test_nur_eine_suche_zugleich(self):
        self.assertTrue(cv._search_slot.acquire(blocking=False))
        try:
            self.fehler("busy", "search", q="ab")
            self.run_("list", path="")           # andere Anfragen gehen weiter
        finally:
            cv._search_slot.release()
        self.run_("search", q="ab")
        for _ in range(6):                       # Fehler geben den Platz zurück
            self.fehler("not_found", "read", path="fehlt")
        self.run_("list", path="")


class Aenderungen(unittest.TestCase):
    def test_dateien_und_zeilennummern(self):
        d = cv.parse_diff("--- a/x.py\n+++ b/x.py\n@@ -3,3 +3,4 @@ def f():\n a\n-b\n+c\n+d\n e\n"
                          "--- /dev/null\n+++ b/neu.txt\n@@ -0,0 +1 @@\n+hallo\n\\ No newline at end of file\n"
                          "--- a/alt.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n-weg\n")
        self.assertEqual([(f["path"], f["status"], f["added"], f["removed"], f["secret"]) for f in d["files"]],
                         [("x.py", "modified", 2, 1, None), ("neu.txt", "added", 1, 0, None),
                          ("alt.txt", "deleted", 0, 1, None)])
        self.assertEqual(d["files"][0]["lines"],
                         [["@", None, None, "@@ -3,3 +3,4 @@ def f():"], [" ", 3, 3, "a"], ["-", 4, None, "b"],
                          ["+", None, 4, "c"], ["+", None, 5, "d"], [" ", 5, 6, "e"]])
        self.assertEqual(d["files"][1]["lines"][-1][0], "~")

    def test_inhalt_taeuscht_keinen_dateiwechsel_vor(self):
        d = cv.parse_diff("--- a/boese.sql\n+++ b/boese.sql\n@@ -1,3 +1,3 @@\n--- a/harmlos\n+++ b/harmlos\n x\n y\n")
        self.assertEqual([f["path"] for f in d["files"]], ["boese.sql"])
        self.assertEqual([x[0] for x in d["files"][0]["lines"]], ["@", "-", "+", " ", " "])

    def test_gekuerztes_stueck_dann_neue_datei(self):
        d = cv.parse_diff("--- a/x\n+++ b/x\n@@ -1,90 +1,90 @@\n a\n-b\n--- a/y\n+++ b/y\n@@ -1 +1 @@\n-1\n+2\n")
        self.assertEqual([(f["path"], f["removed"]) for f in d["files"]], [("x", 1), ("y", 1)])

    def test_mehrdeutig_wird_markiert_und_uebernimmt_den_schutz(self):
        t = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n--- a/{0}\n+++ b/{0}\n@@ -9 +9 @@\n-1\n+2\n"
        f = cv.parse_diff(t.format("y"))["files"]
        self.assertEqual([(x["path"], x["ambiguous"], x["secret"]) for x in f], [("x", True, None)])
        f = cv.diff_view({"text": t.format(".env")})["files"]
        self.assertEqual([(x["ambiguous"], x["secret"], x["lines"]) for x in f], [(True, "secret", [])])

    def test_ohne_kopf_wird_zurueckgehalten(self):
        f = cv.diff_view({"text": "+TOKEN=abc\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-1\n+2\n+TOKEN=def\n"})["files"]
        self.assertEqual([(x["path"], x["secret"], x["withheld"], len(x["lines"])) for x in f],
                         [("", "unknown", True, 0), ("x", None, False, 3), ("", "unknown", True, 0)])
        self.assertNotIn("TOKEN", json.dumps(f))

    def test_git_koepfe(self):
        d = cv.parse_diff("diff --git a/x b/x\nindex 1..2 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-1\n+2\n"
                          "diff --git a/bild b/bild\nBinary files a/bild and b/bild differ\n"
                          "diff --git a/z b/z\n@@ -1 +1 @@\n-geheim\n+geheim\n")
        self.assertEqual([(f["path"], f["status"], f["secret"]) for f in d["files"]],
                         [("x", "modified", None), ("a/bild b/bild", "meta", None), ("a/z b/z", "meta", None),
                          ("", "unknown", "unknown")])

    def test_geheimnisse_nur_mit_schluessel_zum_inhalt(self):
        t = "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-A=1\n+A=geheim\n"
        f = cv.diff_view({"text": t})["files"][0]
        self.assertEqual((f["withheld"], f["lines"], f["added"]), (True, [], 1))
        audit: list[str] = []
        g = cv.diff_view({"text": t}, frozenset({f["key"]}), audit.append)["files"][0]
        self.assertEqual((g["withheld"], len(g["lines"]), audit), (False, 3, [".env"]))
        neu = cv.diff_view({"text": t.replace("geheim", "anders")}, frozenset({f["key"]}))["files"][0]
        self.assertTrue(neu["withheld"], "die Freigabe gilt nur für genau diesen Inhalt")
        k = cv.diff_view({"text": t.replace(".env", "id_rsa")})["files"][0]
        self.assertTrue(cv.diff_view({"text": t.replace(".env", "id_rsa")}, frozenset({k["key"]}))["files"][0]["withheld"])
        p = cv.diff_view({"text": f"--- /dev/null\n+++ b/t.txt\n@@ -0,0 +1 @@\n+{PEM}\n"})["files"][0]
        self.assertEqual((p["secret"], p["lines"]), ("key", []))
        um = cv.diff_view({"text": "--- a/.env\n+++ b/harmlos\n@@ -1 +1 @@\n-A=1\n+A=2\n"})["files"][0]
        self.assertTrue(um["withheld"], "auch der alte Name zählt")

    def test_grenzen_und_kaputte_eingaben(self):
        d = cv.parse_diff("--- a/x\n+++ b/x\n@@ -0,0 +1,9999 @@\n" + "+a\n" * 9999)
        self.assertTrue(d["truncated"])
        self.assertLessEqual(sum(len(f["lines"]) for f in d["files"]), cv.DIFF_LINES)
        d = cv.parse_diff("".join(f"--- a/{i}\n+++ b/{i}\n@@ -0,0 +1 @@\n+x\n" for i in range(300)))
        self.assertEqual((len(d["files"]), d["truncated"]), (cv.DIFF_FILES, True))
        d = cv.parse_diff("--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+" + "x" * 5000)
        self.assertTrue(d["long_lines"])
        self.assertTrue(cv.parse_diff("+" * (cv.DIFF_INPUT + 5))["truncated"])
        for x in (None, {}, {"text": None}, {"text": ""}, {"text": 5}, [], "x"):
            self.assertEqual(cv.diff_view(x)["files"], [])
        t = time.monotonic()
        cv.parse_diff("--- a\n+++ b\n" * 5000)
        self.assertLess(time.monotonic() - t, 2)


class Terminal(unittest.TestCase):
    @staticmethod
    def ev(typ: str, **data) -> dict:
        return {"type": "action." + typ, "ts": 1.0, "data": data}

    def test_kommandos_und_ausgaben(self):
        ev = self.ev
        r = cv.terminal_view([
            ev("started", id="1", tool="terminal", preview="pytest -q"),
            ev("started", id="2", tool="write_file", preview="a.py"),
            ev("finished", id="2", tool="write_file", preview="{}"),
            ev("finished", id="1", tool="terminal", error=False,
               preview=json.dumps({"output": "\x1b[31mrot\x1b[0m\x1b[2J\u202e", "exit_code": 1, "error": "Fehler"})),
            ev("started", id="3", tool="terminal", preview="sleep 1"),
            ev("started", id="4", tool="terminal", preview="x"), ev("unknown", id="4"),
            ev("started", id="5", tool="process", preview={"a": 1}),
            ev("finished", id="5", error=True, preview='{"output": "abgeschn'),
        ])["entries"]
        self.assertEqual([(x["command"], x["state"], x["exit_code"]) for x in r],
                         [("pytest -q", "failed", 1), ("sleep 1", "running", None), ("x", "unknown", None),
                          ('{"a": 1}', "failed", None)])
        self.assertEqual(r[0]["output"], "rot\x1b[2J\u202e\nFehler", "nur Farben fallen weg, der Rest bleibt sichtbar")
        self.assertEqual((r[3]["output"], r[3]["cut"]), ('{"output": "abgeschn', True))

    def test_grenzen_und_kaputte_eingaben(self):
        ev = self.ev
        r = cv.terminal_view([ev("started", id=str(i), tool="terminal", preview="x" * 9000) for i in range(150)])
        self.assertEqual((len(r["entries"]), r["truncated"]), (cv.TERM_ENTRIES, True))
        self.assertEqual((len(r["entries"][0]["command"]), r["entries"][0]["cut"]), (cv.TERM_TEXT, True))
        self.assertEqual(cv.terminal_view([None, 5, {}, {"type": "action.started"}, ev("finished", id="1"),
                                           {"type": [], "data": {}}])["entries"], [])
        for x in (None, 5, {"a": 1}):
            self.assertEqual(cv.terminal_view(x)["entries"], [])
        for preview in ("[" * 100000, '{"output": ["a"], "exit_code": true}', None, 7):
            cv.terminal_view([ev("started", id="1", tool="terminal"), ev("finished", id="1", preview=preview)])

    def test_schluessel_in_der_ausgabe(self):
        r = cv.terminal_view([self.ev("started", id="1", tool="terminal", preview="cat x"),
                              self.ev("finished", id="1", preview=json.dumps({"output": f"{PEM}\nabc"}))])["entries"][0]
        self.assertEqual((r["shown"], r["output"], r["command"], r["key"]), ("key", "", "", None))

    def eintrag(self, cmd: Any, out: Any = None, **k) -> dict:
        ev = [self.ev("started", id="1", tool="terminal", preview=cmd)]
        if out is not None:
            ev.append(self.ev("finished", id="1", preview=out))
        return cv.terminal_view(ev, **k)["entries"][0]

    def test_geschwaerzt_ohne_klick(self):
        """Kein Wert mit W-GEHEIM darf ohne Klick in der Antwort stehen, weder im Kommando noch in der Ausgabe."""
        w = "W-GEHEIM-abcdefgh"
        for text in (f"export API_TOKEN={w}", f'PASSWORD="a b {w}"', f"password='x {w}'x{w}", f"db_password_prod = {w}",
                     f"Authorization: Digest user=a, response={w}", f"Cookie: a=b; sid={w}", f"Authorization: Basic {w}",
                     f"curl -H 'X-Api-Key: {w}' x", f"tool --password {w}", f"tool --api-key='{w} {w}'", f"curl -u name:{w} x",
                     f"curl --user=name:{w}", f"sshpass -p {w} ssh x", f"mysql -u root -p{w}", f"https://n:{w}@example.org/x",
                     f"postgres://{w}@db/x", f"PASSWD={w}", f"credentials: {w}", "ghp_" + w.replace("-", ""),
                     "glpat-" + w, f"export TOKEN=\\\n  {w}", f'{{"client_secret": "{w}\\" {w}"}}',
                     f'{{\\"password\\": \\"{w} {w}\\"}}', f"SECRET=$'{w}'", f"token={w}" + " x" * 9000):
            for cmd, out in ((text, None), ("x", text), ("x", json.dumps({"output": text})),
                             ("x", json.dumps({"output": text})[:-2]), ("x", json.dumps({"output": json.dumps({"a": text})})[:-2])):
                with self.subTest(text=text[:60], out=str(out)[:40]):
                    e = self.eintrag(cmd, out)
                    self.assertNotIn("GEHEIM", json.dumps(e))
                    self.assertIn(e["shown"], ("redacted", "hidden"))
                    self.assertTrue(e["key"])

    def test_harmloses_bleibt_lesbar(self):
        for text in ("pytest -q", "ls -la src", "3 passed in 0.2s", "mkdir -p a/b", "git status", "https://example.org/x"):
            e = self.eintrag(text, text)
            self.assertEqual((e["shown"], e["command"], e["output"], e["key"]), ("plain", text, text, None))

    def test_erst_schwaerzen_dann_kuerzen(self):
        """Der Wert liegt genau auf der Schnittstelle: Nach dem Kürzen würde das Muster ihn nicht mehr erkennen."""
        wert = "ghp_" + "Ab1" * 12
        for teil in range(1, len(wert)):
            e = self.eintrag("x", "a " * ((cv.TERM_TEXT - teil) // 2) + wert + " ende" * 20)
            self.assertNotIn("ghp_A", e["output"])
            self.assertTrue(e["cut"])
            self.assertLessEqual(len(e["output"]), cv.TERM_TEXT)

    def test_bekannte_werte_und_anfang_am_ende(self):
        wert = "ganz normaler wert 12345"
        red = cv.Redactor(lambda: [wert, "kurz"])
        e = self.eintrag("echo " + wert, f"x {wert} y kurz", red=red)
        self.assertEqual((e["command"], e["output"]), ("echo ***", "x *** y kurz"))
        for rest in (wert[:12], wert[:12] + "...", wert[:5] + "…"):   # von Hermes mitten im Wert abgeschnitten
            self.assertEqual(self.eintrag("x", "wert: " + rest, red=red)["output"], "wert: ***")

    def test_schwaerzung_nicht_moeglich_heisst_verborgen(self):
        def kaputt():
            raise RuntimeError("Dateidienst weg")
        self.assertEqual([self.eintrag("ls", "a", red=cv.Redactor(kaputt))[k] for k in ("shown", "command", "output")],
                         ["hidden", "", ""])
        with mock.patch.object(cv, "REDACT_SECONDS", -1):
            self.assertEqual(self.eintrag("ls", "a")["shown"], "hidden")
        with mock.patch.object(cv, "REDACT_MAX", 5):
            e = self.eintrag("ls", "abcdef")
            self.assertEqual((e["shown"], e["command"], e["output"]), ("hidden", "ls", ""))

    def test_steuerzeichen_umgehen_die_schwaerzung_nicht(self):
        w = "W-GEHEIM-abcdefgh"
        for text in (f"API_TO\u200bKEN={w}", f"pass\x1b[2Kword={w}", f"pass\x08word={w}", f"API_TO\x1b[1mKEN={w}",
                     f"to\u2060ken:\u00ad {w}"):
            with self.subTest(text=text):
                self.assertNotIn("GEHEIM", json.dumps(self.eintrag("x", text)))
                self.assertNotIn("GEHEIM", json.dumps(self.eintrag(text)))

    def test_original_nur_fuer_genau_diesen_eintrag_und_mit_audit(self):
        ev = self.ev
        e1 = [ev("started", id="1", tool="terminal", preview="echo PASSWORD=eins"), ev("started", id="2", tool="terminal", preview="echo PASSWORD=eins")]
        a, b = cv.terminal_view(e1)["entries"]
        self.assertNotEqual(a["key"], b["key"], "gleicher Text, anderer Eintrag")
        audit: list[str] = []
        a2, b2 = cv.terminal_view(e1, reveal=frozenset({a["key"]}), on_reveal=audit.append)["entries"]
        self.assertEqual((a2["shown"], a2["command"], b2["shown"], len(audit)), ("revealed", "echo PASSWORD=eins", "redacted", 1))
        fertig = [*e1, ev("finished", id="1", preview="PASSWORD=zwei")]   # neuer Inhalt: alter Klick gilt nicht
        a3 = cv.terminal_view(fertig, reveal=frozenset({a["key"]}), on_reveal=audit.append)["entries"][0]
        self.assertEqual((a3["shown"], len(audit)), ("redacted", 1))
        self.assertNotIn("zwei", json.dumps(a3))

        def kaputt(_):
            raise cv.ViewError("audit")
        with self.assertRaises(cv.ViewError):
            cv.terminal_view(e1, reveal=frozenset({a["key"]}), on_reveal=kaputt)

    def test_schluessel_nie_auch_nicht_mit_klick(self):
        ende = "-----END " + "RSA PRIVATE KEY-----"
        for out in (PEM, "x " + PEM, f"abc\n{ende}", json.dumps({"output": PEM + "\nabc"})[:-6], "PuTTY-User-Key-File-3: x",
                    PEM.replace("BEGIN", "BE\u200bGIN"), PEM.replace("OPEN", "\x1b[1mOPEN"), "a" * 20000 + PEM):
            for cmd, o in (("x", out), (out, None)):
                with self.subTest(out=out[-60:], cmd=cmd[:10]):
                    with mock.patch.object(cv, "_key", lambda *a: "0" * 16):
                        e = self.eintrag(cmd, o, reveal=frozenset({"0" * 16}))
                    self.assertEqual((e["shown"], e["command"], e["output"], e["key"]), ("key", "", "", None))
        # Schlüsseldatei im Kommando: Ausgabe nie (auch ohne Kopfzeile), das Kommando bleibt lesbar
        for cmd in ("tail -n +2 ~/.ssh/id_rsa", "cat 'a/server.key'", "openssl rsa -in=x.pem"):
            e = self.eintrag(cmd, "b3BlbnNzaC1r", reveal=frozenset({"0" * 16}))
            self.assertEqual((e["command"], e["output"], e["blocked"], e["key"]), (cmd, "", True, None))
        # Datei mit Zugangsdaten im Kommando: Ausgabe erst nach Klick
        e = self.eintrag("cat .env", "DB=irgendwas")
        self.assertEqual((e["shown"], e["command"], e["output"]), ("hidden", "cat .env", ""))
        self.assertEqual(self.eintrag("cat .env", "DB=irgendwas", reveal=frozenset({e["key"]}))["output"], "DB=irgendwas")

    def test_schwaerzung_bleibt_schnell(self):
        for text in ("auth" * 4000, "eyJ" * 5000, "key" + " " * 16000, "-" * 16000, "a://" * 4000, "--token " * 2000,
                     "mysql " * 2700, '"' * 16000, "token=\"" + "\\" * 16000, "password" * 2000):
            t = time.monotonic()
            self.eintrag(text, text)
            self.assertLess(time.monotonic() - t, 8, text[:20])

    def test_vorschauen_fuer_die_ereignisliste(self):
        """Schlüssel seq|Art|Stelle von hinten im selben Datensatz: stabil, auch wenn vorn Ereignisse fehlen."""
        def e(seq, typ, **data):
            return {"seq": seq, "ts": 1.0, "type": typ, "data": data}
        events = [e(4, "action.started", id="1", tool="patch", preview="a"), e(4, "action.started", id="2", tool="patch", preview="b"),
                  e(5, "approval.pending", tool="terminal", command="echo TOKEN=geheim", description="d", args="API_KEY=geheim"),
                  e(6, "approval.pending", description="PASSWORD=geheim"), e(7, "output", text="x"), e(8, "action.started", id="3")]
        p = cv.task_view({"task": {}, "events": events})["previews"]
        self.assertEqual({k: v["command"] for k, v in p.items()},
                         {"4|action.started|2": "a", "4|action.started|1": "b", "5|approval.pending|1": "echo TOKEN=***",
                          "6|approval.pending|1": "PASSWORD=***"})
        self.assertNotIn("geheim", json.dumps(p))
        self.assertEqual(cv.task_view({"task": {}, "events": events[1:]})["previews"]["4|action.started|1"]["command"], "b")
        audit: list[str] = []
        k = p["5|approval.pending|1"]["key"]
        r = cv.task_view({"task": {}, "events": events}, [k], audit.append)["previews"]
        self.assertEqual((r["5|approval.pending|1"]["command"], len(audit)), ("echo TOKEN=geheim", 1))
        self.assertEqual(r["6|approval.pending|1"]["shown"], "redacted")

    def test_spaeter_gefilterte_antwort_der_aufgaben(self):
        """Filtert GET /api/tasks/{id} (und damit detail) später Diff und Vorschauen, läuft die Ansicht weiter."""
        def e(typ, **data):
            return {"seq": 1, "ts": 1.0, "type": typ, "data": data}
        for detail in ({"task": {}}, {"task": {"diff": None}, "events": None}, {"task": {"diff": {"at": 1, "withheld": True}}, "events": []},
                       {"task": {"diff": {"text": None, "files": ["a"]}}, "events": [{"seq": 1, "type": "action.started"}]},
                       {"task": {"diff": {"text": "***"}}, "events": [e("action.started", id="1", tool="terminal"),
                                                                      e("action.finished", id="1", tool="terminal", error=True),
                                                                      e("approval.pending", tool="terminal")]},
                       {"task": {}, "events": [e("action.started", id="1", tool="terminal", preview="***"),
                                               e("action.finished", id="1", preview={"withheld": True})]}):
            with self.subTest(detail=detail):
                r = cv.task_view(detail)
                self.assertEqual(set(r), {"diff", "terminal", "previews"})
                cv.reply(r)

    def test_reveal_pruefung(self):
        for bad in ("x", ["x"], [5], ["0" * 16] * 51, {"a": 1}, ["0" * 16 + "\n"]):
            with self.assertRaises(cv.ViewError):
                cv.task_view({"task": {}, "events": []}, bad)


class Quelltext(unittest.TestCase):
    """Das Modul liest nur: kein Prozess, kein Schreiben, kein Pfad ohne dir_fd."""

    def test_keine_programme_und_kein_schreiben(self):
        src = (APP / "nuorb_code_view.py").read_text(encoding="utf-8")
        baum = ast.parse(src)
        importe = {a.name.split(".")[0] for n in ast.walk(baum) if isinstance(n, ast.Import) for a in n.names} | \
            {(n.module or "").split(".")[0] for n in ast.walk(baum) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(importe & {"subprocess", "multiprocessing", "shutil", "pty", "ctypes", "socket", "httpx"}, set())
        os_namen = {n.attr for n in ast.walk(baum) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
                    and n.value.id == "os"}
        verboten = re.compile(r"system|popen|exec|spawn|fork|write|unlink|remove|rename|replace|rmdir|mkdir|makedirs|link|"
                              r"symlink|chmod|chown|truncate|O_(WRONLY|RDWR|CREAT|TRUNC|APPEND)")
        self.assertEqual([n for n in os_namen if verboten.search(n)], [])
        self.assertFalse([n for n in ast.walk(baum) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                          and n.func.id in ("open", "eval", "exec", "compile")])
        for n in ast.walk(baum):                 # jedes os.open geht über dir_fd, außer dem Wiederöffnen der Inode
            if isinstance(n, ast.Call) and ast.unparse(n.func) == "os.open":
                self.assertTrue(any(k.arg == "dir_fd" for k in n.keywords) or "/proc/self/fd/" in ast.unparse(n))

    def test_keine_route_fuer_geraete(self):
        src = (APP / "nuorb_code_view.py").read_text(encoding="utf-8")
        self.assertEqual(sorted(re.findall(r'APIRoute\("([^"]+)"', src)),
                         ["/api/code/projects/{pid}/{op}", "/api/code/tasks/{tid}"])
        for datei in ("ui_main.py", "ui_tasks.py"):
            text = (APP / datei).read_text(encoding="utf-8")
            self.assertNotIn("nuorb_code_view", text)
            self.assertNotIn("/api/code", text)


class Routen(Basis):
    """Mit echter FastAPI-App und nachgebautem Panel (Anmeldung, Audit)."""

    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from starlette.testclient import TestClient
        self.ok, self.log = True, []
        self.adm = SimpleNamespace(session_of=lambda r: {"x": 1} if self.ok else None, who=lambda r: "192.168.1.50",
                                   audit=lambda w, t: self.log.append((w, t)))
        self.detail: Any = {"task": {"diff": {"text": ""}}, "events": []}

        def detail(tid, limit):
            if isinstance(self.detail, Exception):
                raise self.detail
            return self.detail
        app = FastAPI()
        app.router.routes.extend(cv.routes(self.adm, lambda: self.reg, detail, lambda de, en: en))
        self.c = TestClient(app, raise_server_exceptions=False)
        self.tid = "t_" + "0" * 16

    def post(self, op: str, **body):
        return self.c.post(f"/api/code/projects/{self.pid}/{op}", json=body)

    def test_anmeldung_und_nur_post(self):
        self.ok = False
        for url in (f"/api/code/projects/{self.pid}/list", f"/api/code/tasks/{self.tid}"):
            self.assertEqual(self.c.post(url, json={}).status_code, 401)
            self.assertEqual(self.c.get(url).status_code, 405)

    def test_immer_json_mit_nosniff(self):
        (self.p / "seite.html").write_text("<script>alert(1)</script>")
        (self.p / "x.svg").write_text("<svg onload=alert(1)>")
        for r in (self.post("read", path="seite.html"), self.post("read", path="x.svg"), self.post("list"),
                  self.post("read", path="../x"), self.c.post(f"/api/code/tasks/{self.tid}", json={})):
            self.assertEqual(r.headers["content-type"], "application/json")
            self.assertEqual(r.headers["x-content-type-options"], "nosniff")
            self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(self.post("read", path="seite.html").json()["lines"], ["<script>alert(1)</script>"])

    def test_kaputte_anfragen(self):
        url = f"/api/code/projects/{self.pid}/list"
        for roh, st in ((b"", 400), (b"[]", 400), (b"{", 400), (b"[" * 10000, 400), (b"\xff", 400),
                        (b'{"path": "' + b"a" * cv.MAX_BODY + b'"}', 413)):
            self.assertEqual(self.c.post(url, content=roh).status_code, st, roh[:20])
        self.assertEqual(self.c.post(f"/api/code/projects/{self.pid}/write", json={}).status_code, 400)
        self.assertEqual(self.c.post("/api/code/projects/..%2f..%2fx/list", json={}).status_code, 404)
        self.assertEqual(self.c.post("/api/code/projects/p_x/list", json={}).json()["code"], "project")
        r = self.c.post(url, content=b'{"path": "\\ud800"}')
        self.assertEqual((r.status_code, r.json()["code"]), (400, "bad_path"))
        self.assertEqual(r.json()["detail"], "This path is not allowed.")

    def test_audit_mit_maskiertem_pfad(self):
        (self.p / "x\u202e.env").write_text("A=1")
        self.assertEqual(self.post("read", path="x\u202e.env").status_code, 403)
        self.assertEqual(self.log, [])
        self.assertEqual(self.post("read", path="x\u202e.env", reveal=True).status_code, 200)
        self.assertEqual(len(self.log), 1)
        self.assertIn(f"{self.pid} 'x\\u202e.env'", self.log[0][1])

        def kaputt(w, t):
            raise OSError("voll")
        self.adm.audit = kaputt
        r = self.post("read", path="x\u202e.env", reveal=True)
        self.assertEqual((r.status_code, r.json()["code"]), (503, "audit"))
        self.assertNotIn("lines", r.json())

    def test_aufgabe(self):
        self.detail = {"task": {"diff": {"text": "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-A=1\n+A=geheim\n"}},
                       "events": [Terminal.ev("started", id="1", tool="terminal", preview="\ud800")]}
        url = f"/api/code/tasks/{self.tid}"
        r = self.c.post(url, json={})
        self.assertEqual(r.status_code, 200)     # einzelnes Surrogat führt nicht zu Fehler 500
        self.assertNotIn("geheim", r.text)
        key = r.json()["diff"]["files"][0]["key"]
        self.assertIn("geheim", self.c.post(url, json={"reveal": [key]}).text)
        self.assertEqual(len(self.log), 1)
        self.assertEqual(self.c.post(url, json={"x": 1}).status_code, 400)
        self.assertEqual(self.c.post("/api/code/tasks/t_x", json={}).status_code, 400)
        import tasks_api
        self.detail = tasks_api.nt.TaskError("unbekannt")
        r = self.c.post(url, json={})
        self.assertGreaterEqual(r.status_code, 400)
        self.assertIn("detail", r.json())
        for _ in range(6):                       # Plätze sind wieder frei
            self.assertNotEqual(self.c.post(url, json={}).status_code, 429)

    def test_aufgabe_schwaerzt_und_nennt_das_original_im_audit(self):
        self.adm.TOKEN_PATTERNS = [re.compile("(nur)-panel-muster")]
        self.adm.env_secret_values = lambda: ["wert aus der env"]
        self.detail = {"task": {}, "events": [
            {"seq": 1, **Terminal.ev("started", id="1", tool="terminal", preview="echo wert aus der env nur-panel-muster")}]}
        url = f"/api/code/tasks/{self.tid}"
        r = self.c.post(url, json={})
        e = r.json()["terminal"]["entries"][0]
        self.assertEqual((e["command"], e["shown"]), ("echo *** nur***", "redacted"))
        self.assertNotIn("aus der env", r.text)
        self.assertEqual(self.log, [])
        self.assertIn("aus der env", self.c.post(url, json={"reveal": [e["key"]]}).text)
        self.assertEqual(len(self.log), 1)
        self.assertIn(e["key"], self.log[0][1])
        self.assertNotIn("aus der env", self.log[0][1])

        def kaputt(w, t):
            raise OSError("voll")
        self.adm.audit = kaputt
        r = self.c.post(url, json={"reveal": [e["key"]]})
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("aus der env", r.text)
        del self.adm.env_secret_values           # Panel ohne diese Bausteine: alles verborgen, kein Klartext
        e = self.c.post(url, json={}).json()["terminal"]["entries"][0]
        self.assertEqual((e["shown"], e["command"]), ("hidden", ""))


class PanelEinbindung(unittest.TestCase):
    """Echtes Panel (admin_main mit eigenem server-Modul): Routen, Anmeldung und CSRF-Schutz der Middleware."""

    def test_im_panel(self):
        d = temp_ordner("code-panel")
        env = {"NUORB_HOME": str(d), "ADMIN_DATA": str(d / "data"), "HERMES_HOME": str(d / "hermes"),
               "HERMES_BIN": str(d / "fehlt/hermes"), "NUORB_UI_SETTINGS": str(d / "ui.json"),
               "ADMIN_CTL_DIR": str(d / "ctl"), "ADMIN_CERTS": str(d / "certs"), "NUORB_UI_STATIC": str(d / "static")}
        os.environ.pop("NUORB_HFS_SOCKET", None)
        try:
            lade("server", SRC / "admin/server.py", env)
            am = lade("nuorb_admin_main_code", APP / "admin_main.py", env)
        except ImportError as exc:
            self.skipTest(f"Abhängigkeit fehlt lokal: {exc}")
        finally:
            sys.modules.pop("server", None)
        from fastapi.testclient import TestClient
        pfade = {(getattr(r, "path", None), m) for r in am.app.routes for m in (getattr(r, "methods", None) or ())}
        self.assertIn(("/api/code/projects/{pid}/{op}", "POST"), pfade)
        self.assertIn(("/api/code/tasks/{tid}", "POST"), pfade)
        self.assertFalse([p for p, _ in pfade if str(p).startswith("/internal") and "code" in str(p)])
        self.assertIn("coding-code", am.PARTS)
        c = TestClient(am.app, base_url="https://192.168.1.50:8444", client=("172.16.0.60", 50000))
        url = "/api/code/projects/p_" + "0" * 16 + "/list"
        self.assertEqual(c.post(url, json={}).status_code, 403, "ohne Kopf X-NuOrb")
        self.assertEqual(c.post(url, json={}, headers={"X-NuOrb": "1"}).status_code, 401, "ohne Anmeldung")
        self.assertEqual(c.post(url, json={}, headers={"X-NuOrb": "1", "Origin": "https://example.org"}).status_code, 403)
        (d / "zustand").mkdir(mode=0o700)
        am._projects_reg = am.nuorb_projects.Registry(d / "zustand", local_root=str(d), sandbox_root="")
        with mock.patch.object(am.adm, "session_of", lambda r: {"exp": 0}):
            r = c.post(url, json={}, headers={"X-NuOrb": "1"})
        self.assertEqual((r.status_code, r.headers["x-content-type-options"]), (400, "nosniff"))
        self.assertIn("script-src 'self'", r.headers["content-security-policy"])
        self.assertEqual(c.get("/static/docker/parts/coding-code.html").status_code, 401)


if __name__ == "__main__":
    unittest.main()
