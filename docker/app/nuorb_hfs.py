#!/usr/bin/env python3
"""NuOrb-Server (Docker): Hermes-Dateidienst (ab v0.7.8, M5).

Das Admin-Panel läuft als nuorb ohne jede Fähigkeit. Bis v0.7.7 bearbeitete es die Dateien von Hermes (/opt/data,
0700 hermes) mit CHOWN, DAC_OVERRIDE und FOWNER und gab danach den Besitz zurück: dateiseitig root-gleich, und jeder
Symlink, den hermes unter /opt/data unterschob, lenkte diese Rechte um. Jetzt erledigt das dieser Dienst ALS hermes:

  * serve: Unix-Socket (Ordner /run/nuorb-hfs, hermes:nuorb 2750), Anfragen nur von nuorb (SO_PEERCRED), feste
    Operationen (stat, read, write, unlink, rmdir, mkdir, list, glob, tail, hermes-CLI mit erlaubtem Unterbefehl,
    Gateway-Status/-Neustart, Stimmen-Download, Smart-Home-Test). Pfade nur unter HERMES_HOME.
  * HPath: pathlib-artiger Pfad im Panel, dessen Methoden über den Dienst gehen. install(adm) setzt ihn in
    nuorb-admin/server.py ein (HERMES_HOME, FILES, Protokolle, atomic_write, tail, run_hermes, Smart-Home-Test).

Sicherheit: Der Dienst hat genau die Rechte von hermes. Was hermes hier umbiegt, trifft nur hermes. Was er antwortet,
ist für das Panel Inhalt von hermes (so vertrauenswürdig wie config.yaml selbst). Das Panel führt nie mehr Code aus
dem Bereich von Hermes als nuorb aus (Hermes-CLI, Skill-Skripte).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import errno
import json
import os
import re
import secrets
import socket
import socketserver
import struct
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import Any

HOME = os.path.normpath(os.environ.get("HERMES_HOME", "/opt/data"))
SOCKET = os.environ.get("NUORB_HFS_SOCKET", "/run/nuorb-hfs/hfs.sock")
HERMES_BIN = os.environ.get("HERMES_BIN", "/opt/hermes/bin/hermes")
MAX_REQ = 24 << 20
MAX_READ = 16 << 20
CLI_ALLOWED = {"config", "fallback", "doctor", "status", "skills", "cron"}
VOICE_RE = re.compile(r"[a-z]{2}_[A-Z]{2}-[a-z0-9_]+-(x_low|low|medium|high)")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


# ------------------------------------------------------------------ Dienst (läuft als hermes)
def _path(p) -> str:
    if not isinstance(p, str) or not p.startswith("/") or "\0" in p:
        raise OSError(errno.EINVAL, "absoluter Pfad erwartet")
    n = os.path.normpath(p)
    if n != HOME and not n.startswith(HOME + "/"):
        raise OSError(errno.EACCES, "nur unter HERMES_HOME")
    return n


def _stat(p: str) -> dict:
    try:
        st = os.stat(p)
    except (FileNotFoundError, NotADirectoryError):
        return {"exists": False}
    import stat as S
    typ = "file" if S.S_ISREG(st.st_mode) else "dir" if S.S_ISDIR(st.st_mode) else "other"
    return {"exists": True, "type": typ, "size": st.st_size, "mtime": st.st_mtime, "mode": st.st_mode,
            "link": os.path.islink(p)}


def _write(p: str, data: bytes, mode: int | None) -> None:
    d, name = os.path.split(p)
    os.makedirs(d, mode=0o700, exist_ok=True)
    old = None
    try:
        old = os.stat(p).st_mode & 0o777
    except FileNotFoundError:
        pass
    for _ in range(20):
        tmp = os.path.join(d, f".{name[:40]}.{secrets.token_hex(6)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            break
        except FileExistsError:
            continue
    else:
        raise OSError(errno.EEXIST, "keine freie Zwischendatei")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, (mode if mode is not None else old if old is not None else 0o600) & 0o777)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _tail(p: str, lines: int) -> list[str]:
    lines = max(1, min(int(lines), 20000))
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            chunk = min(size, max(65536, lines * 400), MAX_READ)
            f.seek(size - chunk)
            data = f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return []
    return data.splitlines()[-lines:]


def gateway_slot() -> str | None:
    """Wie admin_main.gateway_slot: Hermes registriert sein Gateway unter /run/hermes-service/<name>."""
    root = "/run/hermes-service"
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return None
    for n in names:
        if "gateway" in n and os.path.exists(os.path.join(root, n, "supervise")):
            return os.path.join(root, n)
    return None


def _run(cmd: list[str], timeout: float, env: dict | None = None, cwd: str | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=timeout, env=env, cwd=cwd)
    except subprocess.TimeoutExpired:
        return 124, f"Zeitüberschreitung nach {timeout:.0f} s"
    except FileNotFoundError:
        return 127, f"{cmd[0]} nicht gefunden"
    return p.returncode, ANSI.sub("", p.stdout.decode("utf-8", "replace"))[-20000:]


def handle(req: dict) -> dict:
    op = req.get("op")
    if op == "stat":
        return _stat(_path(req.get("path")))
    if op == "read":
        p = _path(req.get("path"))
        mx = min(int(req.get("max") or MAX_READ), MAX_READ)
        with open(p, "rb") as f:
            data = f.read(mx + 1)
        if len(data) > mx:
            raise OSError(errno.EFBIG, "Datei zu groß")
        return {"data": base64.b64encode(data).decode()}
    if op == "write":
        p = _path(req.get("path"))
        if p == HOME:
            raise OSError(errno.EISDIR, "Ordner")
        mode = req.get("mode")
        _write(p, base64.b64decode(req.get("data") or ""), int(mode) if mode is not None else None)
        return {}
    if op == "unlink":
        p = _path(req.get("path"))
        try:
            os.unlink(p)
        except FileNotFoundError:
            if not req.get("missing_ok"):
                raise
        return {}
    if op == "rmdir":
        os.rmdir(_path(req.get("path")))
        return {}
    if op == "mkdir":
        p = _path(req.get("path"))
        if req.get("parents"):
            os.makedirs(p, mode=0o700, exist_ok=bool(req.get("exist_ok")))
        else:
            try:
                os.mkdir(p, 0o700)
            except FileExistsError:
                if not req.get("exist_ok"):
                    raise
        return {}
    if op == "list":
        p = _path(req.get("path"))
        entries: list[dict[str, object]] = []
        with os.scandir(p) as it:
            for e in it:
                entries.append({"name": e.name, "dir": e.is_dir()})
                if len(entries) >= 10000:
                    break
        return {"entries": entries}
    if op == "glob":
        p = _path(req.get("path"))
        pat = str(req.get("pattern") or "")
        if not pat or pat.startswith("/") or ".." in pat.split("/"):
            raise OSError(errno.EINVAL, "Muster")
        found: list[str] = []
        for m in Path(p).glob(pat):
            found.append(str(m))
            if len(found) >= 10000:
                break
        return {"paths": found}
    if op == "tail":
        return {"lines": _tail(_path(req.get("path")), int(req.get("lines") or 300))}
    if op == "hermes":
        args = req.get("args")
        if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args) or args[0] not in CLI_ALLOWED:
            raise OSError(errno.EPERM, "Unterbefehl nicht erlaubt")
        timeout = max(1.0, min(float(req.get("timeout") or 90), 300.0))
        env = {"HOME": HOME, "HERMES_HOME": HOME, "PATH": "/opt/hermes/bin:/opt/hermes/.venv/bin:/usr/local/bin:/usr/bin:/bin",
               "LANG": "C.UTF-8", "NO_COLOR": "1", "TERM": "dumb"}
        code, out = _run([HERMES_BIN, *args], timeout, env=env, cwd=HOME)
        return {"code": code, "output": out}
    if op == "gateway":
        act = req.get("action")
        slot = gateway_slot()
        if act == "status":
            if not slot:
                return {"slot": None, "status": ""}
            code, out = _run(["s6-svstat", "-o", "up,pid,updownfor,normallyup", slot], 10)
            return {"slot": os.path.basename(slot), "status": out.strip() if code == 0 else ""}
        if act == "restart":
            if not slot:
                raise OSError(errno.ENOENT, "Gateway nicht gefunden")
            code, out = _run(["s6-svc", "-r", slot], 10)
            return {"ok": code == 0, "output": out[-200:]}
        raise OSError(errno.EINVAL, "Aktion")
    if op == "fetch_voice":
        v = str(req.get("voice") or "")
        if not VOICE_RE.fullmatch(v):
            raise OSError(errno.EINVAL, "Stimmenname")
        subprocess.Popen(["/opt/nuorb/venv/bin/python", "-I", "/opt/nuorb/app/fetch_models.py", "voice", v],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"started": v}
    if op == "smarthome_probe":
        script = os.environ.get("NUORB_SMARTHOME_MCP") or "/opt/nuorb/smarthome/smarthome_mcp.py"
        cmd = ["/usr/bin/python3", "-I", script, "--satz", "raeume", "{}", "--zugang", os.path.join(HOME, "smarthome.env")]
        code, out = _run(cmd, 25, cwd=HOME)
        return {"code": code, "output": out}
    if op == "narrow_reset":
        # Umschalten auf eng (A1): Sollzustand der Dateien unter /opt/data (Plugin-Ordner, Gateway-Hooks, ssh, .env,
        # Cron-Skripte, fremde Hook-Zustimmungen), wie first_run beim Start. Immer „eng“: strenger geht nicht falsch.
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import nuorb_common as jc
        notes = jc.reset_exec_files(Path(HOME), "narrow") + jc.allow_policy_hooks(Path(HOME), mode="narrow")
        res: dict = {"notes": [str(n)[:300] for n in notes[:200]]}
        if req.get("kill_hermes"):
            res["_after"] = "kill_hermes"   # erst nach der Antwort (Handler)
        return res
    raise OSError(errno.EINVAL, f"unbekannte Operation {op!r}")


KILL_DELAY = 1.0   # Sekunden zwischen Antwort und kill(-1) bei narrow_reset


def can_kill_hermes() -> bool:
    """Läuft dieser Prozess als hermes (echte und effektive uid), nicht als root?"""
    import pwd
    try:
        uid = pwd.getpwnam("hermes").pw_uid
    except KeyError:
        return False
    return uid != 0 and os.geteuid() == uid and os.getuid() == uid


def kill_hermes_processes(rounds: int = 3) -> bool:
    """Alle anderen Prozesse des Benutzers hermes beenden (kill(-1) trifft unter Linux den Aufrufer nicht): Reste aus
    einem erweiterten Lauf (nohup, setsid, Schleifen), die config.yaml nach der Prüfung des Guards wieder ändern
    könnten. root-s6 startet profile-gateways (s6-svscan als hermes, darunter das Gateway mit Guard), nuorb-stt und
    nuorb-stt-log neu; dieser Dienst selbst läuft weiter. Nur als hermes, nie als root (kill(-1) als root träfe alles)."""
    import signal
    import time
    if not can_kill_hermes():
        return False
    for _ in range(rounds):   # mehrmals: was zwischen zwei Runden noch geforkt wurde, trifft die nächste
        try:
            os.kill(-1, signal.SIGKILL)
        except ProcessLookupError:
            pass
        time.sleep(0.2)
    return True


def allowed_clients() -> set[int]:
    raw = os.environ.get("NUORB_HFS_CLIENTS", "")
    if raw:
        return {int(x) for x in raw.split(",") if x.strip().isdigit()}
    import pwd
    try:
        return {pwd.getpwnam("nuorb").pw_uid}
    except KeyError:
        return set()


def peer_uid(sock: socket.socket) -> int:
    creds = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", creds)[1]


class Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        try:
            uid = peer_uid(self.request)
        except OSError:
            return
        if uid not in self.server.clients:   # type: ignore[attr-defined]
            self._send({"ok": False, "errno": errno.EPERM, "error": "nicht erlaubt"})
            return
        after = None
        line = self.rfile.readline(MAX_REQ + 1)
        if len(line) > MAX_REQ:
            self._send({"ok": False, "errno": errno.E2BIG, "error": "Anfrage zu groß"})
            return
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("kein Objekt")
            res = {"ok": True, **handle(req)}
            after = res.pop("_after", None)
        except OSError as exc:
            res = {"ok": False, "errno": exc.errno or errno.EIO, "error": exc.strerror or str(exc)}
        except (ValueError, TypeError) as exc:
            res = {"ok": False, "errno": errno.EINVAL, "error": str(exc)[:200]}
        except Exception as exc:   # nie den Dienst beenden
            res = {"ok": False, "errno": errno.EIO, "error": f"{exc.__class__.__name__}"}
        kill = bool(res.get("ok") and after == "kill_hermes" and can_kill_hermes())
        if after == "kill_hermes":
            res["kill"] = kill
        self._send(res)
        if kill:
            # Bewusster, kontrollierter Containerneustart: kill(-1) beendet auch das Hauptprogramm (gateway run als
            # hermes), Docker startet den Container neu (restart: unless-stopped). Erst die Antwort vollständig an das
            # Panel, dann Pause, damit das Panel seine eigene Antwort an den Browser noch senden kann.
            with contextlib.suppress(OSError):
                self.wfile.flush()
            time.sleep(KILL_DELAY)
            kill_hermes_processes()

    def _send(self, d: dict) -> None:
        try:
            self.wfile.write(json.dumps(d).encode() + b"\n")
        except OSError:
            pass


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False


def make_server(path: str = SOCKET, clients: set[int] | None = None) -> Server:
    # Bewusst akzeptierte Grenze (Review A9): der Socket-Ordner gehört hermes, hermes kann den Socket ersetzen und dem
    # Panel Antworten unterschieben. Das Panel schickt dorthin nichts, was hermes nicht ohnehin lesen darf, und
    # behandelt Antworten als Inhalt von hermes (nie als vertrauenswürdig). Keine Verhaltensänderung.
    try:
        os.unlink(path)   # alter Socket eines früheren Laufs (der Ordner gehört hermes)
    except FileNotFoundError:
        pass
    srv = Server(path, Handler)
    os.chmod(path, 0o660)
    srv.clients = clients if clients is not None else allowed_clients()   # type: ignore[attr-defined]
    return srv


# ------------------------------------------------------------------ Client und HPath (im Panel, als nuorb)
def _is_int(v, lo: int, hi: int) -> bool:
    return type(v) is int and lo <= v <= hi        # kein bool, keine Kommazahl


def _is_path_under(v, base: str) -> bool:
    """Absoluter, schon bereinigter Pfad unterhalb von base."""
    return isinstance(v, str) and "\0" not in v and v.startswith(base.rstrip("/") + "/") and os.path.normpath(v) == v


def _answer_problem(op: str, res: dict, kw: dict) -> str | None:
    """Antwort prüfen, bevor das Panel oder der Proxy ein Feld benutzt (Review 3d Z11). Der Dienst läuft als hermes und
    kann alles schicken. Gibt das erste unpassende Feld zurück, sonst None."""
    if op == "stat":
        if type(res.get("exists")) is not bool:
            return "exists"
        if not res["exists"]:
            return None
        if not isinstance(res.get("type"), str):
            return "type"
        if type(res.get("link", False)) is not bool:
            return "link"
        if not _is_int(res.get("size"), 0, 1 << 62):
            return "size"
        if not _is_int(res.get("mode"), 0, 0o777777):
            return "mode"
        mt = res.get("mtime")                      # Jahr 68 bis 5138, passt in datetime. NaN fällt beim Vergleich durch
        return None if isinstance(mt, (int, float)) and not isinstance(mt, bool) and -6e10 <= mt <= 1e11 else "mtime"
    if op == "read":
        return None if isinstance(res.get("data"), str) else "data"
    if op == "list":
        e = res.get("entries")
        ok = isinstance(e, list) and len(e) <= 10000 and all(
            isinstance(x, dict) and isinstance(x.get("name"), str) and x["name"] not in ("", ".", "..")
            and "/" not in x["name"] and "\0" not in x["name"] for x in e)
        return None if ok else "entries"
    if op == "glob":
        e, base = res.get("paths"), os.path.normpath(str(kw.get("path") or "/"))
        return None if isinstance(e, list) and len(e) <= 10000 and all(_is_path_under(x, base) for x in e) else "paths"
    if op == "tail":
        e = res.get("lines")
        return None if isinstance(e, list) and len(e) <= 20000 and all(isinstance(x, str) for x in e) else "lines"
    if op in ("hermes", "smarthome_probe"):        # ein fehlender Code darf nie als Erfolg (0) gelten
        if not _is_int(res.get("code"), -255, 255):
            return "code"
        return None if isinstance(res.get("output"), str) else "output"
    if op == "gateway" and kw.get("action") == "status":
        slot = res.get("slot")
        if not (slot is None or (isinstance(slot, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,127}", slot))):
            return "slot"
        return None if isinstance(res.get("status"), str) else "status"
    if op == "narrow_reset":
        n = res.get("notes")
        if not (isinstance(n, list) and len(n) <= 200 and all(isinstance(x, str) for x in n)):
            return "notes"
        return None if type(res.get("kill", False)) is bool else "kill"
    return None                                    # write, unlink, rmdir, mkdir, fetch_voice, restart: kein Feld benutzt


class Client:
    def __init__(self, path: str = SOCKET):
        self.path = path
        self.deadline: Any = None   # ContextVar mit der Frist der ganzen Anfrage (install), begrenzt jeden Aufruf (Z9)

    def call(self, op: str, timeout: float = 30, max_answer: int = MAX_REQ * 2, **kw) -> dict:
        """timeout gilt für den ganzen Aufruf: verbinden, senden und alle Lesevorgänge zusammen (Review 3c Y2). Die
        Gegenseite läuft als hermes und könnte sonst mit einem Byte je Frist beliebig lange hinhalten. Nur bei „hermes“
        (Hermes-CLI) ist timeout die Laufzeit des Befehls, dort kommen 15 s dazu. max_answer: größte Antwort."""
        end = time.monotonic() + timeout + (15 if op == "hermes" else 0)
        whole = self.deadline.get() if self.deadline is not None else None
        if whole is not None:
            end = min(end, whole)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

        def rest() -> None:
            left = end - time.monotonic()
            if left <= 0:
                raise OSError(errno.ETIMEDOUT, "Hermes-Dateidienst antwortet nicht rechtzeitig")
            s.settimeout(left)
        try:
            try:
                rest()
                s.connect(self.path)
            except OSError as exc:
                raise OSError(exc.errno or errno.ECONNREFUSED, f"Hermes-Dateidienst nicht erreichbar ({exc.strerror})") from None
            body = {"op": op, **kw}
            if op == "hermes":
                body["timeout"] = timeout
            rest()
            s.sendall(json.dumps(body).encode() + b"\n")   # die Frist des Sockets gilt für das ganze Senden
            buf = bytearray()
            while not buf.endswith(b"\n"):
                rest()
                b = s.recv(1 << 20)
                if not b:
                    break
                buf += b
                if len(buf) > max_answer:
                    raise OSError(errno.E2BIG, "Antwort zu groß")
        finally:
            s.close()
        try:
            res = json.loads(buf)
            if not isinstance(res, dict):
                raise ValueError("kein Objekt")
        except (ValueError, RecursionError):
            raise OSError(errno.EIO, "Hermes-Dateidienst: keine Antwort") from None
        if res.get("ok") is not True:
            num, text = res.get("errno"), res.get("error")
            raise OSError(num if _is_int(num, 1, 4095) else errno.EIO,
                          text[:300] if isinstance(text, str) and text else "Fehler")
        bad = _answer_problem(op, res, kw)
        if bad:
            raise OSError(errno.EIO, f"Hermes-Dateidienst: Antwort ungültig ({bad})")
        return res


class HPath(PurePosixPath):
    """Pfad im Bereich von Hermes. Rechnen wie PurePosixPath, Zugriffe über den Hermes-Dateidienst (als hermes).
    Ein versehentlicher direkter Zugriff (open, os.*) scheitert laut statt still mit den Rechten von nuorb."""
    client: Client | None = None

    def __fspath__(self):
        raise TypeError(f"{self}: Datei von Hermes, nur über den Hermes-Dateidienst")

    @classmethod
    def _c(cls) -> Client:
        if cls.client is None:
            raise OSError(errno.ENOTCONN, "Hermes-Dateidienst nicht eingerichtet")
        return cls.client

    def _st(self) -> dict:
        return self._c().call("stat", path=str(self))

    def exists(self, *, follow_symlinks: bool = True) -> bool:
        return bool(self._st().get("exists"))

    def is_file(self) -> bool:
        return self._st().get("type") == "file"

    def is_dir(self) -> bool:
        return self._st().get("type") == "dir"

    def is_symlink(self) -> bool:
        return bool(self._st().get("link"))

    def stat(self, *, follow_symlinks: bool = True):
        st = self._st()
        if not st.get("exists"):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(self))
        return SimpleNamespace(st_size=st["size"], st_mtime=st["mtime"], st_mode=st["mode"])

    def read_bytes(self) -> bytes:
        data = self._c().call("read", path=str(self), timeout=10)["data"]
        try:
            return base64.b64decode(data, validate=True)
        except ValueError:
            raise OSError(errno.EIO, "Hermes-Dateidienst: Antwort ungültig (data)") from None

    def read_text(self, encoding: str | None = "utf-8", errors: str | None = None) -> str:
        return self.read_bytes().decode(encoding or "utf-8", errors or "strict")

    def write_bytes(self, data: bytes, mode: int | None = None) -> int:
        self._c().call("write", path=str(self), data=base64.b64encode(bytes(data)).decode(), mode=mode)
        return len(data)

    def write_text(self, data: str, encoding: str | None = "utf-8", errors: str | None = None, newline=None) -> int:
        return self.write_bytes(data.encode(encoding or "utf-8", errors or "strict"))

    def unlink(self, missing_ok: bool = False) -> None:
        self._c().call("unlink", path=str(self), missing_ok=missing_ok)

    def rmdir(self) -> None:
        self._c().call("rmdir", path=str(self))

    def mkdir(self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        self._c().call("mkdir", path=str(self), parents=parents, exist_ok=exist_ok)

    def iterdir(self):
        for e in self._c().call("list", path=str(self))["entries"]:
            yield self / e["name"]

    def glob(self, pattern: str, **_kw):
        return [type(self)(p) for p in self._c().call("glob", path=str(self), pattern=pattern)["paths"]]

    def rglob(self, pattern: str, **_kw):
        return self.glob("**/" + pattern)

    def resolve(self, strict: bool = False) -> "HPath":
        return type(self)(os.path.normpath(str(self)))

    def open(self, *a, **kw):
        raise TypeError(f"{self}: Datei von Hermes, nur über den Hermes-Dateidienst")


def install(adm, socket_path: str = SOCKET, home: str | None = None) -> Client:
    """nuorb-admin/server.py (adm) auf den Hermes-Dateidienst umstellen. Alles unter HERMES_HOME wird HPath."""
    home = os.path.normpath(home or str(adm.HERMES_HOME))
    c = Client(socket_path)
    c.deadline = getattr(adm, "REQUEST_DEADLINE", None)   # fehlt nur in Tests mit nachgebildetem Panel
    HPath.client = c
    root = HPath(home)

    def conv(p):
        s = str(p)
        if isinstance(p, HPath) or not (s == home or s.startswith(home + "/")):
            return p
        return root / os.path.relpath(s, home) if s != home else root

    adm.HERMES_HOME = root
    for k, (p, kind) in list(adm.FILES.items()):
        adm.FILES[k] = (conv(p), kind)
    for k, v in list(getattr(adm, "LOG_SOURCES", {}).items()):
        if v[0] == "file":
            adm.LOG_SOURCES[k] = ("file", conv(v[1]), v[2])
    if hasattr(adm, "SKILL_PROBE"):
        adm.SKILL_PROBE.clear()      # Skripte aus dem Bereich von Hermes nie als nuorb ausführen
    if hasattr(adm, "SKILL_ACCESS"):
        for k, (f, keys) in list(adm.SKILL_ACCESS.items()):
            adm.SKILL_ACCESS[k] = (conv(f), keys)
    if hasattr(adm, "SH_INSTALLED"):
        adm.SH_INSTALLED = conv(adm.SH_INSTALLED)

    orig_write = adm.atomic_write

    def atomic_write(path, data, mode=None):
        if isinstance(path, HPath):
            path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data, mode=mode)
            return
        orig_write(path, data, mode)

    adm.atomic_write = atomic_write
    orig_tail = getattr(adm, "tail", None)

    def tail(path, lines):
        if isinstance(path, HPath):
            return c.call("tail", path=str(path), lines=int(lines))["lines"]
        return orig_tail(path, lines) if orig_tail else []

    adm.tail = tail

    async def run_hermes(*args: str, timeout: float = 90) -> tuple[int, str]:
        try:
            r = await asyncio.to_thread(c.call, "hermes", timeout=timeout, args=list(args))
        except OSError as exc:
            return 127, str(exc.strerror or exc)
        return r["code"], adm.redact_text(r["output"])[-6000:]

    adm.run_hermes = run_hermes

    if hasattr(adm, "sh_probe"):
        async def sh_probe() -> tuple[bool, str]:
            from fastapi import HTTPException
            if not adm.sh_script():
                raise HTTPException(409, "Das Smart-Home-Modul fehlt auf diesem Server.")
            if not adm.FILES["smarthome"][0].exists():
                raise HTTPException(409, "Noch kein Smart-Home-Zugang gespeichert.")
            if not any(adm.sh_read()[1].values()):
                raise HTTPException(409, "Kein Smart-Home-System eingeschaltet.")
            try:
                r = await asyncio.to_thread(c.call, "smarthome_probe", timeout=30)
            except OSError as exc:
                raise HTTPException(503, f"Hermes-Dateidienst: {exc.strerror or exc}") from None
            if r.get("code") == 124:
                raise HTTPException(504, "Das Smart-Home-System hat nicht rechtzeitig geantwortet.")
            text = adm.redact_text(str(r.get("output") or "")).strip()
            for k, v in adm.sh_read()[0].items():
                if k in adm.SH_MASK and len(v) >= 4:
                    text = text.replace(v, "•••")
            return r.get("code") == 0, text[:2000]

        adm.sh_probe = sh_probe
    return c


def main(argv: list[str]) -> int:
    if argv[1:2] != ["serve"]:
        print("usage: nuorb_hfs.py serve", file=sys.stderr)
        return 2
    srv = make_server()
    if not srv.clients:   # type: ignore[attr-defined]
        print("[nuorb-hfs] no client user (nuorb) found, refusing to serve", flush=True)
        return 1
    print(f"[nuorb-hfs] Hermes file service on {SOCKET} (as uid {os.geteuid()})", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
