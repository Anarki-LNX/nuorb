#!/usr/bin/env python3
"""Laufzeitprüfung zum Abbruch von Aufgaben (Befund B2): echtes NuOrb, echtes Hermes, echte Prozesse.
    python3 docker/tools/cancel-e2e.py --image <fertiges Image> [--only C1,C2] [--out <Ordner>]
    python3 docker/tools/cancel-e2e.py --attach <Container> --port <Panel> --sandbox <Container> --log <Ordner des Mock>
Die zweite Form prüft Coding-Aufgaben (S1 …) an einem eigenen, frischen Aufbau mit Sandbox-Overlay und diesem Mock. Der
Containername muss mit nuorb-sbx beginnen. Sie startet und stoppt nichts.
Nur das Sprachmodell ist ein Mock (diese Datei, im selben Image gestartet). Er verlangt die Werkzeuge terminal und
delegate_task. Geprüft wird an /proc im Container, an Dateien, die nur laufende Werkzeuge schreiben, und an den
Modellanfragen. Alles heißt nuorb-cancel-<zufall>: Container, Netz, anonyme Volumes (docker run --rm). Ports nur auf
127.0.0.1. Andere Container, Volumes, Netze und Images werden nie angefasst.
Zeilen OK/FAIL/INFO, Exit 0 nur ohne FAIL und nach FERTIG. Modelle für Sprache werden nicht gebraucht."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

MODEL = "mock-nuorb"


# ------------------------------------------------------------------ Mock (läuft im eigenen Container)
def mock_main() -> None:
    """Der Auftrag steht als [[b2:{json}]] im Nutzertext: {"id", "steps": [[werkzeug, argumente], …], "loop": bool}.
    Je Antwort ein Schritt, mit loop beginnt der letzte Schritt immer wieder von vorn."""
    import uuid
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    lock = threading.Lock()

    def text_of(c) -> str:
        return " ".join(str(x.get("text", "")) for x in c if isinstance(x, dict)) if isinstance(c, list) else str(c or "")

    def plan_of(text: str):
        i = text.find("[[b2:")
        if i < 0:
            return None
        try:
            return json.JSONDecoder().raw_decode(text[i + 5:])[0]
        except ValueError:
            return None

    class H(BaseHTTPRequestHandler):
        def log_message(self, f, *a):
            pass

        def js(self, obj, code=200):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            p = self.path.split("?")[0].rstrip("/")
            if p == "/api/version":
                return self.js({"version": "0.0.0-mock"})
            if p == "/api/tags":
                return self.js({"models": [{"name": MODEL, "size": 1}]})
            if p == "/api/ps":
                return self.js({"models": []})
            if p.endswith("/models"):
                return self.js({"object": "list", "data": [{"id": MODEL, "object": "model", "owned_by": "mock"}]})
            self.js({"error": "not found"}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            p = self.path.split("?")[0].rstrip("/")
            if p == "/api/generate":
                return self.js({"done": True})
            if p == "/api/show":
                return self.js({"parameters": "num_ctx 65536", "capabilities": ["completion", "tools"],
                                "model_info": {"general.architecture": "mock", "mock.context_length": 65536}})
            if not p.endswith("/chat/completions"):
                return self.js({"error": "not found"}, 404)
            msgs, names = body.get("messages") or [], [t["function"]["name"] for t in body.get("tools") or []]
            iu = max((i for i, m in enumerate(msgs) if m.get("role") == "user" and plan_of(text_of(m.get("content")))), default=-1)
            plan = plan_of(text_of(msgs[iu].get("content"))) if iu >= 0 else None
            done = sum(1 for m in msgs[iu + 1:] if m.get("role") == "tool") if iu >= 0 else 0
            call, text = None, "Fertig."
            if plan and names:
                steps = plan["steps"]
                if plan.get("loop"):
                    done = min(done, len(steps) - 1)
                if done < len(steps):
                    tool, args = steps[done]
                    if tool in names:
                        call = {"id": "call_" + uuid.uuid4().hex, "type": "function",
                                "function": {"name": tool, "arguments": json.dumps(args)}}
                    else:
                        text = f"Werkzeug {tool} fehlt."
            last = text_of(msgs[-1].get("content"))[:400] if msgs and msgs[-1].get("role") == "tool" else ""
            with lock, open("/log/anfragen.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": time.time(), "id": (plan or {}).get("id"), "tools": len(names), "result": last,
                                    "call": call["function"]["name"] if call else None, "text": text}) + "\n")
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            base = {"id": "c" + uuid.uuid4().hex, "created": int(time.time()), "model": MODEL}
            fin = "tool_calls" if call else "stop"
            if not body.get("stream"):
                msg = {"role": "assistant", "content": None if call else text, **({"tool_calls": [call]} if call else {})}
                return self.js({**base, "object": "chat.completion", "usage": usage,
                                "choices": [{"index": 0, "message": msg, "finish_reason": fin}]})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            delta = {"role": "assistant", **({"tool_calls": [{"index": 0, **call}]} if call else {"content": text})}
            for d, f in ((delta, None), ({}, fin)):
                self.wfile.write(b"data: " + json.dumps({**base, "object": "chat.completion.chunk", "usage": usage if f else None,
                                 "choices": [{"index": 0, "delta": d, "finish_reason": f}]}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")

    ThreadingHTTPServer(("0.0.0.0", 18434), H).serve_forever()


if sys.argv[1:] == ["--mock"]:
    mock_main()
    sys.exit(0)

# ------------------------------------------------------------------ Aufbau
ap = argparse.ArgumentParser()
ap.add_argument("--image", default="")
for _o in ("attach", "sandbox", "log"):
    ap.add_argument("--" + _o, default="")
ap.add_argument("--port", type=int, default=0)
ap.add_argument("--only", default="")
ap.add_argument("--out", default="")
opt = ap.parse_args()
if opt.attach:
    if not all(re.fullmatch(r"nuorb-sbx[a-z0-9-]+", x) for x in (opt.attach, opt.sandbox)) or not opt.port or not opt.log:
        ap.error("--attach braucht --port, --sandbox und --log, erlaubt sind nur Container nuorb-sbx…")
elif not opt.image:
    ap.error("--image oder --attach")
NAME = opt.attach or "nuorb-cancel-" + secrets.token_hex(4)
WHERE = opt.sandbox or NAME          # dort laufen die Befehle der Werkzeuge
WUSER = "10100:10100" if opt.sandbox else "root"
ONLY = {x for x in opt.only.split(",") if x}
OUT = Path(opt.out or Path(__file__).resolve().parent.parent / ".work" / NAME).resolve()
OUT.mkdir(parents=True, mode=0o700, exist_ok=False)
(OUT / "log").mkdir()
LOG = Path(opt.log or OUT / "log").resolve()
STAT = {"OK": 0, "FAIL": 0, "INFO": 0}


def line(kind: str, nr: str, text: str, info: object = "") -> None:
    STAT[kind] += 1
    s = f"{kind:4} {nr} {text}" + (f" · {str(info)[:500]}" if str(info) else "")
    print(s, flush=True)
    with open(OUT / "ergebnis.log", "a", encoding="utf-8") as f:
        f.write(s + "\n")


def check(nr: str, text: str, ok: object, info: object = "") -> bool:
    line("OK" if ok else "FAIL", nr, text, info)
    return bool(ok)


def sh(*cmd: str, timeout: float = 120, stdin: str | None = None) -> tuple[int, str]:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=stdin, errors="replace")
    return r.returncode, r.stdout + r.stderr


def wait(fn, sec: float, pause: float = 0.5):
    end = time.time() + sec
    while True:
        try:
            v = fn()
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
            v = None
        if v or time.time() > end:
            return v
        time.sleep(pause)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


CTX = ssl.create_default_context()
CTX.check_hostname, CTX.verify_mode = False, ssl.CERT_NONE   # nur 127.0.0.1, eigenes Zertifikat des Testcontainers


class Client:
    def __init__(self, port: int):
        self.port, self.cookies = port, {}

    def req(self, method: str, path: str, body=None, timeout: float = 60):
        h = {"Origin": f"https://127.0.0.1:{self.port}", "X-NuOrb": "1", "Content-Type": "application/json"}
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        c = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=timeout, context=CTX)
        try:
            c.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=h)
            r = c.getresponse()
            for ck in r.headers.get_all("Set-Cookie") or []:
                k, v = ck.split(";", 1)[0].split("=", 1)
                self.cookies[k] = v
            raw = r.read()
        except (OSError, http.client.HTTPException) as exc:
            return 0, {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            c.close()
        try:
            return r.status, json.loads(raw)
        except ValueError:
            return r.status, {}


ADM = opt.port or free_port()
api = Client(ADM)


# ------------------------------------------------------------------ Belege: Prozesse, Dateien, Modellanfragen
PS = r"""
import json, os
out = []
for p in os.listdir("/proc"):
    if p.isdigit() and int(p) != os.getpid():
        try:
            a = open(f"/proc/{p}/cmdline", "rb").read().replace(b"\0", b" ").decode("utf-8", "replace")
            st = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if st != "Z":
            out.append([int(p), a])
