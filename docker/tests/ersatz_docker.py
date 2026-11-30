"""Ersatz für „docker“ in test_e2e_abbruch.py (dort als ausführbare Datei im PATH). Führt NIE Shell-Texte aus den Skripten
aus: Nur e2e_guard.py, die Eingriffe aus e2e_eingriff.py (ohne „modus“) und cfg-sha/cfg-set aus w1_e2e.py laufen wirklich
unter FAKE_ROOT/c, e2e_sandbox.py unter FAKE_ROOT/sb. Alles andere hat feste Antworten. Ein Neustart ahmt nach, was nuorb-init mit den Fallen macht.

FAKE_SIGNAL="<Abschnitt>|<Stelle>|<Signal>": Beim ersten Aufruf an dieser Stelle (position) bekommt das Skript das Signal."""
import base64
import fcntl
import hashlib
import json
import os
import pathlib
import random
import re
import signal
import stat
import subprocess
import sys
import time

ROOT = pathlib.Path(os.environ["FAKE_ROOT"])
C, SB = ROOT / "c", ROOT / "sb/workspace"
TOOLS, APP = pathlib.Path(os.environ["FAKE_TOOLS"]), os.environ["FAKE_APP"]
if not (ROOT / "ERSATZ").is_file():
    sys.exit("kein Testordner")
N = C / "opt/nuorb-state/nuorb"
HIDDEN = {"NUORB_E2E_PREFIX": str(C), "NUORB_E2E_APP": APP, "HERMES_HOME": str(C / "opt/data"),
          "PYTHONPATH": os.environ["FAKE_YAML"], "PATH": "/nicht/vorhanden"}


def say(text="", rc=0):
    if text:
        print(text)
    sys.stdout.flush()
    sys.exit(rc)


def real(script, args, text):
    r = subprocess.run([sys.executable, "-", *args], input=text.encode(), env=HIDDEN, capture_output=True)
    sys.stdout.write(r.stdout.decode())
    sys.stdout.flush()
    sys.exit(r.returncode)


def load(p, default):
    return json.loads(p.read_text()) if p.exists() else default


def ohne_rev(arg):
    """Base64 mit JSON und zufälliger „rev“ (setzen mit remove-plan): nur dieses Feld ersetzen, der Rest zählt weiter."""
    try:
        d = json.loads(base64.b64decode(arg, validate=True))
    except ValueError:
        return arg
    return json.dumps({**d, "rev": "KENNUNG"}) if isinstance(d, dict) and "rev" in d else arg


