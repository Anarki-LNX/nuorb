#!/usr/bin/env python3
"""NuOrb: gemeinsamer Rahmen der Testskripte auf dem Rechner (Review Welle 3b X9). Eine Stelle für Zielprüfung, Sperre
gegen parallele Läufe und Rücknahme. Shell-Skripte nutzen die Befehle über sec-e2e-lib.sh, Python-Skripte die Klasse Lauf.

  e2e_host.py name C [--neben]        geprüfter Containername (auch bei Aufruf mit einer Container-ID)
  e2e_host.py start C SKRIPT PID      "<lauf> <name>"; räumt vorher sichere Reste eines toten Laufs auf
  e2e_host.py guard NAME BEFEHL LAUF … Befehl von e2e_guard.py als root im Container
  e2e_host.py zurueck NAME LAUF       alles zurück, Protokoll (und damit die Sperre) bleibt offen
  e2e_host.py ende NAME LAUF          alles zurück, Protokoll schließen
  e2e_host.py fremd SB LAUF list|read PFAD  Probe an /workspace als Unbeteiligter (other_probe)

Exit: 0 gut, 1 Rücknahme mit Konflikt, 97 Ausgangszustand unbekannt oder anderer Lauf aktiv, 98 kein Testcontainer,
99 Container nicht gefunden. Bei 97 bis 99 wurde im Container nichts geändert (97: höchstens eigene Reste eines toten
Laufs zurückgenommen).

Als Testcontainer gilt nur, wer ALLE Bedingungen erfüllt, der Name allein reicht nicht:
  * Name nach NAME_RE (nuorb-test…, nuorb-ci…, nuorb-sbx…), aus docker inspect, nie aus dem Aufruf,
  * kein Volume und kein Compose-Projekt einer echten Installation (nuorb, nuorb_*),
  * beim NuOrb-Container liegen /opt/data und /opt/nuorb-state in benannten Test-Volumes (VOLUME_RE), kein Bind-Mount.
Weiterer Schutz: Alles, was ersetzt oder geändert wird, sichert e2e_guard.py vorher."""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

HIER = Path(__file__).resolve().parent
GUARD = HIER / "e2e_guard.py"
W1 = HIER / "w1_e2e.py"
SANDBOX = HIER / "e2e_sandbox.py"
PY = "/opt/nuorb/venv/bin/python"
NAME_RE = re.compile(r"nuorb-(test|ci|sbx)[a-z0-9]*(-[a-z0-9]+)*")
VOLUME_RE = re.compile(r"nuorb-(test|ci|sbx|mig|v[0-9]{3})[a-z0-9]*([-.][a-z0-9]+)*_[a-z_]+")
MAIN_MOUNTS = ("/opt/data", "/opt/nuorb-state")


class Abbruch(Exception):
    def __init__(self, code: int, text: str):
        super().__init__(text)
        self.code = code


def docker(*args: str, stdin: bytes | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          capture_output=True, timeout=timeout)


# ------------------------------------------------------------------ Zielprüfung
def target(ref: str, main: bool = True) -> str:
    """Geprüfter Name des Testcontainers. Abbruch 99 (nicht gefunden) oder 98 (kein Testcontainer)."""
    r = docker("inspect", "--type", "container", ref) if ref and not ref.startswith("-") else None
    try:
        info = json.loads(r.stdout) if r is not None and r.returncode == 0 else []
        c = info[0]
        name, mounts = c["Name"].lstrip("/"), c["Mounts"] or []
        project = ((c["Config"] or {}).get("Labels") or {}).get("com.docker.compose.project")
    except (ValueError, LookupError, TypeError, AttributeError):
        raise Abbruch(99, f"Container {ref!r} nicht gefunden oder nicht lesbar") from None
    if len(info) != 1 or not NAME_RE.fullmatch(name):
        raise Abbruch(98, f"{name} ist kein Testcontainer (erlaubt: nuorb-test…, nuorb-ci…, nuorb-sbx…), Abbruch")
    if project is not None and not project.startswith("nuorb-"):
        raise Abbruch(98, f"{name} gehört zum Compose-Projekt {project!r} (kein Testprojekt), Abbruch")
    found = {}
    for m in mounts:
        vol = m.get("Name") if m.get("Type") == "volume" else None
        if vol and re.match(r"nuorb_", vol):
            raise Abbruch(98, f"{name} nutzt das Volume {vol} einer echten Installation, Abbruch")
        found[m.get("Destination")] = vol
    for dest in MAIN_MOUNTS if main else ():
        if not VOLUME_RE.fullmatch(found.get(dest) or ""):
            raise Abbruch(98, f"{name}: {dest} liegt nicht in einem Test-Volume ({found.get(dest) or 'kein Volume'}), Abbruch")
    return name