print(json.dumps(out))
"""


def procs(*marks: str) -> list[list]:
    """Lebende Prozesse im Container, deren Befehlszeile eine Marke enthält (Zombies zählen nicht)."""
    rc, out = sh("docker", "exec", "-i", "-u", WUSER, WHERE, "python3", "-I", "-", stdin=PS)
    if rc:
        raise OSError("Prozessliste nicht lesbar")   # nie als „keine Prozesse“ werten
    return [[p, a[:160]] for p, a in json.loads(out.strip().splitlines()[-1]) if any(m in a for m in marks)]


def seen(ident: str, since: float = 0) -> list[dict]:
    f = LOG / "anfragen.jsonl"
    rows = [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
    return [r for r in rows if r["id"] == ident and r["t"] > since]


def ticks(ident: str) -> int:
    rc, out = sh("docker", "exec", "-u", WUSER, WHERE, "sh", "-c", f"cat /tmp/{ident}.tick 2>/dev/null | wc -l; true")
    if rc:
        raise OSError("Datei nicht lesbar")
    return int(out.strip() or 0)


_marks = iter(range(91000, 99000))


def ident() -> tuple[str, str, str]:
    """(Kennung, Dauer im Hintergrund, Dauer im Vordergrund). Die Dauern sind zugleich Prozessmarken."""
    return "b2" + secrets.token_hex(4), str(next(_marks)), str(next(_marks))


def prompt(ident_: str, steps: list, loop: bool = False) -> str:
    return "Bitte ausführen. [[b2:" + json.dumps({"id": ident_, "steps": steps, "loop": loop}) + "]]"


def tick_step(i: str) -> list:
    return ["terminal", {"command": f"echo x >> /tmp/{i}.tick; sleep 1"}]


def bg_step(mark: str) -> list:
    return ["terminal", {"command": f"sleep {mark}", "background": True}]


PROJECT: list[str] = []


def task(title: str, text: str) -> str:
    st, d = api.req("POST", "/api/tasks", {"title": title, "prompt": text, "idempotency_key": "ce-" + secrets.token_hex(8),
                                           **({"kind": "coding", "project": PROJECT[0]} if PROJECT else {"kind": "general"})})
    if st != 200:
        raise SystemExit(f"Aufgabe nicht angelegt: {st} {d}")
    return d["task"]["id"]


def get(tid: str) -> dict:
    st, d = api.req("GET", f"/api/tasks/{tid}?limit=500")
    return d["task"] if st == 200 else {"state": f"HTTP {st}"}


def cancel(tid: str) -> tuple[int, dict]:
    return api.req("POST", f"/api/tasks/{tid}/cancel", {"idempotency_key": "ce-" + secrets.token_hex(8)})


def chat(text: str) -> dict:
    """Frage im Panel-Chat (eigene Sitzung). Antwort mit run_id und ticket."""
    st, d = api.req("POST", "/api/orb/ask", {"text": text})
    if st != 200:
        raise OSError(f"Chat nicht angenommen: {st} {d}")
    return d


def short(t: dict) -> dict:
    return {k: t.get(k) for k in ("state", "reason", "run_active", "last_run_status", "label", "error")}


def cancelled_at(nr: str, tid: str, marks: list[str], sec: float = 90) -> float:
    """Abbrechen und auf den gemeldeten Abbruch warten. Genau dann darf kein zugehöriger Prozess mehr leben."""
    t0 = time.time()
    st, d = cancel(tid)
    first = (d.get("task") or {}) if isinstance(d, dict) else {}
    check(nr + "a", "Abbruch angenommen", st == 200, f"{st} {short(first)}")
    reported = bool(first.get("state") == "cancelled")
    if reported:
        alive = procs(*marks)
    else:
        reported = bool(wait(lambda: get(tid).get("state") == "cancelled", sec, 0.3))
        alive = procs(*marks)
    now = time.time()
    check(nr + "b", "Beim gemeldeten Abbruch lebt kein zugehöriger Prozess mehr", reported and not alive,
          f"gemeldet={reported} nach {now - t0:.1f} s, Prozesse={alive}, {short(get(tid))}")
    return now


def quiet(nr: str, tid: str, i: str, marks: list[str], since: float, sec: float = 25) -> None:
    """Danach bleibt es still: keine Modellanfrage, kein Werkzeug (Datei wächst nicht), kein Prozess."""
    n0 = ticks(i)
    time.sleep(sec)
    # Ohne Werkzeuge fragt nur Hermes' Titelvergabe für die Sitzung. Die kann nichts ausführen und zählt nicht.
    req, n1, alive = [r for r in seen(i, since) if r["tools"]], ticks(i), procs(*marks)
    check(nr + "c", f"{sec:.0f} s danach: keine Modellanfrage, kein Werkzeug, kein Prozess",
          not req and n1 == n0 and not alive, f"Anfragen={len(req)} Dateizeilen={n0}->{n1} Prozesse={alive}")
    t = get(tid)
    check(nr + "d", "Endstand ehrlich: abgebrochen, kein aktiver Lauf",
          t.get("state") == "cancelled" and not t.get("run_active"), short(t))


# ------------------------------------------------------------------ Fälle
def c1() -> None:
    """Befund B2: Abbruch, während ein Unteragent arbeitet (mit Hintergrund- und Vordergrundprozess)."""
    i, bg, fg = ident()
    child = prompt(i, [bg_step(bg), tick_step(i), ["terminal", {"command": f"sleep {fg}", "timeout": 600}]])
    tid = task("C1", prompt("p" + i, [["delegate_task", {"goal": child}]]))
    ok = wait(lambda: ticks(i) and procs(f"sleep {bg}") and procs(f"sleep {fg}"), 90)
    check("C1-0", "Unteragent arbeitet (Hintergrund- und Vordergrundprozess leben)", ok, f"{short(get(tid))} {seen('p' + i)[-1:]}")
    marks = [f"sleep {bg}", f"sleep {fg}"]
    quiet("C1", tid, i, marks, cancelled_at("C1", tid, marks))


def c2() -> None:
    """Befund B2: zwei Unteragenten in einer Schleife aus Modellanfrage und Werkzeug."""
    i, _, own = ident()
    goals = [{"goal": prompt(i, [tick_step(i)], loop=True) + f" Teil {n}"} for n in (1, 2)]
    # Danach hätte der Elternagent noch selbst zu tun: Ohne Korrektur läuft er dann noch, und der Abbruch erreicht nur ihn
    tid = task("C2", prompt("p" + i, [["delegate_task", {"tasks": goals}], ["terminal", {"command": f"sleep {own}", "timeout": 600}]]))
    check("C2-0", "Beide Unteragenten arbeiten in einer Schleife", wait(lambda: ticks(i) >= 6, 90), ticks(i))
    marks = [f"/tmp/{i}.tick"]
    quiet("C2", tid, i, marks, cancelled_at("C2", tid, marks))


def c3() -> None:
    """Ein Agent allein: Hintergrundprozess aus diesem Lauf und laufendes Werkzeug."""
    i, bg, fg = ident()
    tid = task("C3", prompt(i, [bg_step(bg), ["terminal", {"command": f"sleep {fg}", "timeout": 600}], tick_step(i)]))
    marks = [f"sleep {bg}", f"sleep {fg}"]
    check("C3-0", "Hintergrund- und Vordergrundprozess leben", wait(lambda: len({a for _, a in procs(*marks) if a.startswith("sleep ")}) == 2, 90),
          procs(*marks))
    quiet("C3", tid, i, marks, cancelled_at("C3", tid, marks))
    check("C3-e", "Das nächste Werkzeug lief nie", ticks(i) == 0, ticks(i))


def c4() -> None:
    """Werkzeug mit Kindprozess, der SIGTERM ignoriert."""
    i, _, fg = ident()
    tid = task("C4", prompt(i, [["terminal", {"command": f"env --ignore-signal=TERM sleep {fg}", "timeout": 600}], tick_step(i)]))
    marks = [f"sleep {fg}"]
    check("C4-0", "Prozess mit ignoriertem SIGTERM lebt", wait(lambda: procs(*marks), 90), procs(*marks))
    quiet("C4", tid, i, marks, cancelled_at("C4", tid, marks))


def rules(*r: tuple) -> bool:
    st, d = api.req("POST", "/api/tools/rules", {"text": json.dumps({"rules": [{"match": m, "level": lv} for m, lv in r]})})
    return st == 200 and bool(d.get("preview")) and \
        api.req("POST", f"/api/change/{d['preview']}/apply", {}, timeout=130)[0] == 200


def c5() -> None:
    """Abbruch, während eine Freigabe offen ist. Danach gilt die Freigabe nicht mehr."""
    i, _, _ = ident()
    if not check("C5-0", "Regel: terminal nur mit Freigabe", rules(("terminal", "confirm"))):
        return
    try:
        ready()
        tid = task("C5", prompt(i, [tick_step(i)]))
        t = wait(lambda: (x := get(tid)).get("state") == "waiting_for_approval" and x, 90)
        if not check("C5-1", "Aufgabe wartet auf Freigabe", t, short(get(tid))):
            return
        pa = t.get("pending_approval") or {}
        since = cancelled_at("C5", tid, [f"/tmp/{i}.tick"])
        st, d = api.req("POST", f"/api/tasks/{tid}/approval", {
            "decision": "once", "request_id": pa.get("request_id"), "execution_generation": pa.get("execution_generation"),
            "idempotency_key": "ce-" + secrets.token_hex(8)})
        check("C5-2", "Alte Freigabe wird abgelehnt", st in (400, 404, 409), f"{st} {d}")
        quiet("C5", tid, i, [f"/tmp/{i}.tick"], since, 10)
        check("C5-3", "Das Werkzeug lief nie", ticks(i) == 0 and not get(tid).get("pending_approval"), ticks(i))
    finally:
        check("C5-9", "Regel zurück: terminal erlaubt", rules(("terminal", "allow"), ("delegate_task", "allow")))
        ready()


def c6() -> None:
    """Andere Aufgaben bleiben unberührt. Mehrfacher Abbruch und Fortsetzen."""
    a, abg, afg = ident()
    b, bbg, bfg = ident()
    ta = task("C6 A", prompt(a, [bg_step(abg), ["terminal", {"command": f"sleep {afg}", "timeout": 600}]]))
    # NuOrb führt nur eine Aufgabe zugleich aus. B ist deshalb ein Gespräch im Panel-Chat (eigene Sitzung, eigener Lauf)
    cb = chat(prompt(b, [bg_step(bbg), tick_step(b), ["terminal", {"command": "sleep 40", "timeout": 600}], tick_step(b)]))
    if not check("C6-0", "Beide Aufgaben laufen", wait(lambda: procs(f"sleep {abg}") and procs(f"sleep {afg}") and procs(f"sleep {bbg}")
                                                       and ticks(b), 90), f"{short(get(ta))} {cb.get('run_id')}"):
        return
    res: list[tuple] = []
    th = [threading.Thread(target=lambda: res.append(cancel(ta))) for _ in range(4)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    done = wait(lambda: get(ta).get("state") == "cancelled", 90)
    check("C6-1", "Vier gleichzeitige Abbrüche: kein Serverfehler, mindestens einer angenommen",
          all(200 <= s < 500 for s, _ in res) and any(s == 200 for s, _ in res), [s for s, _ in res])
    check("C6-2", "A ist abgebrochen, ihre Prozesse sind weg", done and not procs(f"sleep {abg}", f"sleep {afg}"), short(get(ta)))
    check("C6-3", "Beide Prozesse des parallelen Gesprächs B leben weiter", procs(f"sleep {bbg}") and procs("sleep 40")
          and ticks(b) == 1, f"{procs(f'sleep {bbg}', 'sleep 40')} Dateizeilen={ticks(b)}")
    st = cancel(ta)[0]
    check("C6-4", "Später erneut abbrechen ist unschädlich", 200 <= st < 500 and get(ta).get("state") == "cancelled", st)
    st, d = api.req("POST", f"/api/tasks/{ta}/resume", {"acknowledge_unknown": True, "idempotency_key": "ce-" + secrets.token_hex(8)})
    check("C6-5", "Abgebrochene Aufgabe lässt sich nicht fortsetzen", st in (400, 409), f"{st} {d}")
    check("C6-6", "B läuft normal zu Ende (letztes Werkzeug ausgeführt)", wait(lambda: ticks(b) == 2 and seen(b)[-1]["text"] == "Fertig."
                                                                              and not seen(b)[-1]["call"], 120), ticks(b))
    check("C6-7", "Normal beendet: Hintergrundprozess von B bleibt wie bisher", procs(f"sleep {bbg}"), procs(f"sleep {bbg}"))
    sh("docker", "exec", "-u", "root", NAME, "pkill", "-f", f"^sleep {bbg}$")


def c7() -> None:
    """Ohne Abbruch: Unteragenten funktionieren weiter, und die Aufgabe endet erst nach ihnen."""
    i, _, _ = ident()
    child = prompt(i, [tick_step(i), ["terminal", {"command": "sleep 8"}], tick_step(i)])
    tid = task("C7", prompt("p" + i, [["delegate_task", {"goal": child}]]))
    end = wait(lambda: get(tid).get("state") in ("completed", "failed", "cancelled") and get(tid), 120, 0.3)
    n = ticks(i)
    check("C7-1", "Aufgabe ist erst fertig, wenn der Unteragent fertig ist", end and end["state"] == "completed" and n == 2,
          f"{short(get(tid))} Dateizeilen={n}")
    res = [r["result"] for r in seen("p" + i) if r["result"]]
    check("C7-2", "Der Elternagent bekommt das Ergebnis im selben Lauf", any('"results"' in r for r in res), res[-1:])


def c8() -> None:
    """Mit setsid abgekoppelter Prozess im NuOrb-Container, den Hermes' Prozessverwaltung nicht kennt."""
    i, bg, fg = ident()
    tid = task("C8", prompt(i, [["terminal", {"command": f"setsid -f sleep {bg}", "background": True}],
                                ["terminal", {"command": f"sleep {fg}", "timeout": 600}]]))
    if not check("C8-0", "Der abgekoppelte Prozess läuft", wait(lambda: procs(f"sleep {fg}") and procs(f"sleep {bg}"), 90),
                 f"{procs(f'sleep {bg}')} {seen(i)[-1:]}"):
        return
    marks = [f"sleep {bg}", f"sleep {fg}"]
    quiet("C8", tid, i, marks, cancelled_at("C8", tid, marks), 10)