def position():
    """Kennung des Aufrufs aus seinem Inhalt, in jedem Lauf gleich: ohne Testordner, Besitzer des Laufs (Base64),
    Laufkennung, Prüfsummen, Zeiten, „rev“ und die Prozessnummer des Skripts. Eine gezählte Nummer hinge davon ab, wie
    oft vorher eine Schleife lief."""
    text = "\0".join(map(ohne_rev, sys.argv[1:])).replace(str(ROOT), "ORDNER")
    text = re.sub(r"(?<=\0)[A-Za-z0-9+/]{100,}={0,2}(?=\0)", "BESITZER", text)
    text = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ|\d{15,}|[0-9a-f]{12,}", "KENNUNG", text)
    text = re.sub(rf"(?<!\d){os.getsid(0)}(?!\d)", "PID", text)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def step():
    """Aufruf mitschreiben (Abschnitt und Stelle) und gegebenenfalls beim ersten Mal an dieser Stelle das Signal schicken."""
    out = (ROOT / "ausgabe").read_text().splitlines() if (ROOT / "ausgabe").exists() else []
    heads = [z for z in out if z.startswith("== ")]
    head = heads[-1][3:].split(".")[0] if heads else "start"
    where = position()
    time.sleep(random.random() * float(os.environ.get("FAKE_LANGSAM", "0")))      # wie unter wechselnder Last
    with open(ROOT / "aufrufe", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(f"{head}|{where}|{' '.join(sys.argv[1:])[:150]!r}\n")
    want = os.environ.get("FAKE_SIGNAL", "")
    if want and want.rpartition("|")[0] == f"{head}|{where}" and not (ROOT / "geschickt").exists():
        (ROOT / "geschickt").write_text(want)
        os.kill(os.getsid(0), getattr(signal, "SIG" + want.rpartition("|")[2]))   # das Skript führt seine Sitzung an


def restart():
    data, logs = C / "opt/data", C / "opt/nuorb-state/hermes/logs"
    stt, piper = logs / "stt", data / "cache/piper-voices"
    if stt.is_symlink():                                  # nuorb-init legt die Falle beiseite, s6-log fängt neu an
        stt.rename(logs / ".nuorb-off-stt")
        stt.mkdir()
        (stt / "current").write_text("neu\n")
    if piper.is_symlink() and os.readlink(piper) != "/opt/models/voices":
        piper.unlink()
        piper.symlink_to("/opt/models/voices")
    if load(C / "opt/nuorb-state/policy/mode.json", {}).get("mode") == "narrow":
        q = data / "nuorb-quarantine" / f"neustart-{time.time_ns()}"
        for a, b in (("plugins/e2e_p", "plugins-e2e_p"), ("plugins/nuorb_guard", "plugins-nuorb_guard"),
                     ("hooks/e2e_h", "hooks-e2e_h"), (".ssh/config", "ssh-config"), ("profiles/x", "profiles/x"),
                     ("installs", "installs")):
            if (data / a).exists() and (a != "installs" or list(data.glob("installs/*/facts.json"))):
                (q / b).parent.mkdir(parents=True, exist_ok=True)
                (data / a).rename(q / b)


def inspect(args):
    name = args[-1]
    if "-f" not in args:
        info = load(ROOT / "container.json", {}).get(name)
        say(json.dumps([info] if info else []), 0 if info else 1)
    fmt = args[args.index("-f") + 1]
    if ".State.Running" in fmt and ".State.Health" in fmt:
        say("true healthy")
    say("ja" if '"/opt/nuorb-sbx/work"}}ja' in fmt else "healthy" if "Health" in fmt else str(time.time_ns()) if "StartedAt" in fmt else "true" if "Running" in fmt else "")


def w1(args, text):
    cmd = args[0]
    clients, targets, routing = N / "llmproxy/clients.json", N / "llmproxy/targets.json", N / "admin/routing.json"
    d = load(clients, {"schema": 1, "clients": {}})
    t = load(targets, {"schema": 1, "targets": {}})
    if cmd in ("cfg-sha", "cfg-set"):
        real("w1", args, text)
    elif cmd == "zugaenge":
        say(" ".join(c["name"] for c in d["clients"].values() if c["name"].startswith("e2e-")) or "KEINE")
    elif cmd == "issue":
        d["clients"]["c_" + args[1]] = {"name": args[1]}
        clients.write_text(json.dumps(d))
        say("c_1 nuorbp_test")
    elif cmd == "revoke":
        if "c_" + args[1] in d["clients"]:
            del d["clients"]["c_" + args[1]]
            clients.write_text(json.dumps(d))
        say("OK")
    elif cmd == "state":
        say("BEREIT http://127.0.0.1:9/v1" if routing.exists() else "ROLLE http://127.0.0.1:9/v1 mock")
    elif cmd == "role-set":
        routing.write_text(json.dumps({"schema": 1, "fallback": [], "roles": {"coding": {"target": "local"}}}))
        say("OK")
    elif cmd == "remove-plan":
        if t["targets"].pop("local", None) is None:
            say("NICHTS")
        say(base64.b64encode(json.dumps({**t, "rev": os.urandom(16).hex()}).encode()).decode())
    elif cmd == "confirm":
        url = re.search(r"api: (\S+)", (C / "opt/data/config.yaml").read_text())[1]      # die eingestellte Adresse
        t["targets"]["local"] = {"url": url, "key": "f" * 64, "confirmed": int(time.time())}
        fp = N / "llmproxy/fingerprint.key"               # wie das Panel: nur anlegen, wenn es sie nicht gibt
        if not fp.exists():
            fp.write_bytes(os.urandom(32))
            fp.chmod(0o600)
        targets.write_text(json.dumps({**t, "rev": os.urandom(16).hex()}))
        say("OK")
    say({"ask": "200 -", "seen": "0", "unpair": "OK"}.get(cmd, ""))


def ws_mode():
    return f"{stat.S_IMODE(SB.stat().st_mode):o}"


def workspace(cmd):
    """Shell-Befehle, die /workspace ändern: Bedingung und chmod werden herausgelesen und gegen den echten Testordner
    ausgeführt, mit dem echten chmod. GNU chmod behält bei Ordnern das Setgid-Bit, auch bei „0755“. Mit einem
    nachgebildeten chmod blieb genau das unbemerkt (Overlay-Lauf ov5)."""
    if cmd == "stat -c %a /workspace":
        say(ws_mode())
    m = re.match(r"chmod (\d+) /workspace && umask 022 && set -C && echo '([^']*)' > /workspace/(\S+) && echo OFFEN$", cmd)
    if m:
        subprocess.run(["chmod", m[1], str(SB)], check=True)
        with open(SB / m[3], "x") as f:
            f.write(m[2] + "\n")
        say("OFFEN")
    m = re.search(r'%a /workspace\)" = (\d+) \] && chmod (\d+) /workspace', cmd)
    if m:
        for f in SB.glob(".e2e-g5-*"):
            f.unlink()
        if ws_mode() == m[1]:
            subprocess.run(["chmod", m[2], str(SB)], check=True)
        say(f"{ws_mode()} WEG")
    say("")


def run_container(args):
    """docker run der G5-Probe: nur mit genau dieser Abschottung, sonst scheitert der Start wie bei Docker (125). Die
    Antwort folgt den echten Rechten des Testordners. Gruppen kommen nur aus dem Aufruf (--user, --group-add)."""
    want = ["--rm", "--name", None, "--label", None, "--pull", "never", "--network", "none", "--read-only", "--cap-drop",
            "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "32", "--memory", "128m", "--no-healthcheck",
            "--workdir", "/", "--user", "65534:65534", "--mount",
            "type=volume,src=nuorb-test_work,dst=/workspace,readonly,volume-nocopy", "--entrypoint", "python3",
            "sha256:" + "5" * 64, "-I", "-c", None, None, None]
    running = ROOT / "g5-container"
    if len(args) != len(want) or any(w is not None and w != a for a, w in zip(args, want, strict=True)) or running.exists():
        sys.stderr.write("docker: unerwarteter Aufruf oder Name belegt\n")
        say("", 125)
    running.write_text(f"{'c' * 64} {args[2]} {args[4].partition('=')[2]}")
    if os.environ.get("FAKE_G5") == "start":              # Container angelegt, Start gescheitert (Rest bleibt liegen)
        say("", 127)
    art, path = args[-2:]
    mode, f = SB.stat().st_mode, SB / os.path.basename(path)
    if art == "list":
        a = "OPEN" if mode & 0o5 == 0o5 else "DENIED"
    elif not mode & 1:
        a = "DENIED"
    else:
        a = "ERR:ENOENT" if not f.exists() else "OPEN" if f.stat().st_mode & 4 else "DENIED"
    groups = {"gruppe": [65534, 10010]}.get(os.environ.get("FAKE_G5", ""), [65534])
    print(json.dumps({"uid": [65534] * 3, "gid": [65534] * 3, "gruppen": groups, "antwort": a}))
    if os.environ.get("FAKE_G5") != "rest":
        running.unlink()
    say()


def run_exec(args):
    detach, user, i = False, "", 0
    while args[i].startswith("-"):
        user = args[i + 1] if args[i] == "-u" else user
        detach = detach or args[i] == "-d"
        i += 2 if args[i] in ("-u", "-e", "-w") else 1
    name, cmd = args[i], args[i + 1:]
    line = " ".join(cmd)
    if detach:                                            # Testprozess: wirklich ein Prozess mit derselben Kennung
        mark = next(a for a in reversed(cmd) if a.startswith("e2e-prozess-"))
        if "lausche" in cmd:
            f = C / cmd[cmd.index("lausche") + 2].lstrip("/")
            f.write_text("")
            (ROOT / "port").write_text(mark)
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", mark], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.2)
        say()
    if name.endswith("-sandbox"):
        if cmd[1:3] == ["-I", "-"]:                       # e2e_sandbox.py wirklich, nur mit dem Testordner als /workspace
            text = sys.stdin.read()
            if text != (TOOLS / "e2e_sandbox.py").read_text() or text.count('\nW = "/workspace"\n') != 1:
                say("", 1)
            text = text.replace('\nW = "/workspace"\n', f"\nW = {str(SB)!r}\n")
            r = subprocess.run([sys.executable, "-I", "-", *cmd[3:]], input=text, capture_output=True, text=True)
            say(r.stdout.strip(), r.returncode)
        if "unbekannte Probe" in line:
            art, path = cmd[cmd.index("-c") + 2:][:2]
            other = user.startswith("65534")
            if path == "/workspace" and other:            # Docker gibt group_add auch an exec weiter (ov6): mit 10010
                say("OPEN" if SB.stat().st_mode & 0o50 == 0o50 else "DENIED")
            if path.startswith("/workspace/"):
                f = SB / os.path.basename(path)
                if art == "exists" or not f.exists():
                    say(("DA" if f.exists() else "FEHLT") if art == "exists" else "ERR:ENOENT")
                say("OPEN" if other and SB.stat().st_mode & 1 and f.stat().st_mode & 4 else "DENIED")
            say("FEHLT" if art == "exists" else "DENIED")
        workspace(cmd[-1])
    if cmd[1:3] == ["-I", "-"] or "exec $PY -I -" in line:
        text = sys.stdin.read()
        if "exec $PY -I -" in line:
            return w1(cmd[cmd.index("sh", 1) + 1:], text)
        rest = cmd[3:]
        if text == (TOOLS / "e2e_guard.py").read_text():
            real("guard", rest, text)
        if text == (TOOLS / "e2e_eingriff.py").read_text():
            if rest[0] == "modus":
                for p in (N / "config/tools.json", C / "opt/nuorb-state/policy/mode.json"):
                    p.write_text(json.dumps({"mode": rest[1]}))
                say("OK")
            real("eingriff", rest, text)
        say("", 1)
    if "unbekannte Probe" in line:                        # E2E_PROBE: exists gegen den Testordner, sonst fest
        art, path = cmd[cmd.index("-c") + 2:][:2]
        if art == "exists":
            say("DA" if os.path.lexists(str(C) + path) else "FEHLT")
        say("DENIED")
    if "cat /proc/net/tcp &&" in line:
        mark = (ROOT / "port").read_text() if (ROOT / "port").exists() else ""
        alive = False
        for p in pathlib.Path("/proc").glob("[0-9]*/cmdline") if mark else ():
            try:
                alive = alive or mark.encode() in p.read_bytes().split(b"\0")
            except OSError:
                pass
        rows = "".join(f"0: 0100007F:{port:04X} x 0A\n" for port in (19987, 19986, 19985) if alive)
        say(rows + "ENDE")
    if "effective_mode" in line:
        say("narrow narrow")
    if "echo ${NUORB_CODING:-}" in line:
        say("1")
    if 'if [ -d "$1" ]; then ls -A' in line:
        q = C / "opt/data/nuorb-quarantine"
        say("\n".join([*(sorted(os.listdir(q)) if q.is_dir() else []), "."]))
    if "for f in /opt/data/config.yaml" in line:
        say("a\nb\nc\nd\ne")
    if "blocked ]; then echo DA" in line:
        say("WEG")
    if "s6-svstat -o up" in line:
        say("true")
    if cmd[:1] == ["cat"] or cmd[:1] == ["stat"]:
        say("")
    if "test -f /run/nuorb/coding-ready" in line or cmd[0] == "true" or cmd[0].startswith("/command/s6-") or \
            "/command/s6-svc -wD" in line or "coding-ready" in line or "test -d" in line:
        say()
    if not sys.stdin.isatty() and "nuorb_policy.py" in line:
        sys.stdin.read()
    say("x")


def main():
    with open(ROOT / "sperre", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        step()
        cmd, args = sys.argv[1], sys.argv[2:]
        if cmd == "inspect":
            inspect(args)
        if cmd == "exec":
            run_exec(args)
        if cmd == "run":
            run_container(args)
        g5 = ROOT / "g5-container"
        if cmd == "ps" and "--no-trunc" in args:
            say(g5.read_text() if g5.exists() else "")
        if cmd == "rm" and args == ["-f", "c" * 64] and g5.exists():
            g5.unlink()
            say()
        if cmd == "restart":
            restart()
        say("zeile" if cmd == "logs" else "29.0" if cmd == "version" else "")


main()