def check_urls(name: str, *urls: str) -> None:
    """Gehören die Adressen zu diesem Container? Sonst änderte ein Testskript über HTTP eine andere Installation.
    Verglichen wird das Zertifikat der Adresse mit dem im Container, bevor ein Passwort gesendet wird."""
    r = docker("exec", "-u", "nuorb", name, "cat", "/opt/nuorb-state/nuorb/certs/server.crt")
    last = "-----END CERTIFICATE-----"
    try:
        own = ssl.PEM_cert_to_DER_cert(r.stdout.decode().partition(last)[0].strip() + f"\n{last}\n")
        for url in urls:
            u = urllib.parse.urlsplit(url)
            if u.scheme != "https" or ssl.PEM_cert_to_DER_cert(
                    ssl.get_server_certificate((u.hostname or "", u.port or 443), timeout=10)) != own:
                raise Abbruch(98, f"{url} gehört nicht zum Testcontainer {name} (anderes Zertifikat), Abbruch")
    except (OSError, ValueError) as exc:
        raise Abbruch(98, f"Adressen nicht sicher dem Testcontainer {name} zuzuordnen ({exc.__class__.__name__}), "
                          "Abbruch") from None


# ------------------------------------------------------------------ Besitzer eines Laufs
def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def _start_time(pid: int) -> str:
    """Startzeit des Prozesses (Feld 22 von /proc/<pid>/stat), leer, wenn es ihn nicht gibt oder er schon beendet ist."""
    f = _read(f"/proc/{pid}/stat").rpartition(")")[2].split()
    return f[19] if len(f) > 19 and f[0] not in ("Z", "X") else ""


def owner(pid: int) -> str:
    try:
        ns = os.readlink("/proc/self/ns/pid")
    except OSError:
        ns = ""
    d = {"rechner": socket.gethostname(), "boot": _read("/proc/sys/kernel/random/boot_id"), "ns": ns, "pid": pid,
         "start": _start_time(pid)}
    return base64.b64encode(json.dumps(d).encode()).decode()


def alive(enc: str) -> bool | None:
    """Läuft der Besitzer noch? None = nicht feststellbar (anderer Rechner oder anderer PID-Namespace)."""
    try:
        d = json.loads(base64.b64decode(enc, validate=True))
        me = json.loads(base64.b64decode(owner(os.getpid())))
        if d["rechner"] != me["rechner"] or not d["boot"] or not me["boot"] or not d["start"]:
            return None
        if d["boot"] != me["boot"]:
            return False                                  # der Rechner ist seitdem neu gestartet
        if not d["ns"] or d["ns"] != me["ns"]:
            return None
        return _start_time(int(d["pid"])) == d["start"]
    except (ValueError, KeyError, TypeError):
        return None


# ------------------------------------------------------------------ Befehle im Container
def guard(name: str, *args: str) -> str:
    """Antwort von e2e_guard.py. Läuft nichts: "FEHLER …" (nie leer)."""
    try:
        r = docker("exec", "-i", "-u", "root", name, PY, "-I", "-", *args, stdin=GUARD.read_bytes())
    except subprocess.TimeoutExpired:
        return "FEHLER e2e_guard.py antwortet nicht"
    return r.stdout.decode("utf-8", "replace").strip() or "FEHLER e2e_guard.py lief nicht im Container"