def c9() -> None:
    """Stopp und Neustart des Containers mitten im Abbruch: nichts läuft danach weiter."""
    i, bg, _ = ident()
    child = prompt(i, [bg_step(bg), tick_step(i)], loop=True)
    tid = task("C9", prompt("p" + i, [["delegate_task", {"goal": child}]]))
    check("C9-0", "Unteragent arbeitet", wait(lambda: ticks(i) >= 2, 90), ticks(i))
    st = cancel(tid)[0]
    rc, _ = sh("docker", "restart", "-t", "30", NAME, timeout=150)
    since = time.time()
    check("C9-1", "Abbruch angenommen, Container kontrolliert neu gestartet", st == 200 and rc == 0, f"{st} rc={rc}")
    if not check("C9-2", "NuOrb ist danach wieder bereit", ready(240)):
        return
    check("C9-3", "Aufgabe wird als abgebrochen gemeldet, ohne aktiven Lauf",
          wait(lambda: (t := get(tid)).get("state") == "cancelled" and not t.get("run_active"), 60), short(get(tid)))
    time.sleep(15)
    check("C9-4", "Nach dem Neustart: keine Modellanfrage, kein Prozess", not seen(i, since) and not seen("p" + i, since)
          and not procs(f"sleep {bg}"), f"{len(seen(i, since))}/{len(seen('p' + i, since))} {procs(f'sleep {bg}')}")


