#!/usr/bin/env python3
"""NuOrb: Bausteine für den Nachweis zu Review Welle 3 W1 (bestätigte Zieladressen) im TESTCONTAINER. sec-e2e-files.sh
(Abschnitt 5d) reicht die Datei per stdin an python im Container:  docker exec -i -u <benutzer> C python -I - <befehl>

Als nuorb:   state                 Voraussetzungen lesen (ändert nichts): "BEREIT <url>" oder "NICHT <grund>"
             begin | end           targets.json sichern und die Bestätigung von „local“ entfernen | zurücksetzen
             confirm               eingestellte Adresse von „local“ bestätigen: "OK" oder "ABGELEHNT <grund>"
             ask MARKE             Anfrage nuorb/coding über den Proxy, Token in NUORB_E2E_TOKEN:
                                   "<status> <code>", z. B. "503 unconfirmed" oder "200 -"
             issue | revoke        Test-Zugang e2e-w1 anlegen ("<id> <token>") | alle aktiven Zugänge e2e-w1 widerrufen
             seen URL MARKE        wie oft der Mock (tools/mock-llm.py, /mock/seen) diese Marke sah, sonst "UNBEKANNT"
Als hermes:  cfg-begin | cfg-end   config.yaml sichern | zurücksetzen
             cfg-set URL           Adresse des lokalen Gehirns ändern (wie ein Angreifer mit den Rechten von hermes)

Sicherungen sind Dateien 0600 neben dem Original (TARGETS_BAK, CONFIG_BAK). Gibt es schon eine, ist der Ausgangszustand
unbekannt: begin bricht ab und ändert nichts. end überschreibt nur, was der Test selbst geschrieben hat; hat sonst
jemand die Datei geändert, bleibt sie und die Sicherung liegen (Ausgabe "FEHLER …", Exit 1).

Grenze: confirm ruft nuorb_llmproxy.panel_api direkt auf. Die Panel-Route (Anmeldung, CSRF, Audit-Eintrag) ist damit
NICHT geprüft, das gehört zu tests/test_admin.py."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.environ.get("NUORB_E2E_APP", "/opt/nuorb/app"))
import nuorb_fsops as fs  # noqa: E402

ROLE, CLIENT = "coding", "e2e-w1"
DATA = os.environ.get("HERMES_HOME", "/opt/data")
TARGETS_BAK = ".targets.e2e-original"
CONFIG_BAK = ".config.yaml.e2e-w1"


class Stop(Exception):
    """Abbruch mit Grund, ohne etwas zu ändern."""


def _sha(data: bytes | None) -> str:
    return hashlib.sha256(data).hexdigest() if data is not None else "fehlt"


def _backup(dfd: int, bak: str, name: str, extra: dict | None = None) -> bytes | None:
    """Original von name in bak sichern. Stop, wenn es bak schon gibt."""
    if fs.read_at(dfd, bak, 8 << 20) is not None:
        raise Stop(f"{bak} gibt es schon (abgebrochener Lauf?): Ausgangszustand unbekannt, nichts geändert")
    raw = fs.read_at(dfd, name, 4 << 20)
    rec = {"original": None if raw is None else base64.b64encode(raw).decode(), **(extra or {})}
    fs.write_at(dfd, bak, json.dumps(rec).encode(), 0o600)
    return raw


def _record(dfd: int, bak: str) -> tuple[dict | None, bytes | None]:
    raw = fs.read_at(dfd, bak, 8 << 20)
    if raw is None:
        return None, None
    rec = json.loads(raw)
    return rec, None if rec["original"] is None else base64.b64decode(rec["original"])


# ------------------------------------------------------------------ als nuorb
def _opener() -> urllib.request.OpenerDirector:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)


def _targets(px) -> tuple[dict, dict]:
    cfg = px.default_resolver().config()
    return cfg, px.providers_module().targets(px._providers_cfg(cfg), px.LOCAL_PROVIDER)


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


def state() -> str:
    import nuorb_llmproxy as px
    cfg, tg = _targets(px)
    try:
        url = _local_url(px, tg)
        conf = px.load_targets(px.STATE)
        routes = px.load_routes(px.STATE)
    except (ValueError, px.ProxyError) as exc:
        return f"NICHT Ausgangszustand nicht lesbar ({getattr(exc, 'msg', exc)})"
    del cfg
    legacy = px.providers_module().load_routing(px.default_resolver().routing_raw(), tg)
    hops, _cloud, _src = px.role_hops(routes, legacy, ROLE)
    if legacy.get("problem") or not hops or any(h["target"] != "local" for _n, h in hops):
        return f"NICHT Rolle {ROLE} zeigt nicht nur auf das lokale Gehirn (im Panel zuweisen)"
    if any(px.providers_module().is_cloud_model(h["model"]) for _n, h in hops):
        return "NICHT Modell der Rolle ist ein Cloud-Modell"
    if seen(url, "x") == "UNBEKANNT":
        return "NICHT lokales Gehirn ist nicht der Mock mit /mock/seen (tools/mock-llm.py)"
    dfd = fs.open_dir(px.STATE)
    try:
        if fs.read_at(dfd, TARGETS_BAK, 8 << 20) is not None:
            return f"NICHT {TARGETS_BAK} gibt es schon (abgebrochener Lauf?), bitte erst klären"
    finally:
        os.close(dfd)
    if active_clients(px):
        return f"NICHT aktiver Zugang {CLIENT} von einem früheren Lauf (im Panel widerrufen)"
    if "local" in conf and conf["local"]["url"] != url:
        return "NICHT die bestätigte Adresse weicht schon vor dem Test ab"
    return f"BEREIT {url}"


def active_clients(px) -> list[str]:
    return [cid for cid, c in px.load_clients(px.STATE).items() if c.get("name") == CLIENT]


def issue() -> str:
    import nuorb_llmproxy as px
    return " ".join(px.issue_client(px.STATE, CLIENT, [ROLE], sensitive=True))


def revoke() -> str:
    """Nach Namen, nicht nach Nummer: auch ein Abbruch direkt nach issue lässt keinen aktiven Zugang zurück."""
    import nuorb_llmproxy as px
    for cid in active_clients(px):
        px.revoke_client(px.STATE, cid)
    return "OK" if not active_clients(px) else f"FEHLER Zugang {CLIENT} noch aktiv"


def begin() -> str:
    import nuorb_llmproxy as px
    dfd = fs.open_dir(px.STATE)
    try:
        _backup(dfd, TARGETS_BAK, px.TARGETS_FILE)
    finally:
        os.close(dfd)
    if "local" in px.load_targets(px.STATE):
        px.panel_api("target_remove", {"confirm": True}, "local")
    return "OK"


def end() -> str:
    """targets.json Byte für Byte zurück, wenn sich außer „local“ nichts geändert hat."""
    import nuorb_llmproxy as px
    dfd = fs.open_dir(px.STATE)
    try:
        rec, orig = _record(dfd, TARGETS_BAK)
        if rec is None:
            return "OK nichts gesichert"
        now = fs.read_at(dfd, px.TARGETS_FILE, 4 << 20)

        def rest(raw: bytes | None) -> dict:
            d = px.check_targets(json.loads(raw)) if raw is not None else {}
            return {k: v for k, v in d.items() if k != "local"}
        if rest(now) != rest(orig):
            raise Stop("targets.json wurde nebenbei geändert: nicht überschrieben, Sicherung bleibt liegen")
        if orig is None:
            fs.remove_tree_at(dfd, px.TARGETS_FILE)
        else:
            fs.write_at(dfd, px.TARGETS_FILE, orig, 0o600)
        if _sha(fs.read_at(dfd, px.TARGETS_FILE, 4 << 20)) != _sha(orig):
            raise Stop("targets.json nach dem Zurücksetzen nicht wie vorher")
        os.unlink(TARGETS_BAK, dir_fd=dfd)
        return "OK"
    finally:
        os.close(dfd)


def confirm() -> str:
    import nuorb_llmproxy as px
    _cfg, tg = _targets(px)
    try:
        px.panel_api("target_confirm", {"target": "local", "url": _local_url(px, tg), "confirm": True}, targets=tg)
    except ValueError as exc:   # PanelError, ProviderError
        return f"ABGELEHNT {exc}"
    return "OK"


def ask(marke: str, token: str, port: int | None = None) -> str:
    port = port or int(os.environ.get("LLMPROXY_PORT") or 8650)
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
    """Grund aus der Fehlerantwort des Proxys (nuorb.skipped[0].reason)."""
    try:
        return str(json.loads(raw)["nuorb"]["skipped"][0]["reason"])
    except (ValueError, KeyError, IndexError, TypeError):
        return "?"


# ------------------------------------------------------------------ als hermes
def cfg_begin() -> str:
    dfd = fs.open_dir(DATA)
    try:
        if fs.read_at(dfd, "config.yaml", 4 << 20) is None:
            raise Stop("config.yaml fehlt")
        mode = os.stat("config.yaml", dir_fd=dfd, follow_symlinks=False).st_mode & 0o777
        _backup(dfd, CONFIG_BAK, "config.yaml", {"written": None, "mode": mode})
        return "OK"
    finally:
        os.close(dfd)


def cfg_set(url: str) -> str:
    import yaml  # type: ignore[import-untyped]
    provider = os.environ.get("NUORB_LOCAL_PROVIDER", "pc-ollama")
    dfd = fs.open_dir(DATA)
    try:
        rec, orig = _record(dfd, CONFIG_BAK)
        if rec is None or orig is None:
            raise Stop("config.yaml nicht gesichert, nichts geändert")
        if _sha(fs.read_at(dfd, "config.yaml", 4 << 20)) != _sha(orig):
            raise Stop("config.yaml seit der Sicherung geändert, nichts überschrieben")
        cfg = yaml.safe_load(orig)
        cfg["providers"][provider]["api"] = url
        new = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True).encode()
        # erst vermerken, was gleich geschrieben wird: ein Abbruch dazwischen bleibt zurücksetzbar
        fs.write_at(dfd, CONFIG_BAK, json.dumps({**rec, "written": _sha(new)}).encode(), 0o600)
        fs.write_at(dfd, "config.yaml", new, rec["mode"])
        return "OK"
    finally:
        os.close(dfd)


def cfg_end() -> str:
    dfd = fs.open_dir(DATA)
    try:
        rec, orig = _record(dfd, CONFIG_BAK)
        if rec is None:
            return "OK nichts gesichert"
        now = _sha(fs.read_at(dfd, "config.yaml", 4 << 20))
        if orig is None or now not in (_sha(orig), rec.get("written")):
            raise Stop("config.yaml wurde nebenbei geändert: nicht überschrieben, Sicherung bleibt liegen")
        if now != _sha(orig):
            fs.write_at(dfd, "config.yaml", orig, rec["mode"])
        os.unlink(CONFIG_BAK, dir_fd=dfd)
        return "OK"
    finally:
        os.close(dfd)


def main(argv: list[str]) -> int:
    cmds = {"state": state, "begin": begin, "end": end, "confirm": confirm, "seen": seen, "issue": issue,
            "revoke": revoke, "cfg-begin": cfg_begin, "cfg-set": cfg_set, "cfg-end": cfg_end, "ask": lambda m: ask(m, os.environ.get("NUORB_E2E_TOKEN", ""))}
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