def w1(name: str, *args: str) -> str:
    """Befehl von w1_e2e.py als nuorb, Umgebung wie der Dienst."""
    r = docker("exec", "-i", "-u", "nuorb", name, "sh", "-c", '. /opt/nuorb/bin/nuorb-env && exec $PY -I - "$@"', "sh", *args,
               stdin=W1.read_bytes())
    return (r.stdout.decode("utf-8", "replace").strip().splitlines() or ["FEHLER w1_e2e.py lief nicht"])[-1]


def wait_ready(name: str, seconds: int = 180) -> bool:
    """Warten, bis docker exec geht und ein laufender Start fertig ist (sonst ändert das Produkt gleich noch etwas)."""
    end = time.monotonic() + seconds
    while True:
        s = docker("inspect", "--type", "container", "-f",
                   "{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", name).stdout.decode().split()
        if s[:1] == ["true"] and s[1:] != ["starting"] and docker("exec", "-u", "root", name, "true").returncode == 0:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(1)


def service(name: str, svc: str, up: bool) -> bool:
    """s6-Dienst stoppen oder starten und darauf warten."""
    flags = ("-wu", "-T", "10000", "-u") if up else ("-wD", "-T", "10000", "-d")
    return docker("exec", "-u", "root", name, "/command/s6-svc", *flags, f"/run/service/{svc}").returncode == 0


SLOT = "/run/hermes-service/gateway-default/run"
SLOT_TEXT = b"#!/bin/sh\nexec sleep 3600\n"


def rollback(name: str, run: str, how: str) -> tuple[bool, list[str]]:
    """Alles zurück, was im Protokoll von run steht. (vollständig?, Meldungen). Reihenfolge: Prozesse, Zugänge, Dienste
    anhalten, Dateien, Dienste starten, Slot, Sandbox."""
    msg: list[str] = []
    ok = True
    if not wait_ready(name):
        return False, [f"KONFLIKT {name} läuft nicht oder wird nicht fertig, nichts zurückgenommen. Das Protokoll bleibt, "
                       "der nächste Lauf macht weiter"]

    def lst(key: str):
        a = guard(name, "zeige", run, key)
        try:
            return json.loads(a)
        except ValueError:
            raise Abbruch(97, f"Protokoll nicht lesbar: {a}") from None
    services, clients, sandbox, slot = lst("dienste"), lst("zugaenge"), lst("sandbox"), lst("slot")
    devices = lst("geraete")
    a = guard(name, "stopp", run)
    if not a.startswith("OK"):
        ok = False
        msg.append(f"KONFLIKT Testprozesse nicht beendet: {a}")
    for c in clients:
        a = w1(name, "revoke", c)
        if a != "OK":
            ok = False
            msg.append(f"KONFLIKT Test-Zugang {c} nicht widerrufen: {a}")
    for c in devices:
        a = w1(name, "unpair", c)
        if a != "OK":
            ok = False
            msg.append(f"KONFLIKT Testgerät {c} nicht entkoppelt: {a}")
    # Das Protokoll der Spracherkennung wird nur getauscht, während s6-log steht
    halt = [s for s in services if s == "nuorb-stt-log"]
    if all([service(name, s, False) for s in halt]):
        a = guard(name, "zurueck", run, how)
        lines = a.splitlines()
        msg += [z for z in lines if z.startswith(("HINWEIS ", "KONFLIKT "))]
        if lines[-1] != "OK":
            ok = False
            if not any(z.startswith("KONFLIKT ") for z in lines):
                msg.append(f"KONFLIKT Rücknahme: {a[:400]}")
    else:
        ok = False
        msg.append("KONFLIKT nuorb-stt-log lässt sich nicht anhalten, keine Dateien zurückgenommen")
    for s in services:
        if not service(name, s, True):
            ok = False
            msg.append(f"KONFLIKT Dienst {s} startet nicht")
    if slot and docker("exec", "-u", "root", name, "cat", SLOT).stdout == SLOT_TEXT:
        r = docker("exec", "-u", "root", name, PY, "-I", "/opt/nuorb/app/nuorb_fsops.py", "pin-gateway-slots")
        docker("exec", "-u", "hermes", name, "/command/s6-svc", "-r", os.path.dirname(SLOT))
        if r.returncode != 0 or docker("exec", "-u", "root", name, "cat", SLOT).stdout == SLOT_TEXT:
            ok = False
            msg.append("KONFLIKT Gateway-Slot nicht zurückgesetzt (docker restart setzt ihn neu)")
    for c in lst("container"):
        if not other_back(c):
            ok = False
            msg.append(f"KONFLIKT Wegwerf-Container {c} nicht entfernt oder nicht von diesem Test")
    if sandbox and not sandbox_back(sandbox):
        ok = False
        msg.append(f"KONFLIKT Sandbox {sandbox.get('container')}: Probe oder Modus von /workspace nicht zurückgesetzt")
    return ok, msg