def after_restart(nr: str, tid: str, i: str, marks: list[str], since: float) -> None:
    """Nach einem Neustart ohne Abbruch: nichts läuft weiter, der Stand ist ehrlich, Abbrechen geht noch."""
    time.sleep(15)
    req = [r for r in seen(i, since) + seen("p" + i, since) if r["tools"]]
    check(nr + "-3", "Danach: keine Modellanfrage, kein Prozess", not req and not procs(*marks), f"{len(req)} {procs(*marks)}")
    t = get(tid)
    check(nr + "-4", "Aufgabe gilt weder als laufend noch als fertig", t.get("state") not in
          ("running", "completed", "planning", "queued") and not t.get("pending_approval"), short(t))
    if t.get("state") not in ("cancelled", "failed"):
        cancel(tid)
    end = wait(lambda: (x := get(tid)).get("state") in ("cancelled", "failed") and not x.get("run_active") and x, 60)
    check(nr + "-5", "Am Ende abgebrochen oder fehlgeschlagen, ohne aktiven Lauf", end, short(get(tid)))
    st = api.req("POST", f"/api/tasks/{tid}/resume", {"acknowledge_unknown": True})[0]
    check(nr + "-6", "Lässt sich nicht fortsetzen", st == 409, st)


def gateway_pids() -> set[int]:
    return {p for p, a in procs("gateway run") if "python" in a}


