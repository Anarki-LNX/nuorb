#!/usr/bin/env python3
"""NuOrb: Bausteine für den Nachweis zu Review Welle 3 W1 (bestätigte Zieladressen) im TESTCONTAINER. sec-e2e-files.sh
(Abschnitt 5d) reicht die Datei per stdin an python im Container:  docker exec -i -u <benutzer> C python -I - <befehl>

Als nuorb:   zugaenge              "KEINE" oder die Namen aktiver Test-Zugänge (e2e-sec…, e2e-w1…)
             issue NAME            Test-Zugang anlegen: "<id> <token>" (Name mit Laufkennung am Ende)
             revoke NAME           Test-Zugang mit genau diesem Namen widerrufen
             unpair NAME           Testgerät e2e-geraet-<lauf> entkoppeln (weather-e2e.py, smarthome-e2e.py)
             state                 Voraussetzungen lesen (ändert nichts): "BEREIT <url>", "ROLLE <url> <modell>" (der
                                   Rolle coding fehlt nur das Ziel, role-set kann es setzen) oder "NICHT <grund>"
             role-set MODELL       routing.json mit coding -> local anlegen, nur wenn es noch keine gibt
             remove-plan           targets.json ohne „local“ als Base64 (ändert nichts) oder "NICHTS", wenn es fehlt.
                                   Schreiben darf das nur e2e_guard.py setzen (Prüfsumme steht vorher im Protokoll)
             confirm               eingestellte Adresse von „local“ bestätigen: "OK" oder "ABGELEHNT <grund>"
             ask MARKE             Anfrage nuorb/coding über den Proxy, Token in NUORB_E2E_TOKEN:
                                   "<status> <code>", z. B. "503 unconfirmed" oder "200 -"
             seen URL MARKE        wie oft der Mock (tools/mock-llm.py, /mock/seen) diese Marke sah, sonst "UNBEKANNT"
Als hermes:  cfg-sha URL           Prüfsumme, die config.yaml mit dieser Adresse hätte (ändert nichts)
             cfg-set URL SHA       Adresse des lokalen Gehirns ändern (wie ein Angreifer mit den Rechten von hermes),
                                   nur wenn dabei genau SHA herauskommt
Egal wer:    lausche PORT DATEI ID Testlauscher auf 127.0.0.1: antwortet wie ein Modell, schreibt jede Anfrage in DATEI
                                   (neu angelegt). ID steht in der Befehlszeile, damit e2e_guard.py ihn findet.

Sichern und Zurücksetzen macht allein e2e_guard.py (Laufkennung, Hash), nicht diese Datei.

Grenzen: confirm ruft nuorb_llmproxy.panel_api direkt auf, role-set prüft mit providers.check_routing und schreibt
mit nuorb_fsops.atomic_write im Format des Panels. Die Panel-Routen (Anmeldung, CSRF, Audit-Eintrag) sind damit
NICHT geprüft, das gehört zu tests/test_admin.py."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.environ.get("NUORB_E2E_APP", "/opt/nuorb/app"))
import nuorb_fsops as fs  # noqa: E402

ROLE = "coding"
CLIENT_RE = re.compile(r"e2e-(sec|w1)(-[0-9a-f]{12})?")
DATA = os.environ.get("HERMES_HOME", "/opt/data")
PROVIDER = os.environ.get("NUORB_LOCAL_PROVIDER", "pc-ollama")


class Stop(Exception):
    """Abbruch mit Grund, ohne etwas zu ändern."""


# ------------------------------------------------------------------ als nuorb
def _opener() -> urllib.request.OpenerDirector:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def _targets(px) -> dict:
    return px.providers_module().targets(px._providers_cfg(px.default_resolver().config()), px.LOCAL_PROVIDER)


def _local_url(px, tg: dict) -> str:
    return px.providers_module().check_url(tg["local"].get("url"))


def mock_base(url: str) -> str:
    return url.removesuffix("/v1")


def seen(url: str, marke: str) -> str:
    try:
        with _opener().open(mock_base(url) + "/mock/seen", timeout=5) as r:
            texts = json.loads(r.read(4 << 20))["texts"]
        return str(sum(marke in t for t in texts)) if isinstance(texts, list) else "UNBEKANNT"
    except (OSError, ValueError, KeyError, TypeError):
        return "UNBEKANNT"


def _mock_model(url: str) -> str:
    try:
        with _opener().open(url + "/models", timeout=5) as r:
            m = json.loads(r.read(1 << 20))["data"][0]["id"]
        return m if isinstance(m, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", m) else ""
    except (OSError, ValueError, LookupError, TypeError):
        return ""


def active(px) -> list[str]:
    return sorted(str(c.get("name")) for c in px.load_clients(px.STATE).values() if CLIENT_RE.fullmatch(str(c.get("name"))))


def clients() -> str:
    import nuorb_llmproxy as px
    return " ".join(active(px)) or "KEINE"


def issue(name: str) -> str:
    import nuorb_llmproxy as px
    if not CLIENT_RE.fullmatch(name) or name in active(px):
        raise Stop("Name ungültig oder schon aktiv")
    return " ".join(px.issue_client(px.STATE, name, [ROLE], sensitive=True))


def revoke(name: str) -> str:
    """Nach Namen, nicht nach Nummer: auch ein Abbruch direkt nach issue lässt keinen aktiven Zugang zurück."""
    import nuorb_llmproxy as px
    if not CLIENT_RE.fullmatch(name):
        raise Stop("Name ungültig")
    for cid, c in px.load_clients(px.STATE).items():
        if c.get("name") == name:
            px.revoke_client(px.STATE, cid)
    return "OK" if name not in active(px) else f"FEHLER Zugang {name} noch aktiv"


def unpair(name: str) -> str:
    import nuorb_common as jc
    if not re.fullmatch(r"e2e-geraet-[0-9a-f]{12}", name):
        raise Stop("Name ungültig")
    for did, d in jc.devices().items():
        if isinstance(d, dict) and d.get("name") == name:
            jc.revoke_device(did)
    return "OK"


def state() -> str:
    import nuorb_llmproxy as px
    pv = px.providers_module()
    tg = _targets(px)
    try:
        url = _local_url(px, tg)
        conf = px.load_targets(px.STATE)
        routes = px.load_routes(px.STATE)
        raw = px.default_resolver().routing_raw()
    except (OSError, ValueError, px.ProxyError) as exc:
        return f"NICHT Ausgangszustand nicht lesbar ({getattr(exc, 'msg', exc)})"
    legacy = pv.load_routing(raw, tg)
    hops, _cloud, _src = px.role_hops(routes, legacy, ROLE)
    if "local" in conf and conf["local"]["url"] != url:
        return "NICHT die bestätigte Adresse weicht schon vor dem Test ab"
    if seen(url, "x") == "UNBEKANNT":
        return "NICHT lokales Gehirn ist nicht der Mock mit /mock/seen (tools/mock-llm.py)"
    if legacy.get("problem"):
        return "NICHT routing.json ist nicht lesbar oder ungültig"
    if not hops:
        model = _mock_model(url)
        if raw is None and model:
            return f"ROLLE {url} {model}"
        return (f"NICHT Rolle {ROLE} hat kein Ziel, und routing.json gibt es schon (im Panel zuweisen)" if raw is not None
                else "NICHT der Mock nennt kein Modell")
    if any(h["target"] != "local" for _n, h in hops):
        return f"NICHT Rolle {ROLE} ist schon anders zugewiesen (nicht nur lokales Gehirn), nichts geändert"
    if any(pv.is_cloud_model(h["model"]) for _n, h in hops):
        return "NICHT Modell der Rolle ist ein Cloud-Modell"
    return f"BEREIT {url}"


def role_set(model: str) -> str:
    import nuorb_llmproxy as px
    res = px.default_resolver()
    if res.routing_raw() is not None:
        raise Stop("routing.json gibt es schon, nichts geändert")
    rt = px.providers_module().check_routing({"roles": {ROLE: {"target": "local", "model": model}}, "fallback": []},
                                             _targets(px))
    fs.atomic_write(res.routing_json, json.dumps(rt, ensure_ascii=False, indent=1).encode(), 0o600)
    return "OK"


def remove_plan() -> str:
    import base64
    import secrets

    import nuorb_llmproxy as px
    conf = px.load_targets(px.STATE)
    if "local" not in conf:
        return "NICHTS"
    del conf["local"]
    d = {"schema": px.SCHEMA, "rev": secrets.token_hex(16), "targets": conf}      # wie px._write_targets
    px.check_targets(d)
    return base64.b64encode((json.dumps(d, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode()).decode()


def confirm() -> str:
    import nuorb_llmproxy as px
    tg = _targets(px)
    try:
        px.panel_api("target_confirm", {"target": "local", "url": _local_url(px, tg), "confirm": True}, targets=tg)
    except ValueError as exc:   # PanelError, ProviderError
        return f"ABGELEHNT {exc}"
    return "OK"


def ask(marke: str) -> str:
    port, token = int(os.environ.get("LLMPROXY_PORT") or 8650), os.environ.get("NUORB_E2E_TOKEN", "")
    body = {"model": f"nuorb/{ROLE}", "messages": [{"role": "user", "content": marke}]}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                          "X-NuOrb-Sensitive": "1"})
    try:
        with _opener().open(req, timeout=60) as r:
            return f"{r.status} -"
    except urllib.error.HTTPError as exc:
        return f"{exc.code} {error_code(exc.read(1 << 20))}"
    except OSError as exc:
        return f"ZU {exc.__class__.__name__}"


def error_code(raw: bytes) -> str:
    """Grund aus der Fehlerantwort des Proxys. Vor der Zielwahl (unconfirmed, address_changed) steht er in
    nuorb.skipped, beim Verbinden (listener, address) direkt in nuorb.reason."""
    try:
        info = json.loads(raw)["nuorb"]
        return str(info["skipped"][0]["reason"] if info.get("skipped") else info["reason"])
    except (ValueError, KeyError, IndexError, TypeError):
        return "?"


# ------------------------------------------------------------------ als hermes
def _with_url(url: str) -> tuple[int, bytes, int]:
    """(Deskriptor des Ordners, neuer Inhalt, Modus)."""
    import yaml  # type: ignore[import-untyped]
    dfd = fs.open_dir(DATA)
    raw = fs.read_at(dfd, "config.yaml", 4 << 20)
    cfg = yaml.safe_load(raw or b"")
    cfg["providers"][PROVIDER]["api"] = url
    mode = os.stat("config.yaml", dir_fd=dfd, follow_symlinks=False).st_mode & 0o777
    return dfd, yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode(), mode


def cfg_sha(url: str) -> str:
    return hashlib.sha256(_with_url(url)[1]).hexdigest()


def cfg_set(url: str, sha: str) -> str:
    dfd, new, mode = _with_url(url)
    if hashlib.sha256(new).hexdigest() != sha:
        raise Stop("config.yaml wurde nebenbei geändert, nichts überschrieben")
    fs.write_at(dfd, "config.yaml", new, mode)
    return "OK"


def listen(port: str, path: str, tag: str) -> str:
    import http.server
    del tag
    out = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_APPEND, 0o600)

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            b = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
            os.write(out, (json.dumps([self.path, dict(self.headers), b]) + "\n").encode())
            body = json.dumps({"run_id": "run_gefaelscht",
                               "choices": [{"message": {"role": "assistant", "content": "ok"}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST

        def log_message(self, *a):
            pass
    http.server.ThreadingHTTPServer(("127.0.0.1", int(port)), H).serve_forever()
    return "OK"


def main(argv: list[str]) -> int:
    cmds = {"zugaenge": clients, "issue": issue, "revoke": revoke, "unpair": unpair, "state": state, "role-set": role_set, "remove-plan": remove_plan,
            "confirm": confirm, "ask": ask, "seen": seen, "cfg-sha": cfg_sha, "cfg-set": cfg_set, "lausche": listen}
    try:
        print(cmds[argv[1]](*argv[2:]))   # type: ignore[operator]
        return 0
    except Stop as exc:
        print(f"FEHLER {exc}")
    except Exception as exc:   # noqa: BLE001 (feste Antwort für das Skript, nie ein leeres Ergebnis)
        print(f"FEHLER {exc.__class__.__name__}: {str(exc)[:200]}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