def sandbox_back(s: dict) -> bool:
    """Probedatei und Modus von /workspace zurück, siehe e2e_sandbox.py. Zurückgesetzt wird nur genau der Modus, der vor
    dem Öffnen als „offen“ im Protokoll stand. Fehlt er (Protokoll einer älteren Version), wird nicht geraten."""
    try:
        box = target(str(s["container"]), main=False)
        args = [str(s[k]) for k in ("datei", "text", "offen", "modus")]
    except (Abbruch, KeyError):
        return False
    r = docker("exec", "-i", "-u", "10100:10100", box, "python3", "-I", "-", "zurueck", *args, stdin=SANDBOX.read_bytes())
    return r.stdout.strip() == b"OK"


# Läuft im Wegwerf-Container und nennt immer die eigenen Kennungen mit, sonst sagt die Antwort nichts aus
OTHER_CODE = """import errno, json, os, sys
art, p = sys.argv[1], sys.argv[2]
try:
    if art == "list": os.listdir(p)
    elif art == "read": os.close(os.open(p, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW))
    else: raise SystemExit("unbekannte Probe")
    a = "OPEN"
except OSError as e:
    a = "DENIED" if e.errno in (errno.EACCES, errno.EPERM) else "ERR:" + errno.errorcode.get(e.errno, str(e.errno))
print(json.dumps({"uid": os.getresuid(), "gid": os.getresgid(), "gruppen": os.getgroups(), "antwort": a}))"""
OTHER = 65534
RUN_LABEL = "io.nuorb.e2e.lauf"


def other_name(box: str, run: str) -> str:
    return f"{box}-g5-{run}"


def other_probe(ref: str, run: str, art: str, path: str) -> str:
    """Zugriff auf /workspace als wirklich unbeteiligter Benutzer: DENIED, OPEN, ERR:… oder "FEHLER …" (nie DENIED, wenn
    die Probe nicht sicher als Unbeteiligter lief). docker exec taugt dafür nicht: Docker gibt die Gruppen aus group_add
    (10010) auch an exec weiter (Overlay-Lauf ov6). Darum ein Wegwerf-Container aus demselben Image ohne group_add, nur
    mit dem Workspace-Volume und nur lesend. --workdir, weil das Image in /workspace startet: Das scheiterte sonst schon
    am Wechsel in den Ordner."""
    if not re.fullmatch(r"[0-9a-f]{12}", run) or not re.fullmatch(r"/workspace(/\.e2e-g5-[0-9a-f]{12})?", path):
        return "FEHLER Laufkennung oder Pfad ungültig"
    box = target(ref, main=False)
    info = json.loads(docker("inspect", "--type", "container", box).stdout)[0]
    image = str(info.get("Image"))
    vols = [m for m in info["Mounts"] if m.get("Destination") == "/workspace"]
    if len(vols) != 1 or vols[0].get("Type") != "volume" or not VOLUME_RE.fullmatch(str(vols[0].get("Name"))):
        return "FEHLER /workspace der Sandbox ist kein Test-Volume"
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        return "FEHLER Image der Sandbox nicht lesbar"
    r = docker("run", "--rm", "--name", other_name(box, run), "--label", f"{RUN_LABEL}={run}", "--pull", "never",
               "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
               "--pids-limit", "32", "--memory", "128m", "--no-healthcheck", "--workdir", "/",
               "--user", f"{OTHER}:{OTHER}",
               "--mount", f"type=volume,src={vols[0]['Name']},dst=/workspace,readonly,volume-nocopy",
               "--entrypoint", "python3", image, "-I", "-c", OTHER_CODE, art, path)
    try:
        d = json.loads(r.stdout)
        ids, groups, answer = [*d["uid"], *d["gid"]], d["gruppen"], d["antwort"]
    except (ValueError, KeyError, TypeError):
        return f"FEHLER Probe lief nicht (Exit {r.returncode}): {r.stderr.decode('utf-8', 'replace').strip()[-200:]}"
    if r.returncode != 0 or ids != [OTHER] * 6 or not isinstance(groups, list) or set(groups) - {OTHER}:
        return f"FEHLER Probe nicht unbeteiligt: uid/gid {ids}, Gruppen {groups}, Exit {r.returncode}"
    return str(answer)