def new_gateway() -> bool:
    """Hermes lässt Läufe beim Neustart erst ausklingen: warten, bis wirklich ein anderer Prozess läuft."""
    old = gateway_pids()
    st, d = api.req("POST", "/api/services/hermes/restart", {}, timeout=120)
    t0 = time.time()
    ok = wait(lambda: gateway_pids() and not gateway_pids() & old, 420, 2)
    line("INFO", "C11", "Neuer Gateway-Prozess", f"nach {time.time() - t0:.0f} s, HTTP {st} {d.get('ok')}")
    return bool(old and ok)


def restart_case(nr: str, how) -> None:
    ready()
    i, bg, _ = ident()
    tid = task(nr, prompt("p" + i, [["delegate_task", {"goal": prompt(i, [bg_step(bg), tick_step(i)], loop=True)}]]))
    marks = [f"sleep {bg}", f"/tmp/{i}.tick"]
    check(nr + "-0", "Unteragent und sein Hintergrundprozess laufen", wait(lambda: ticks(i) >= 2 and procs(f"sleep {bg}"), 90), ticks(i))
    check(nr + "-1", "Neustart ausgeführt", how())
    check(nr + "-2", "NuOrb ist danach wieder bereit", ready(240))
    after_restart(nr, tid, i, marks, time.time())


def c11() -> None:
    """Nur das Hermes-Gateway startet mitten im Lauf neu (Knopf im Panel)."""
    restart_case("C11", new_gateway)


def c12() -> None:
    """Der ganze Container startet mitten im Lauf kontrolliert neu, ohne Abbruch davor."""
    restart_case("C12", lambda: sh("docker", "restart", "-t", "30", NAME, timeout=150)[0] == 0)


def c10() -> None:
    """Stopp im Panel-Chat, während ein Unteragent arbeitet. Danach geht eine neue Frage."""
    i, bg, _ = ident()
    d = chat(prompt("p" + i, [["delegate_task", {"goal": prompt(i, [bg_step(bg), tick_step(i)], loop=True)}]]))
    marks = [f"sleep {bg}", f"/tmp/{i}.tick"]
    check("C10-0", "Unteragent im Chat arbeitet", wait(lambda: ticks(i) >= 2 and procs(f"sleep {bg}"), 90), ticks(i))
    st, r = api.req("POST", f"/api/orb/runs/{d['run_id']}/stop", {"ticket": d.get("ticket")})
    check("C10-1", "Stopp angenommen", st == 200, f"{st} {r}")
    gone = wait(lambda: not procs(*marks), 30)
    since, n0 = time.time(), ticks(i)
    time.sleep(20)
    req = [x for x in seen(i, since) if x["tools"]]
    check("C10-2", "Nach dem Stopp: kein Prozess, kein Werkzeug, keine Modellanfrage", gone and not procs(*marks)
          and ticks(i) == n0 and not req, f"{procs(*marks)} {n0}->{ticks(i)} Anfragen={len(req)}")
    j = ident()[0]
    chat(prompt(j, [tick_step(j)]))
    check("C10-3", "Neues Gespräch antwortet", wait(lambda: ticks(j) == 1, 60), ticks(j))


def s1() -> None:
    """Coding in der Sandbox: Hintergrundprozess, laufender Befehl und ein per setsid abgekoppelter Prozess."""
    i, bg, fg = ident()
    tid = task("S1", prompt(i, [["terminal", {"command": f"setsid -f sleep 9{bg}; sleep {bg}; true", "background": True}],
                                ["terminal", {"command": f"sleep {fg}; true", "timeout": 170}], tick_step(i)]))
    marks = [f"sleep {bg}", f"sleep {fg}", f"sleep 9{bg}"]
    check("S1-0", "Alle drei Prozesse laufen in der Sandbox", wait(lambda: {a.strip() for _, a in procs(*marks)} >= set(marks), 90),
          f"{[a for _, a in procs(*marks)]} {short(get(tid))} {seen(i)[-1:]}")
    check("S1-1", "Es ist eine Coding-Aufgabe", get(tid).get("run_route") == "coding", get(tid).get("run_route"))
    quiet("S1", tid, i, marks, cancelled_at("S1", tid, marks))
    check("S1-e", "Das nächste Werkzeug lief nie", ticks(i) == 0, ticks(i))