def other_back(name: str) -> bool:
    """Wegwerf-Container einer abgebrochenen Probe entfernen, nur mit unserem Namen und Label. Gibt es keinen: gut."""
    m = re.fullmatch(r"(.+)-g5-([0-9a-f]{12})", name)
    if not m or not NAME_RE.fullmatch(name):
        return False
    r = docker("ps", "-a", "--no-trunc", "--format", '{{.ID}} {{.Names}} {{.Label "' + RUN_LABEL + '"}}')
    if r.returncode != 0:
        return False
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        cid, _, rest = line.partition(" ")
        cname, _, label = rest.partition(" ")
        if cname == name:
            # --rm kann ihn inzwischen selbst entfernt haben, darum zählt, ob er danach weg ist
            return label == m[2] and (docker("rm", "-f", cid).returncode == 0
                                      or docker("inspect", "--type", "container", cid).returncode != 0)
    return True


def begin(ref: str, script: str, pid: int) -> tuple[str, str, list[str]]:
    """Ziel prüfen, Protokoll anlegen. Reste eines sicher beendeten Laufs vorher zurücknehmen. (lauf, name, Meldungen)"""
    name = target(ref)
    msg: list[str] = []
    for _ in range(2):
        run = secrets.token_hex(6)
        a = guard(name, "start", run, owner(pid), script)
        if a == "OK":
            stale = w1(name, "zugaenge")
            if stale != "KEINE":
                guard(name, "ende", run)
                raise Abbruch(97, f"aktive Test-Zugänge unbekannter Herkunft oder nicht prüfbar ({stale}), nichts geändert. "
                                  "Bitte im Panel widerrufen")
            return run, name, msg
        part = a.split()
        if part[:1] != ["BELEGT"] or len(part) < 4:
            raise Abbruch(97, f"Protokoll im Container: {a}")
        _b, old, enc, other = part[:4]
        state = alive(enc)
        if state is not False:
            how = "läuft gerade" if state else "gehört zu einem anderen Rechner oder ist nicht prüfbar"
            raise Abbruch(97, f"anderer Testlauf {old} ({other}) gegen {name} {how}, nichts geändert")
        a = guard(name, "uebernehmen", run, owner(pid), old)
        if a != "OK":
            raise Abbruch(97, f"anderer Testlauf war schneller: {a}")
        msg.append(f"INFO Reste des abgebrochenen Laufs {old} ({other}) werden geprüft und zurückgenommen")
        ok, more = rollback(name, run, "tot")
        msg += more
        if not ok:
            raise Abbruch(97, "\n".join([*msg, "FAIL Reste eines abgebrochenen Laufs nicht vollständig zurücknehmbar. Nichts "
                                               "Fremdes überschrieben, die Sicherungen liegen noch. Bitte von Hand klären"]))
        a = guard(name, "ende", run)
        if a != "OK":
            raise Abbruch(97, f"Protokoll nicht geschlossen: {a}")
    raise Abbruch(97, "Protokoll nicht zu bekommen (anderer Lauf?)")


def end(name: str, run: str) -> tuple[bool, list[str]]:
    ok, msg = rollback(name, run, "live")
    if ok:
        a = guard(name, "ende", run)
        if a == "OK":
            return True, msg
        msg.append(f"KONFLIKT Protokoll nicht geschlossen: {a}")
    return False, msg