def s2() -> None:
    """Sandbox: Prozess einer früheren, normal beendeten Aufgabe bleibt. Einer mit ignoriertem SIGTERM endet."""
    a, abg, _ = ident()
    ta = task("S2 A", prompt(a, [bg_step(abg), tick_step(a)]))
    wait(lambda: get(ta).get("state") in ("completed", "failed"), 90)
    check("S2-0", "Aufgabe A ist fertig, ihr Hintergrundprozess läuft weiter", get(ta).get("state") == "completed"
          and procs(f"sleep {abg}"), f"{short(get(ta))} {procs(f'sleep {abg}')}")
    i, bg, fg = ident()
    tid = task("S2 B", prompt(i, [["terminal", {"command": f"env --ignore-signal=TERM --ignore-signal=HUP sleep {bg}", "background": True}],
                                  ["terminal", {"command": f"env --ignore-signal=TERM --ignore-signal=HUP sleep {fg}", "timeout": 170}]]))
    marks = [f"sleep {bg}", f"sleep {fg}"]
    check("S2-1", "Aufgabe B läuft mit zwei sturen Prozessen", wait(lambda: {x.strip() for _, x in procs(*marks)} >= set(marks), 90),
          f"{[x for _, x in procs(*marks)]} {short(get(tid))}")
    quiet("S2", tid, i, marks, cancelled_at("S2", tid, marks), 10)
    check("S2-2", "Der Prozess von A lebt noch", procs(f"sleep {abg}"), procs(f"sleep {abg}"))
    sh("docker", "exec", "-u", WUSER, WHERE, "pkill", "-f", f"sleep {abg}")


# ------------------------------------------------------------------ Ablauf
def healthy() -> bool:
    return sh("docker", "inspect", "-f", "{{.State.Running}}", NAME)[1].strip() == "true" \
        and api.req("GET", "/api/auth/state")[0] == 200


def ready(sec: float = 180) -> bool:
    """Panel und Hermes antworten (Hermes über seinen eigenen Port im Container)."""
    def ok():
        return healthy() and sh("docker", "exec", NAME, "curl", "-fsS", "-m", "3", "-o", "/dev/null",
                                "http://127.0.0.1:8642/health")[0] == 0
    r = bool(wait(ok, sec, 2))
    time.sleep(3)
    return r and bool(wait(ok, 60, 1))