class Lauf:
    """Rahmen für Python-Testskripte:  with Lauf(container, "name") as l: l.g("sichern", "id", "/pfad", "vergleich"); …
    INT, TERM und HUP lösen wie ein Fehler die Rücknahme aus. Nach dem Block: l.ok sagt, ob alles zurück ist.
    Mit l.gateway = True startet danach das Gateway neu und lädt die zurückgesetzte Konfiguration."""

    def __init__(self, ref: str, script: str):
        self.ref, self.script, self.ok, self.gateway = ref, script, False, False
        self.run = self.name = ""
        self.offen: list[str] = []

    def __enter__(self) -> "Lauf":
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, self._signal)
        self.run, self.name, msg = begin(self.ref, self.script, os.getpid())
        for m in msg:
            print(m, flush=True)
        return self

    @staticmethod
    def _signal(num, _frame):
        raise SystemExit(128 + num)

    def g(self, cmd: str, *args: str) -> None:
        a = guard(self.name, cmd, self.run, *args)
        if a != "OK":
            raise Abbruch(97, f"{cmd} {' '.join(args)[:120]}: {a}")

    def oeffnen(self, files: dict[str, tuple[str, str]]) -> None:
        """{id: (pfad, vergleich)} sichern, dann öffnen (Test und Produkt dürfen sie ändern)."""
        for iid, (path, neutral) in files.items():
            self.g("sichern", iid, path, neutral)
        self.g("oeffnen", *files)
        self.offen = list(files)

    def merken(self) -> None:
        """Stand nach einem Schritt vermerken. Fremde Änderung: Abbruch (sie wird nie überschrieben)."""
        self.g("merken", "offen", *self.offen)

    def _restart_gateway(self) -> bool:
        slot = os.path.dirname(SLOT)
        if docker("exec", "-u", "hermes", self.name, "/command/s6-svc", "-r", slot).returncode != 0:
            return False
        for _ in range(40):
            time.sleep(2)
            if docker("exec", "-u", "root", self.name, "/command/s6-svstat", "-o", "up", slot).stdout.strip() == b"true":
                return True
        return False

    def __exit__(self, *exc) -> None:
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)              # die Rücknahme selbst wird nicht unterbrochen
        self.ok, msg = end(self.name, self.run)
        if self.gateway and not self._restart_gateway():
            self.ok = False
            msg.append("KONFLIKT Gateway nach der Rücknahme nicht neu gestartet")
        for m in msg:
            print(m, flush=True)
        print("OK   Ausgangszustand wiederhergestellt" if self.ok else
              "FAIL Rücknahme unvollständig, die Sicherungen liegen noch", flush=True)


def main(argv: list[str]) -> int:
    cmd, args = (argv[1:2] or [""])[0], argv[2:]
    if cmd in ("start", "ende", "zurueck"):                         # auch bei Strg+C in der Konsole zu Ende bringen
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
    try:
        if cmd == "name":
            print(target(args[0], "--neben" not in args))
        elif cmd == "start":
            run, name, msg = begin(args[0], args[1], int(args[2]))
            for m in msg:
                print(m, file=sys.stderr)
            print(run, name)
        elif cmd == "guard":
            a = guard(target(args[0]), *args[1:])
            print(a)
            return 1 if a.startswith("FEHLER") else 0
        elif cmd == "fremd":
            print(other_probe(*args))
        elif cmd in ("ende", "zurueck"):                  # zurueck: Protokoll und Sperre bleiben
            ok, msg = end(args[0], args[1]) if cmd == "ende" else rollback(args[0], args[1], "live")
            print("\n".join(msg))
            return 0 if ok else 1
        else:
            print(__doc__, file=sys.stderr)
            return 2
        return 0
    except Abbruch as exc:
        print(exc, file=sys.stderr)
        return exc.code
    except (OSError, subprocess.SubprocessError, IndexError, ValueError) as exc:
        print(f"{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 97


if __name__ == "__main__":
    sys.exit(main(sys.argv))