def start() -> None:
    me = str(Path(__file__).resolve())
    if sh("docker", "network", "create", NAME)[0]:
        raise SystemExit("Netz nicht angelegt")
    rc, out = sh("docker", "run", "-d", "--rm", "--name", NAME + "-mock", "--network", NAME, "--pull", "never", "--read-only",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
                 "--tmpfs", "/opt/data", "--no-healthcheck", "-v", f"{me}:/mock.py:ro", "-v", f"{OUT / 'log'}:/log",
                 "--entrypoint", "python3", opt.image, "-I", "/mock.py", "--mock")
    if rc:
        raise SystemExit("Mock startet nicht: " + out[-300:])
    caps = [x for c in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETUID", "SETGID", "KILL") for x in ("--cap-add", c)]
    rc, out = sh("docker", "run", "-d", "--name", NAME, "--network", NAME, "--pull", "never", "--read-only", "--cap-drop", "ALL", *caps,
                 "--security-opt", "no-new-privileges", "--pids-limit", "2048", "--memory", "4g", "--cpus", "4",
                 "--tmpfs", "/run:exec,mode=0755,size=64m", "--tmpfs", "/tmp:mode=1777,size=512m",
                 "--tmpfs", "/var/tmp:mode=1777,size=64m", "-v", "/opt/data", "-v", "/opt/models", "-v", "/opt/nuorb-state",
                 "-p", f"127.0.0.1:{ADM}:8444", "-e", f"NUORB_INIT_OLLAMA_URL=http://{NAME}-mock:18434",
                 "-e", f"NUORB_INIT_OLLAMA_MODEL={MODEL}", "-e", "NUORB_INIT_BRAIN=local", "-e", "NUORB_LANG=de", opt.image)
    if rc:
        raise SystemExit("NuOrb startet nicht: " + out[-300:])


def prepare_coding() -> None:
    """Passwort, bestätigtes Modellziel (der Mock) und ein Sandbox-Projekt."""
    if not wait(healthy, 240, 2):
        raise SystemExit("Panel antwortet nicht")
    code = sh("docker", "exec", "-u", "root", NAME, "cat", "/opt/nuorb-state/nuorb/admin/setup-code.txt")[1].strip()
    if api.req("POST", "/api/auth/setup", {"code": code, "password": "Ce-" + secrets.token_urlsafe(20)})[0] != 200:
        raise SystemExit("Einrichtung gescheitert (Aufbau nicht frisch?)")
    st, d = api.req("POST", "/api/projects/create", {"name": "Abbruchtest", "kind": "sandbox", "path": "abbruchtest"})
    if not check("A1", "Sandbox-Projekt angelegt", st == 200, f"{st} {d}"):
        raise SystemExit("kein Projekt")
    PROJECT.append(d["project"]["id"])
    st, d = api.req("GET", "/api/llm-clients/targets")
    t = next((x for x in d.get("targets") or [] if x["id"] == "local"), {})
    if not t or t.get("cloud"):
        raise SystemExit(f"Der Mock gilt nicht als lokales Ziel: {t}")
    st, d = api.req("POST", "/api/llm-clients/targets", {"target": "local", "url": t["url"], "check": t["check"], "confirm": True})
    check("A2", "Lokales Modellziel (der Mock) bestätigt, ohne Cloud-Erlaubnis", st == 200, f"{st} {d}")
    body = {"routes": {"roles": {"coding": {"primary": {"target": "local", "model": MODEL}}}},
            "rev": api.req("GET", "/api/llm-clients/routing")[1].get("rev")}
    st, d = api.req("POST", "/api/llm-clients/routing", body)
    if st == 409 and d.get("loosens") == ["coding:primary"]:       # erste Zuweisung, nur lokal
        st, d = api.req("POST", "/api/llm-clients/routing", {**body, "confirm_loosen": d["loosens"]})
    check("A4", "Rolle coding nutzt den Mock, ohne Cloud", st == 200 and not d.get("cloud_roles"), f"{st} {d}")
    i = ident()[0]
    tid = task("Probe", prompt(i, [tick_step(i)]))
    end = wait(lambda: get(tid).get("state") in ("completed", "failed", "interrupted") and get(tid), 120)
    if not check("A3", "Eine Coding-Aufgabe läuft bis zum Ende", end and end["state"] == "completed" and ticks(i) == 1,
                 f"{short(get(tid))} blocked={get(tid).get('blocked')}"):
        raise SystemExit("Coding läuft nicht")


def prepare() -> None:
    if not wait(healthy, 240, 2):
        raise SystemExit("Panel antwortet nicht")
    code = sh("docker", "exec", "-u", "root", NAME, "cat", "/opt/nuorb-state/nuorb/admin/setup-code.txt")[1].strip()
    st, _ = api.req("POST", "/api/auth/setup", {"code": code, "password": "Ce-" + secrets.token_urlsafe(20)})
    if st != 200:
        raise SystemExit(f"Einrichtung gescheitert: {st}")
    if not ready():
        raise SystemExit("Hermes antwortet nicht")
    st, d = api.req("POST", "/api/tools", {"mode": "extended"}, timeout=150)
    check("A1", "Erweiterter Modus an (nur im Testcontainer)", st == 200 and d.get("mode") == "extended", st)
    check("A2", "Regeln: terminal und delegate_task erlaubt", rules(("terminal", "allow"), ("delegate_task", "allow")))
    check("A3", "Hermes ist bereit", ready())


def stop() -> None:
    log = sh("docker", "logs", "-t", NAME)[1]
    log = re.sub(r"[A-Z0-9]{4}(-[A-Z0-9]{4}){1,2}\b", "<code>", log)   # nie den Einrichtungscode sichern
    (OUT / "container.log").write_text(log, encoding="utf-8")
    sh("docker", "stop", "-t", "30", NAME, timeout=90)
    sh("docker", "stop", "-t", "2", NAME + "-mock", timeout=60)
    sh("docker", "rm", "-v", NAME)               # -v: nur die anonymen Volumes dieses Containers
    sh("docker", "network", "rm", NAME)
    def left() -> list[str]:
        return [x for c in (("ps", "-a", "--format", "{{.Names}}"), ("network", "ls", "--format", "{{.Name}}"))
                for x in sh("docker", *c)[1].split() if x.startswith(NAME)]
    wait(lambda: not left(), 20)                 # --rm räumt den Mock etwas später weg
    sh("docker", "network", "rm", NAME)
    check("Z1", "Eigene Testcontainer und eigenes Netz sind weg", not left(), left())


def main() -> int:
    os.umask(0o077)
    os.chmod(OUT / "log", 0o700)
    finished = False
    print(f"Image {opt.image or '(läuft schon)'}, Name {NAME}, Belege {OUT}", flush=True)
    try:
        if opt.attach:
            prepare_coding()
        else:
            start()
            prepare()
        for fn in ((s1, s2) if opt.attach else (c1, c2, c3, c4, c5, c6, c7, c8, c10, c9, c11, c12)):
            nr = fn.__name__.upper()
            if ONLY and nr not in ONLY:
                continue
            try:
                fn()
            except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
                check(nr, "Fall abgebrochen", False, f"{type(exc).__name__}: {exc}")
        finished = True
    finally:
        if not opt.attach:
            stop()
    print(("FERTIG" if finished else "ABGEBROCHEN") + f" {STAT['OK']} ok / {STAT['FAIL']} fail / {STAT['INFO']} info", flush=True)
    return 0 if finished and not STAT["FAIL"] else 1


if __name__ == "__main__":
    sys.exit(main())
