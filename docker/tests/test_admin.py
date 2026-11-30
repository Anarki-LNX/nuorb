"""Unit-Tests für das Admin-Panel (docker/src/admin/server.py): Einrichtung, Anmeldung, Sperre, CSRF, Cookies,
Vorschau mit Sicherung und Rückgängig, Pfadprüfungen, Schwärzung."""
from __future__ import annotations

import json
import stat
import unittest

from fastapi.testclient import TestClient

from _lade import APP, SRC, lade, temp_ordner
from test_interne_schluessel import Basis as SchluesselBasis

T = temp_ordner("admin")
adm = lade("nuorb_admin_test", SRC / "admin/server.py", {
    "NUORB_HOME": str(T), "ADMIN_DATA": str(T / "data"), "HERMES_HOME": str(T / "hermes"),
    "HERMES_BIN": str(T / "fehlt/hermes"), "NUORB_UI_SETTINGS": str(T / "ui.json"), "ADMIN_CTL_DIR": str(T / "ctl"),
    "ADMIN_CERTS": str(T / "certs"), "NUORB_UI_STATIC": str(T / "static"),
    "NUORB_ALLOWED_HOSTS": "nuorb.example.org,*.ts.net",
})
BASE = "https://192.168.1.50:8444"
PW = "Test-Passwort-sicher-42"


def client(ip: str = "192.168.1.60", **h) -> TestClient:
    c = TestClient(adm.app, base_url=BASE, client=(ip, 50000))
    c.headers.update({"X-NuOrb": "1", "Origin": BASE, **h})
    return c


def einrichten() -> None:
    if not adm.auth_configured():
        adm.ensure_setup_code()
        code = adm.SETUP_FILE.read_text().strip()
        r = client("192.168.1.61").post("/api/auth/setup", json={"code": code, "password": PW})
        assert r.status_code == 200, r.text


def angemeldet(ip: str = "192.168.1.62") -> TestClient:
    einrichten()
    c = client(ip)
    r = c.post("/api/auth/login", json={"password": PW})
    assert r.status_code == 200, r.text
    return c


class A0Einrichtung(unittest.TestCase):  # vor allen anderen Klassen (unittest sortiert nach Namen)
    def test_1_setup_code_nur_fuer_den_besitzer_lesbar(self):
        if adm.auth_configured():
            self.skipTest("schon eingerichtet")
        adm.ensure_setup_code()
        self.assertEqual(stat.S_IMODE(adm.SETUP_FILE.stat().st_mode), 0o600)

    def test_2_falscher_code_wird_abgelehnt(self):
        if adm.auth_configured():
            self.skipTest("schon eingerichtet")
        adm.ensure_setup_code()
        r = client("192.168.1.70").post("/api/auth/setup", json={"code": "AAAA-BBBB-CCCC", "password": PW})
        self.assertEqual(r.status_code, 403)

    def test_3_richtiger_code_setzt_passwort_und_loescht_code(self):
        einrichten()
        self.assertTrue(adm.auth_configured())
        self.assertFalse(adm.SETUP_FILE.exists())
        self.assertEqual(stat.S_IMODE(adm.AUTH_FILE.stat().st_mode), 0o600)
        self.assertEqual(json.loads(adm.AUTH_FILE.read_text())["alg"], "scrypt")
        self.assertNotIn(PW, adm.AUTH_FILE.read_text())

    def test_4_zweite_einrichtung_geht_nicht(self):
        einrichten()
        r = client("192.168.1.71").post("/api/auth/setup", json={"code": "egal", "password": PW})
        self.assertEqual(r.status_code, 409)


class Anmeldung(unittest.TestCase):
    def test_falsches_passwort(self):
        einrichten()
        self.assertEqual(client("192.168.1.80").post("/api/auth/login", json={"password": "falsch-falsch"}).status_code, 403)

    def test_sperre_nach_fuenf_fehlversuchen(self):
        einrichten()
        c = client("192.168.1.81")
        codes = [c.post("/api/auth/login", json={"password": f"falsch-{i}"}).status_code for i in range(6)]
        self.assertEqual(codes[:5], [403] * 5)
        self.assertEqual(codes[5], 429)
        # auch das richtige Passwort kommt während der Sperre nicht durch
        self.assertEqual(c.post("/api/auth/login", json={"password": PW}).status_code, 429)

    def test_sperre_gilt_pro_adresse(self):
        einrichten()
        self.assertEqual(client("192.168.1.82").post("/api/auth/login", json={"password": PW}).status_code, 200)

    def test_sitzungscookie_ist_geschuetzt(self):
        einrichten()
        r = client("192.168.1.83").post("/api/auth/login", json={"password": PW})
        sc = r.headers.get("set-cookie", "").lower()
        for teil in ("nuorb_sess=", "httponly", "secure", "samesite=strict"):
            self.assertIn(teil, sc)
        self.assertFalse(any(r.cookies["nuorb_sess"] in json.dumps(v) or r.cookies["nuorb_sess"] in k
                             for k, v in adm.SESSIONS.items()), "Sitzung nur als Hash gespeichert")

    def test_ohne_anmeldung_gesperrt(self):
        self.assertEqual(client("192.168.1.84").get("/api/backups").status_code, 401)

    def test_abmelden(self):
        c = angemeldet("192.168.1.85")
        self.assertEqual(c.get("/api/backups").status_code, 200)
        c.post("/api/auth/logout")
        self.assertEqual(c.get("/api/backups").status_code, 401)


class Sitzungsdauer(unittest.TestCase):
    """Härtung 2: höchste Lebensdauer einer Sitzung und Obergrenze gleichzeitiger Sitzungen."""

    def test_sitzung_endet_nach_hoechstdauer_trotz_nutzung(self):
        tok = adm.new_session("192.168.1.50")
        key = adm.hashlib.sha256(tok.encode()).hexdigest()
        adm.SESSIONS[key]["start"] -= adm.SESSION_MAX_DAYS * 86400 + 60
        req = type("R", (), {"cookies": {"nuorb_sess": tok}})()
        self.assertIsNone(adm.session_of(req))
        self.assertNotIn(key, adm.SESSIONS)

    def test_gleitende_verlaengerung_nicht_ueber_die_hoechstdauer(self):
        tok = adm.new_session("192.168.1.50")
        key = adm.hashlib.sha256(tok.encode()).hexdigest()
        adm.SESSIONS[key]["start"] -= adm.SESSION_MAX_DAYS * 86400 - 3600   # noch eine Stunde
        req = type("R", (), {"cookies": {"nuorb_sess": tok}})()
        self.assertIsNotNone(adm.session_of(req))
        self.assertLessEqual(adm.SESSIONS[key]["exp"], adm.SESSIONS[key]["start"] + adm.SESSION_MAX_DAYS * 86400)

    def test_hoechstens_max_sessions_gleichzeitig(self):
        for _ in range(adm.MAX_SESSIONS + 5):
            adm.new_session("192.168.1.50")
        self.assertLessEqual(len(adm.SESSIONS), adm.MAX_SESSIONS)


class ParalleleAnmeldung(unittest.TestCase):
    """P1.1: Die Passwortprüfung blockiert den Server nicht, und parallele Fehlversuche kommen nicht an der Sperre vorbei."""

    def lauf(self, ips):
        import asyncio
        import time

        import httpx
        einrichten()

        async def go():
            hdr = {"X-NuOrb": "1", "Origin": BASE}

            async def falsch(ip, i):
                tr = httpx.ASGITransport(app=adm.app, client=(ip, 50000))
                async with httpx.AsyncClient(transport=tr, base_url=BASE, headers=hdr) as c:
                    return (await c.post("/api/auth/login", json={"password": f"falsch-{i}"})).status_code

            async def billig():
                tr = httpx.ASGITransport(app=adm.app, client=("192.168.1.199", 50000))
                async with httpx.AsyncClient(transport=tr, base_url=BASE, headers=hdr) as c:
                    t0 = time.perf_counter()
                    await asyncio.sleep(0.05)
                    r = await c.get("/api/auth/state")
                    return r.status_code, time.perf_counter() - t0 - 0.05
            return await asyncio.gather(*[falsch(ip, i) for i, ip in enumerate(ips)], billig())
        *codes, (st, dauer) = asyncio.run(go())
        return codes, st, dauer

    def test_parallele_fehlversuche_einer_adresse(self):
        codes, _, _ = self.lauf(["192.168.1.120"] * 30)
        self.assertLessEqual(codes.count(403), 5, codes)
        self.assertEqual(codes.count(403) + codes.count(429), 30, codes)

    def test_server_bleibt_bei_vielen_adressen_ansprechbar(self):
        codes, st, dauer = self.lauf([f"192.168.2.{i}" for i in range(1, 31)])
        self.assertEqual(st, 200)
        self.assertLess(dauer, 0.5, f"billiger Endpunkt brauchte {dauer:.2f} s während 30 Passwortprüfungen")


class InterneTokens(unittest.TestCase):
    """v0.7.2: Das MCP-Token des Sprachmodells darf nur /internal/assistant, das volle interne Token alles."""

    def setUp(self):
        adm.ensure_internal_token()
        self.voll = adm.INTERNAL_TOKEN_FILE.read_text().strip()
        self.mcp = adm.MCP_TOKEN_FILE.read_text().strip()

    def test_tokens_verschieden_und_nur_fuer_den_besitzer(self):
        self.assertNotEqual(self.voll, self.mcp)
        self.assertEqual(adm.MCP_TOKEN_FILE.stat().st_mode & 0o077, 0)

    def test_mcp_token_nur_fuer_assistant(self):
        self.assertTrue(adm.internal_token_ok(self.mcp, "/internal/assistant"))
        for path in ("/internal/brain", "/internal/ui", "/internal/irgendwas", ""):
            self.assertFalse(adm.internal_token_ok(self.mcp, path), path)

    def test_volles_token_fuer_alles(self):
        for path in ("/internal/assistant", "/internal/brain", "/internal/ui"):
            self.assertTrue(adm.internal_token_ok(self.voll, path))
        self.assertFalse(adm.internal_token_ok("falsch", "/internal/assistant"))

    def test_mcp_token_kommt_nicht_an_den_gehirn_schalter(self):
        c = TestClient(adm.app, base_url="https://127.0.0.1:8444", client=("127.0.0.1", 1))
        r = c.post("/internal/brain", json={"mode": "remote"}, headers={"X-NuOrb-Internal": self.mcp})
        self.assertEqual(r.status_code, 403)


class CsrfUndNetz(unittest.TestCase):
    def test_ohne_eigenen_header_abgelehnt(self):
        c = TestClient(adm.app, base_url=BASE, client=("192.168.1.90", 1))
        self.assertEqual(c.post("/api/auth/login", json={"password": PW}, headers={"Origin": BASE}).status_code, 403)

    def test_fremder_origin_abgelehnt(self):
        c = client("192.168.1.91", Origin="https://boese.example")
        self.assertEqual(c.post("/api/auth/login", json={"password": PW}).status_code, 403)

    def test_text_plain_von_fremder_seite_abgelehnt(self):
        c = TestClient(adm.app, base_url=BASE, client=("192.168.1.92", 1))
        r = c.post("/api/auth/login", content=b'{"password":"x"}',
                   headers={"Origin": "https://boese.example", "Content-Type": "text/plain"})
        self.assertEqual(r.status_code, 403)

    def test_nur_heimnetz(self):
        c = TestClient(adm.app, base_url=BASE, client=("203.0.113.5", 1))
        self.assertEqual(c.get("/api/auth/state").status_code, 403)

    def test_internal_nur_loopback(self):
        c = TestClient(adm.app, base_url=BASE, client=("192.168.1.93", 1))
        self.assertEqual(c.post("/internal/brain", json={}, headers={"X-NuOrb-Internal": "x"}).status_code, 403)

    def test_internal_ohne_token_auch_von_loopback_abgelehnt(self):
        c = TestClient(adm.app, base_url=BASE, client=("127.0.0.1", 1))
        self.assertEqual(c.post("/internal/brain", json={}, headers={"X-NuOrb-Internal": "falsch"}).status_code, 403)

    def test_sicherheitskoepfe(self):
        r = client("192.168.1.94").get("/api/auth/state")
        self.assertIn("script-src 'self'", r.headers.get("content-security-policy", ""))
        self.assertEqual(r.headers.get("x-frame-options"), "DENY")


class AenderungenMitSicherung(unittest.TestCase):
    SKILL = "skill:nuorb-test/demo"
    TEXT = "---\nname: demo\ndescription: Testskill\n---\nErster Stand\n"

    def test_vorschau_anwenden_und_rueckgaengig(self):
        c = angemeldet("192.168.1.100")
        p = adm.make_preview(self.SKILL, self.TEXT, "Test anlegen")
        self.assertIn("+Erster Stand", p["diff"])
        r = c.post(f"/api/change/{p['preview']}/apply")
        self.assertEqual(r.status_code, 200, r.text)
        pfad, _ = adm.file_path(self.SKILL)
        self.assertEqual(pfad.read_text(), self.TEXT)
        bid = r.json()["backup"]
        # zweite Änderung, dann die Sicherung der ersten zurückholen (Rückgängig)
        p2 = adm.make_preview(self.SKILL, self.TEXT.replace("Erster", "Zweiter"), "Test ändern")
        self.assertEqual(c.post(f"/api/change/{p2['preview']}/apply").status_code, 200)
        r = c.post(f"/api/backups/{bid}/restore")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(c.post(f"/api/change/{r.json()['preview']}/apply").status_code, 200)
        self.assertFalse(pfad.exists(), "Rückgängig auf den Stand vor dem Anlegen löscht den Skill wieder")

    def test_vorschau_verfaellt_nach_gebrauch(self):
        c = angemeldet("192.168.1.101")
        p = adm.make_preview("skill:nuorb-test/einmal", self.TEXT, "einmal")
        self.assertEqual(c.post(f"/api/change/{p['preview']}/apply").status_code, 200)
        self.assertEqual(c.post(f"/api/change/{p['preview']}/apply").status_code, 410)

    def test_zwischendurch_geaenderte_datei_wird_nicht_ueberschrieben(self):
        c = angemeldet("192.168.1.102")
        key = "skill:nuorb-test/konflikt"
        p = adm.make_preview(key, self.TEXT, "anlegen")
        pfad, _ = adm.file_path(key)
        pfad.parent.mkdir(parents=True, exist_ok=True)
        pfad.write_text("von Hermes geändert\n")
        self.assertEqual(c.post(f"/api/change/{p['preview']}/apply").status_code, 409)
        self.assertEqual(pfad.read_text(), "von Hermes geändert\n")

    def test_ungueltiger_skill_wird_abgelehnt(self):
        with self.assertRaises(adm.HTTPException):
            adm.make_preview("skill:nuorb-test/kaputt", "kein Kopf\n", "kaputt")


class Pfadpruefungen(unittest.TestCase):
    def test_unbekannte_datei(self):
        for key in ("../../etc/passwd", "skill:../x", "skill:a/../../b", "skill:A/B", "skill:/abs", ""):
            with self.subTest(key=key), self.assertRaises(adm.HTTPException):
                adm.file_path(key)

    def test_sicherung_mit_pfadanteil(self):
        c = angemeldet("192.168.1.110")
        for bid in ("..", "..%2F..%2Fetc", "gibt-es-nicht"):
            with self.subTest(bid=bid):
                self.assertIn(c.post(f"/api/backups/{bid}/restore").status_code, (404, 405))


class AuditLog(unittest.TestCase):
    """P2.12: Nutzereingaben im Audit-Log erzeugen keine neuen Spalten oder Zeilen."""

    def test_tabs_und_zeilenumbrueche_werden_maskiert(self):
        log = adm.DATA / "audit.log"
        vorher = log.read_text().count("\n") if log.exists() else 0
        adm.audit("192.168.1.60", "Zeitplan angelegt: Licht\taus\n2026-01-01T00:00:00\tadmin\tgefälschte Zeile")
        zeilen = log.read_text().splitlines()
        self.assertEqual(len(zeilen), vorher + 1)
        felder = zeilen[-1].split("\t")
        self.assertEqual(len(felder), 3)
        self.assertIn("\\n2026", felder[2])


class Schwaerzung(unittest.TestCase):
    def test_schluessel_werden_verborgen(self):
        for geheim in ("sk-" + "ant-api03-" + "x" * 40, "Bearer " + "a" * 40):  # zur Laufzeit zusammengesetzt (Datenschutz-Scan)
            with self.subTest(geheim=geheim[:12]):
                self.assertNotIn(geheim[-20:], adm.redact_text(f"Wert: {geheim} Ende"))

    def test_baum_mit_geheimen_schluesseln(self):
        out = adm.redact_tree({"api_key": "geheim1234567890", "name": "sichtbar", "liste": [{"token": "abcdefgh12345678"}]})
        self.assertEqual(out["name"], "sichtbar")
        self.assertNotEqual(out["api_key"], "geheim1234567890")
        self.assertNotEqual(out["liste"][0]["token"], "abcdefgh12345678")


class HostAllowlist(unittest.TestCase):
    """P1.5: DNS-Rebinding. Fremde Hostnamen werden abgelehnt, die Formen aus dem Heimnetz gehen durch."""
    ERLAUBT = ["192.168.1.50:{p}", "192.168.1.50", "[fe80::1]:{p}", "[::1]", "localhost:{p}", "nuorb:{p}", "nuorb.local:{p}",
               "nuorb.fritz.box", "nuorb.home.arpa", "nuorb.lan:{p}", "nuorb.example.org:{p}", "geraet.tail1234.ts.net"]
    VERBOTEN = ["boese.example:{p}", "nuorb.example.org.boese.example", "192.168.1.50.nip.io", "example.org", "ts.net.boese.example"]

    def test_hosts(self):
        for h in self.ERLAUBT:
            with self.subTest(host=h):
                self.assertNotEqual(host_anfrage(h.format(p=8444)).status_code, 421)
        for h in self.VERBOTEN:
            with self.subTest(host=h):
                self.assertEqual(host_anfrage(h.format(p=8444)).status_code, 421)


def host_anfrage(host):
    return TestClient(adm.app, base_url=BASE, client=("192.168.1.60", 1)).get("/api/auth/state", headers={"Host": host})

class ZwischendateiVorDemUmbenennen(unittest.TestCase):
    """v0.7.4-Fix: Besitz und Rechte an der Zwischendatei setzen, bevor sie das Ziel ersetzt (kein Fenster mit falschem Besitzer)."""

    def test_hook_vor_dem_umbenennen(self):
        ziel = T / "rennen" / "config.yaml"
        ziel.parent.mkdir(parents=True, exist_ok=True)
        ziel.write_text("alt: 1\n")
        gesehen = []

        def hook(tmp, final):
            gesehen.append((tmp.exists(), tmp.read_text(), final == ziel, ziel.read_text()))

        alt = adm.PREPARE_TMP
        adm.PREPARE_TMP = hook
        try:
            adm.atomic_write(ziel, "neu: 2\n")
        finally:
            adm.PREPARE_TMP = alt
        self.assertEqual(gesehen, [(True, "neu: 2\n", True, "alt: 1\n")])   # Ziel noch alt, Zwischendatei fertig
        self.assertEqual(ziel.read_text(), "neu: 2\n")



class AnthropicSchluessel(unittest.TestCase):
    """v0.7.5: Schlüssel direkt auf „Modell & Fallback“ über /api/env/save, mit derselben Prüfung wie die Einrichtung."""

    def test_falscher_schluessel_abgelehnt(self):
        r = angemeldet("192.168.1.90").post("/api/env/save", json={"name": "ANTHROPIC_API_KEY", "value": "abc123"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("sk-ant", r.json()["detail"])

    def test_richtiger_schluessel_als_vorschau(self):
        r = angemeldet("192.168.1.91").post("/api/env/save", json={"name": "ANTHROPIC_API_KEY", "value": " sk-ant-" + "a" * 40 + " "})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("ANTHROPIC_API_KEY", r.json()["desc"])

    def test_andere_variablen_ohne_schluesselpruefung(self):
        r = angemeldet("192.168.1.92").post("/api/env/save", json={"name": "OPENAI_API_KEY", "value": "abc123"})
        self.assertEqual(r.status_code, 200, r.text)


class PruefausgabeModell(unittest.TestCase):
    """v0.7.5: bekannte Zeilen von `hermes fallback check` werden erklärt, echte Ergebnisse bleiben stehen."""
    PNPM = "⚠ install out of sync (pnpm: not installed or outdated) \u2014 this docker-managed install must rebuild the artifact to fix\n"
    NOFB = "\n  No fallback providers configured. Add one with: hermes fallback add\n"
    TABLE = ("\n  #  Provider / model   Config  Auth    Live\n  1  anthropic / claude-haiku-5-5   ok   FAIL   \u2014\n"
             "     No Anthropic credentials found. Run 'hermes auth add anthropic' to sign in, or set ANTHROPIC_API_KEY.\n"
             "\n  Static check only (no inference request sent).\n")

    def test_lokal_ohne_ausweich_ist_gewollt(self):
        out, notes = adm.explain_check(self.PNPM + self.NOFB, "local")
        self.assertEqual(out, "")
        self.assertEqual(len(notes), 2)
        self.assertIn("Docker-Image", notes[0])
        self.assertIn("Modus Lokal", notes[1])

    def test_automatisch_ohne_ausweich_bleibt_ein_hinweis(self):
        out, notes = adm.explain_check(self.NOFB, "auto")
        self.assertIn("No fallback providers configured", out)
        self.assertIn("Modus Automatisch", notes[0])

    def test_fehlender_schluessel_erklaert_tabelle_bleibt(self):
        out, notes = adm.explain_check(self.PNPM + self.TABLE, "auto")
        self.assertIn("anthropic / claude-haiku-5-5", out)
        self.assertIn("FAIL", out)
        self.assertNotIn("No Anthropic credentials", out)
        self.assertNotIn("pnpm", out)
        self.assertTrue(any("ANTHROPIC_API_KEY" in n for n in notes))

    def test_unbekannte_zeilen_unveraendert(self):
        raw = "Error: something real broke\n  1  ollama / x   FAIL\n"
        self.assertEqual(adm.explain_check(raw, "local"), (raw.strip("\n"), []))

    def test_pnpm_ausserhalb_von_docker_bleibt(self):
        raw = "⚠ install out of sync (pnpm: not installed or outdated), run hermes update to fix"
        self.assertEqual(adm.explain_check(raw, "local")[0], raw)


class Kontextgrenze(unittest.TestCase):
    """v0.7.8: „Modell & Fallback“ nimmt dieselbe Untergrenze wie die Einrichtung. Hermes v0.23.4 startet den Agenten
    unter 64000 Token nicht (agent/model_metadata.py MINIMUM_CONTEXT_LENGTH, agent/agent_init.py)."""

    def test_konstante_entspricht_hermes(self):
        self.assertEqual(adm.CTX_MIN, 64000)
        self.assertEqual(adm.CTX_MAX, 1048576)
        import os
        from pathlib import Path
        quelle = os.environ.get("NUORB_HERMES_SRC")   # optional: ausgepacktes /opt/hermes zum Gegenprüfen
        if quelle and (pfad := Path(quelle) / "agent/model_metadata.py").is_file():
            self.assertIn(f"MINIMUM_CONTEXT_LENGTH = {adm.CTX_MIN // 1000}_000", pfad.read_text(encoding="utf-8"))

    def test_zu_kleiner_kontext_abgelehnt(self):
        c = angemeldet("192.168.1.93")
        for n in (2048, 32768, adm.CTX_MIN - 1, adm.CTX_MAX + 1):
            r = c.post("/api/models/save", json={"context_length": n})
            self.assertEqual(r.status_code, 400, n)
            self.assertIn("64k", r.json()["detail"])

    def test_grenzwerte_erlaubt(self):
        c = angemeldet("192.168.1.94")
        for n in (adm.CTX_MIN, 65536, adm.CTX_MAX):
            r = c.post("/api/models/save", json={"context_length": n})
            self.assertEqual(r.status_code, 200, f"{n}: {r.text}")

    def test_panel_feld_und_uebersetzung_passen(self):
        static = SRC / "admin/static"
        self.assertIn(f'min="{adm.CTX_MIN}"', (static / "admin.js").read_text(encoding="utf-8"))
        self.assertIn(f"Hermes braucht mindestens 64k Kontext ({adm.CTX_MIN} bis {adm.CTX_MAX}).",
                      (static / "i18n-en.js").read_text(encoding="utf-8"))


class AnbieterPanel(unittest.TestCase):
    """PK4: /api/providers*. Schlüssel nur „gesetzt“, nie im Klartext in Antworten oder Diffs; Modelllisten gegen
    einen Fake-Server (httpx.MockTransport); Cloud-Ziele im Routing nur mit Bestätigung. Platzhalter-Schlüssel."""
    KEY = "sk-proj-" + "Q" * 40

    def setUp(self):
        cfg = adm.FILES["config"][0]
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("model:\n  provider: custom:pc-ollama\n  default: qwen3:8b\nproviders:\n  pc-ollama:\n"
                       "    name: Ollama\n    api: http://192.168.1.50:11434/v1\n")
        adm.FILES["env"][0].write_text(f"API_SERVER_KEY=intern\nOPENAI_API_KEY={self.KEY}\n")
        adm.ROUTING_FILE.unlink(missing_ok=True)
        adm.prov._CACHE.clear()
        self.c = angemeldet("192.168.1.120")

    def test_uebersicht_ohne_klartext(self):
        r = self.c.get("/api/providers")
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        by = {x["id"]: x for x in d["catalog"]}
        self.assertTrue(by["openai"]["key_set"])
        self.assertFalse(by["deepseek"]["key_set"])
        self.assertEqual(set(by), {"openai", "openrouter", "deepseek", "gemini", "mistral", "anthropic"})
        self.assertNotIn(self.KEY, r.text)
        self.assertNotIn("intern", r.text)
        self.assertEqual({x["role"] for x in d["roles"]}, set(adm.prov.ROLES))

    def test_schluessel_setzen_mit_pruefmuster(self):
        self.assertEqual(self.c.post("/api/providers/key", json={"provider": "deepseek", "value": "falsch"}).status_code, 400)
        self.assertEqual(self.c.post("/api/providers/key", json={"provider": "local", "value": "x" * 30}).status_code, 400)
        neu = "sk-" + "R" * 32
        r = self.c.post("/api/providers/key", json={"provider": "deepseek", "value": neu})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn(neu, r.text)                     # Diff maskiert
        self.assertIn("DEEPSEEK_API_KEY", r.json()["diff"])
        self.assertEqual(self.c.post(f"/api/change/{r.json()['preview']}/apply").status_code, 200)
        self.assertIn(f"DEEPSEEK_API_KEY={neu}", adm.FILES["env"][0].read_text())
        self.assertNotIn(neu, self.c.get("/api/providers").text)

    def test_modellliste_mit_fake_server(self):
        import httpx
        seen = []

        def h(req):
            seen.append(req.headers.get("authorization"))
            return httpx.Response(200, json={"data": [{"id": "gpt-test"}]})
        orig = adm.prov.list_models

        async def fake(t, k, **kw):
            return await orig(t, k, transport=httpx.MockTransport(h), **kw)
        adm.prov.list_models = fake
        try:
            r = self.c.post("/api/providers/models", json={"target": "openai"})
            self.assertEqual(r.json()["models"], [{"id": "gpt-test"}])
            self.assertEqual(seen, ["Bearer " + self.KEY])
            self.assertNotIn(self.KEY, r.text)
            self.assertFalse(self.c.post("/api/providers/models", json={"target": "gemini"}).json()["ok"])  # kein Schlüssel
            self.assertEqual(self.c.post("/api/providers/models", json={"target": "ep:nix"}).status_code, 404)
        finally:
            adm.prov.list_models = orig

    def test_endpunkt_und_routing(self):
        bad = self.c.post("/api/providers/endpoint", json={"name": "fremd", "url": "file:///etc/passwd"})
        self.assertEqual(bad.status_code, 400)
        r = self.c.post("/api/providers/endpoint", json={"name": "fremd", "label": "Fremd",
                                                         "url": "https://llm.example.org/v1", "with_key": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["danger"])               # nicht im Heimnetz
        self.assertEqual(self.c.post(f"/api/change/{r.json()['preview']}/apply").status_code, 200)
        cfg = adm.FILES["config"][0].read_text()
        self.assertIn("key_env: NUORB_EP_FREMD_API_KEY", cfg)
        self.assertNotIn("key_cmd", cfg)
        rt = {"roles": {"subagents": {"target": "ep:fremd", "model": "m1"}}, "fallback": []}
        r = self.c.post("/api/providers/routing", json=rt)
        self.assertEqual(r.status_code, 409)              # Cloud nicht bestätigt
        self.assertFalse(adm.ROUTING_FILE.exists())
        r = self.c.post("/api/providers/routing", json={**rt, "confirm_cloud": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("custom:fremd", r.json()["diff"])
        self.assertEqual(self.c.post("/api/providers/endpoint", json={"name": "fremd", "remove": True}).status_code, 409)
        self.assertEqual(self.c.post("/api/providers/routing", json={"roles": {"x": {}}}).status_code, 400)

    def test_routing_cloud_bestaetigung_fuer_proxy_rollen(self):
        """Review W3: coding -> OpenAI (nur im LLM-Proxy wirksam) wurde bisher ohne Bestätigung gespeichert."""
        for regel in ({"target": "openai", "model": "gpt-x"}, {"target": "local", "model": "gpt-oss:120b-cloud"}):
            with self.subTest(regel=regel):
                adm.ROUTING_FILE.unlink(missing_ok=True)
                rt = {"roles": {"coding": regel}, "fallback": []}
                r = self.c.post("/api/providers/routing", json=rt)
                self.assertEqual(r.status_code, 409, r.text)
                self.assertFalse(adm.ROUTING_FILE.exists())
                r = self.c.post("/api/providers/routing", json={**rt, "confirm_cloud": True})
                self.assertEqual(r.status_code, 200, r.text)


class PanelLaufzeit(SchluesselBasis):
    """Echte Läufe der Panel-Ergänzungen aus admin_main.py (guard_state, /api/mcp). admin_main bekommt ein eigenes
    server-Modul, damit die Routen von test_admin (adm) unverändert bleiben."""

    @classmethod
    def setUpClass(cls):
        import asyncio
        import os
        import sys
        cls.asyncio, cls.os = asyncio, os
        cls.T = temp_ordner("panel")
        env = {"NUORB_HOME": str(cls.T), "ADMIN_DATA": str(cls.T / "data"), "HERMES_HOME": str(cls.T / "hermes"),
               "HERMES_BIN": str(cls.T / "fehlt/hermes"), "NUORB_UI_SETTINGS": str(cls.T / "ui.json"),
               "ADMIN_CTL_DIR": str(cls.T / "ctl"), "ADMIN_CERTS": str(cls.T / "certs"), "NUORB_UI_STATIC": str(cls.T / "static")}
        os.environ.pop("NUORB_HFS_SOCKET", None)
        cls.srv = lade("server", SRC / "admin/server.py", env)   # admin_main macht "import server as adm"
        cls.am = lade("nuorb_admin_main_test", APP / "admin_main.py", env)
        sys.modules.pop("server", None)

    def test_interne_schluessel_nie_ueber_den_umgebungsproxy(self):
        """Review 3b X1: internes Token, API_SERVER_KEY und LLM-Schlüssel gehen trotz HTTP_PROXY direkt ans Ziel."""
        am, srv, run = self.am, self.srv, self.asyncio.run
        (self.T / "internal.token").write_text("geheim-intern\n")
        tls = self.os.environ.get("NUORB_TLS")
        alt = {n: getattr(srv, n) for n in ("UI_URL", "HERMES_URL", "INTERNAL_TOKEN_FILE", "hermes_auth")}
        srv.INTERNAL_TOKEN_FILE = self.T / "internal.token"
        srv.hermes_auth = lambda: {"Authorization": "Bearer geheim-hermes"}
        self.os.environ["NUORB_TLS"] = "off"

        def ziel(name, fn):
            def aufruf(url):
                setattr(srv, name, url)
                try:
                    run(fn(url))
                except am.HTTPException:
                    pass                       # eine Weiterleitung meldet das Panel als Fehler
            return aufruf
        try:
            for schluessel, aufruf in (
                    ("geheim-intern", ziel("UI_URL", lambda u: srv.probe(u + "/api/status"))),
                    ("geheim-intern", ziel("UI_URL", lambda u: am.tts_test(self._Req("POST", {"text": "x"})))),
                    ("Bearer geheim-hermes", ziel("HERMES_URL", lambda u: srv.hermes_api("GET", "/api/jobs"))),
                    ("Bearer geheim-llm", lambda u: run(srv.llm_detect("openai", u, "geheim-llm"))),
                    ("Bearer geheim-llm", lambda u: run(srv.llm_tools_probe(u, "geheim-llm", "m")))):
                with self.subTest(schluessel=schluessel):
                    self.pruefe(aufruf, schluessel)
        finally:
            for n, v in alt.items():
                setattr(srv, n, v)
            if tls is None:
                self.os.environ.pop("NUORB_TLS")
            else:
                self.os.environ["NUORB_TLS"] = tls

    def test_panel_und_proxy_stufen_gleich_ein(self):
        """Review 3b X2 (exp8_a.py): dieselben Ziele, dieselbe Bestätigung, dieselbe Einstufung."""
        am, lp = self.am, self.am.nuorb_llmproxy
        pv = lp.providers_module()
        cfg = {"pc-ollama": {"api": "http://ollama:11434/v1"}, "haus": {"api": "http://llm.home.arpa/v1"}}
        alt, lp.STATE = lp.STATE, str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        try:
            lp.save_targets(lp.STATE, {
                "local": {"url": "http://ollama:11434/v1", "cloud": False, "owner": None, "confirmed": 1},
                "ep:haus": {"url": "http://llm.home.arpa/v1", "cloud": True, "owner": None, "confirmed": 1}})
            panel = am.adm.prov_targets({"providers": cfg})
            proxy = pv.targets(lp._providers_cfg({"providers": cfg}), lp.LOCAL_PROVIDER, lp.load_targets(lp.STATE))
            self.assertEqual({k: v["cloud"] for k, v in panel.items()}, {k: v["cloud"] for k, v in proxy.items()})
            self.assertEqual((panel["local"]["cloud"], panel["ep:haus"]["cloud"]), (False, True))
            rt = pv.check_routing({"roles": {"coding": {"target": "ep:haus", "model": "m"}}}, panel)
            self.assertEqual(len(pv.routing_changes(rt, panel)[1]), 1)
            self.os.chmod(self.os.path.join(lp.STATE, "targets.json"), 0o644)      # unlesbar: alles Cloud
            self.assertTrue(all(t["cloud"] for t in am.adm.prov_targets({"providers": cfg}).values()))
        finally:
            lp.STATE = alt
        for p in (["x"], "x", None):                               # X8: providers ist keine Zuordnung
            self.assertIn("local", am.adm.prov_targets({"providers": p}))

    def test_cloud_erst_nach_rueckfrage_und_wiederherstellung(self):
        """Review 3b X2 und X8: Der Server verlangt die Cloud-Bestätigung, wenn die Auflösung sie nötig macht."""
        am, lp = self.am, self.am.nuorb_llmproxy
        url = "http://llm.home.arpa/v1"                            # der Name sieht lokal aus
        alt = lp.STATE, lp.own_ip, lp.resolve_ips, am.adm.prov_targets
        alt_res, lp.default_resolver = lp.default_resolver, lambda: lp.Resolver(*[str(self.T / "leer/x")] * 3)
        lp.STATE = str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        lp.own_ip, lp.resolve_ips = lambda ip: False, lambda host, port: ["93.184.216.34"]
        res = self._resolver("haus", url)
        lp.default_resolver = lambda: res
        am.adm.prov_targets = lambda cfg=None: lp.providers_module().targets({"haus": {"api": url}}, "pc-ollama")
        try:
            check = self._ruf(am.llm_targets_get)["targets"]
            check = {t["id"]: t["check"] for t in check}["ep:haus"]
            self._fehler(am.llm_targets_set, 400, body={"target": "ep:haus", "url": url, "confirm": True})   # ohne Kennung (Y3)
            body = {"target": "ep:haus", "url": url, "confirm": True, "check": check}
            r = self._ruf(am.llm_targets_set, "POST", dict(body))
            self.assertEqual((r.status_code, json.loads(r.body)["confirm_cloud"]), (409, True))
            self.assertEqual(lp.load_targets(lp.STATE), {})
            r = self._ruf(am.llm_targets_set, "POST", {**body, "confirm_cloud": True})
            self.assertTrue(r["cloud"])
            self.assertNotIn("key", r)                             # der Fingerabdruck bleibt auf dem Server
            self._fehler(am.llm_targets_reset, 400, body={"confirm": True})
            self.os.chmod(self.os.path.join(lp.STATE, "targets.json"), 0o644)
            self._fehler(am.llm_targets_set, 409, body={**body, "confirm_cloud": True})
            self._fehler(am.llm_targets_reset, 400, body={})
            r = self._ruf(am.llm_targets_reset, "POST", {"confirm": True})
            self.assertEqual(lp.load_targets(lp.STATE), {})
            self.assertIn("LLM proxy target confirmations reset", (self.srv.DATA / "audit.log").read_text())
            have = {(x.path, m) for x in am.app.routes if getattr(x, "path", "").startswith("/api/llm-clients/targets")
                    for m in (getattr(x, "methods", None) or ())}
            self.assertIn(("/api/llm-clients/targets/reset", "POST"), have)
        finally:
            lp.STATE, lp.own_ip, lp.resolve_ips, am.adm.prov_targets = alt
            lp.default_resolver = alt_res

    def test_config_lesen_mit_frist_und_grenze(self):
        """Review 3c Y2: vor dem Parsen begrenzt, in einem eigenen Thread und mit Frist."""
        import time
        from unittest import mock
        srv, asyncio = self.srv, self.asyncio
        cfg = srv.FILES["config"][0]
        cfg.parent.mkdir(parents=True, exist_ok=True)
        vorher = cfg.read_text() if cfg.exists() else ""
        try:
            cfg.write_text("# Vorlage von Hermes: 133735 Bytes\n" * 4000 + "providers: {}\n")
            self.assertEqual(asyncio.run(srv.config_plain()), {"providers": {}})
            cfg.write_text("# x\n" * 70_000 + "providers: {}\n")
            with mock.patch.object(srv, "YAML") as yaml, self.assertRaises(self.am.HTTPException) as cm:
                srv.load_config_rt()
            self.assertEqual((cm.exception.status_code, yaml.called), (409, False))
        finally:
            cfg.write_text(vorher)

        async def lauf():
            pausen, t0 = [], time.monotonic()

            async def takt():
                vor = time.monotonic()
                while True:
                    await asyncio.sleep(0.02)
                    pausen.append(time.monotonic() - vor)
                    vor = time.monotonic()
            t = asyncio.ensure_future(takt())
            with self.assertRaises(self.am.HTTPException) as cm:
                await srv.config_plain()
            t.cancel()
            return cm.exception.status_code, max(pausen), time.monotonic() - t0
        with mock.patch.object(srv, "load_config_rt", lambda: time.sleep(1) or {}), \
                mock.patch.object(srv, "CONFIG_TIMEOUT", 0.3):
            status, pause, dauer = asyncio.run(lauf())
        self.assertEqual(status, 503)
        self.assertLess(pause, 0.2)
        self.assertLess(dauer, 0.9)

    def test_sperrdatei_reparieren_route(self):
        am, lp = self.am, self.am.nuorb_llmproxy
        alt, lp.STATE = lp.STATE, str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        try:
            self.assertIn(("/api/llm-clients/lock-repair", {"POST"}),
                          [(r.path, r.methods) for r in am.app.routes if hasattr(r, "methods")])
            lp.init_gate(lp.STATE)
            r = self._ruf(am.llm_clients_create, "POST", {"name": "x", "roles": ["coding"]})
            self._fehler(am.llm_gate_open, 400, body={"confirm": True})      # nichts gesperrt
            self.os.chmod(self.os.path.join(lp.STATE, ".lock"), 0o644)
            a = self._ruf(am.llm_clients_revoke, "POST", {"confirm": True}, cid=r["id"])
            self.assertEqual(a.status_code, 503)                             # B3: sagt, dass alles gestoppt ist
            self.assertRegex(json.loads(a.body)["detail"], "Sendesperre ist gesetzt|send lock is set")
            o = self._ruf(am.llm_clients_get)
            self.assertEqual((o["lock"]["fixable"], o["gate"]["open"]), (True, False))
            self._fehler(am.llm_lock_repair, 400, body={})
            self._ruf(am.llm_lock_repair, "POST", {"confirm": True})
            self.assertFalse(self._ruf(am.llm_clients_get)["gate"]["open"])  # die Reparatur öffnet nichts
            self._fehler(am.llm_clients_create, 400, body={"name": "y", "roles": ["coding"]})
            self._ruf(am.llm_clients_revoke, "POST", {"confirm": True}, cid=r["id"])
            self.assertFalse(self._ruf(am.llm_clients_get)["gate"]["open"])
            self._fehler(am.llm_gate_open, 400, body={})
            self._ruf(am.llm_gate_open, "POST", {"confirm": True})
            self.assertTrue(self._ruf(am.llm_clients_get)["gate"]["open"])
            self.assertIn(("/api/llm-clients/gate-open", {"POST"}),
                          [(x.path, x.methods) for x in am.app.routes if hasattr(x, "methods")])
            audit = (self.srv.DATA / "audit.log").read_text()
            for zeile in ("LLM proxy lock file repaired: 0644 -> 0600", f"LLM proxy revoke FAILED: {r['id']}",
                          "LLM proxy sending allowed again"):
                self.assertIn(zeile, audit)
        finally:
            lp.STATE = alt

    def test_rollen_schalter_route(self):
        """Review 3c Y5: 409 mit der Liste der Lockerungen, Audit-Eintrag je Änderung."""
        am, lp = self.am, self.am.nuorb_llmproxy
        alt, lp.STATE = lp.STATE, str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        try:
            rev = self._ruf(am.llm_routing_get)["rev"]
            body = {"changes": {"docs": {"allow_cloud": True}}, "rev": rev}
            r = self._ruf(am.llm_roles_set, "POST", dict(body))
            self.assertEqual((r.status_code, json.loads(r.body)["loosens"]), (409, ["docs:allow_cloud"]))
            self._ruf(am.llm_roles_set, "POST", {**body, "confirm_loosen": ["docs:allow_cloud"]})
            self.assertTrue(lp.load_routes(lp.STATE)["roles"]["docs"]["allow_cloud"])
            self._fehler(am.llm_roles_set, 409, body={**body, "changes": {"tests": {"allow_cloud": True}},
                                                      "confirm_loosen": ["tests:allow_cloud"]})
            self._ruf(am.llm_roles_set, "POST", {"changes": {"docs": {"allow_cloud": False}}})
            audit = (self.srv.DATA / "audit.log").read_text()
            self.assertIn("LLM proxy roles changed: docs.allow_cloud=True (loosened: docs:allow_cloud)", audit)
            self.assertIn("LLM proxy roles changed: docs.allow_cloud=False (loosened: -)", audit)
        finally:
            lp.STATE = alt

    def test_panel_und_proxy_lesen_yaml_verschieden(self):
        """Review 3c Y6 (exp10_d.py, exp10_g.py): Liest der Proxy etwas anderes als das Panel, wird nicht bestätigt."""
        am, lp, srv = self.am, self.am.nuorb_llmproxy, self.srv
        u = "http://192.168.1.50:11434/v1"
        gleich = {"normal": f"providers:\n  pc-ollama:\n    api: {u}\n    api_key: abc\n",
                  "alias": f"x: &x {{api: '{u}', api_key: abc}}\nproviders:\n  pc-ollama: *x\n"}
        anders = {"merge im eintrag": f"x: &x\n  api: {u}\nproviders:\n  pc-ollama:\n    <<: *x\n",
                  "merge oben": f"x: &x\n  providers:\n    pc-ollama:\n      api: {u}\n<<: *x\n",
                  "merge nur schluessel": f"x: &x\n  api_key: abc\nproviders:\n  pc-ollama:\n    <<: *x\n    api: {u}\n",
                  "null und base_url": f"providers:\n  pc-ollama:\n    api: 0\n    base_url: {u}\n",
                  "false und base_url": f"providers:\n  pc-ollama:\n    api: false\n    base_url: {u}\n",
                  "eigener tag": f"providers:\n  pc-ollama:\n    api: !x {u}\n",
                  "binary": "providers:\n  pc-ollama:\n    api: !!binary aHR0cDovLzE5Mi4xNjguMS41MA==\n",
                  "doppelt": f"providers:\n  pc-ollama:\n    api: http://172.16.0.9/v1\n    api: {u}\n",
                  "doppelter eintrag": f"providers:\n  pc-ollama:\n    api: {u}\n  pc-ollama:\n    api: {u}\n"}
        cfg = srv.FILES["config"][0]
        cfg.parent.mkdir(parents=True, exist_ok=True)
        vorher = cfg.read_text() if cfg.exists() else ""
        alt = lp.STATE, lp.own_ip, lp.default_resolver
        lp.own_ip = lambda ip: False
        lp.default_resolver = lambda: lp.Resolver(str(cfg), str(self.T / "leer/x"), str(self.T / "leer/x"))
        try:
            for name, text in {**gleich, **anders}.items():
                with self.subTest(fall=name):
                    lp.STATE = str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
                    cfg.write_text(text)
                    try:
                        tg = am.adm.prov_targets()
                    except Exception:   # noqa: BLE001  das Panel kann die Datei gar nicht lesen (doppelte Schlüssel)
                        tg = lp.providers_module().targets({"pc-ollama": {"api": u}}, "pc-ollama")
                    zeile = lp.panel_api("targets", targets=tg)["targets"][0]
                    self.assertEqual(zeile["id"], "local")
                    body = {"target": "local", "url": u, "confirm": True}
                    if name in gleich:
                        self.assertEqual((zeile["state"], zeile["url"]), ("missing", u))
                        lp.panel_api("target_confirm", body, targets=tg)
                        self.assertEqual(lp.panel_api("targets", targets=tg)["targets"][0]["state"], "ok")
                    else:
                        self.assertIn(zeile["state"], ("ambiguous", "unreadable", "invalid"))
                        with self.assertRaises(lp.PanelError) as cm:
                            lp.panel_api("target_confirm", body, targets=tg)
                        if zeile["state"] == "ambiguous":
                            self.assertIn("<<", str(cm.exception))
                        self.assertEqual(lp.load_targets(lp.STATE), {})
        finally:
            lp.STATE, lp.own_ip, lp.default_resolver = alt
            cfg.write_text(vorher)

    def _resolver(self, name, url):
        """Resolver mit derselben Adresse wie die Ziele des Tests (Panel und Proxy müssen gleich lesen, Y6)."""
        d = self.T / f"cfg{len(list(self.T.iterdir()))}"
        d.mkdir()
        (d / "config.yaml").write_text(f"providers:\n  {name}:\n    api: {url}\n")
        return self.am.nuorb_llmproxy.Resolver(str(d / "config.yaml"), str(d / ".env"), str(d / "routing.json"))

    # ---------------------------------------------------------------- Review 3d Z9: Panel blockiert nicht
    def _mit_takt(self, coro_fn):
        """coro_fn() ausführen und die längste Pause der Ereignisschleife messen."""
        import time
        asyncio = self.asyncio

        async def lauf():
            pausen = [0.0]

            async def takt():
                vor = time.monotonic()
                while True:
                    await asyncio.sleep(0.02)
                    pausen.append(time.monotonic() - vor)
                    vor = time.monotonic()
            t = asyncio.ensure_future(takt())
            await asyncio.sleep(0.05)
            try:
                return await coro_fn(), max(pausen)
            finally:
                t.cancel()
        return asyncio.run(lauf())

    def test_langsamer_dateidienst_haelt_weder_healthcheck_noch_widerruf_auf(self):
        """exp11_i.py: Jeder Lesevorgang dauert. Schleife, Anmeldezustand und Widerruf laufen weiter."""
        import time
        from unittest import mock
        am, srv, asyncio, lp = self.am, self.srv, self.asyncio, self.am.nuorb_llmproxy
        alt, lp.STATE = lp.STATE, str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        lp.init_gate(lp.STATE)
        echt = srv.read_text

        def langsam(p):
            time.sleep(0.3)
            return echt(p)

        async def alles():
            cid = (await am.llm_clients_create(self._Req("POST", {"name": "x", "roles": ["coding"]})))["id"]
            lang = [asyncio.ensure_future(f()) for f in [srv.skills_list] * 4 + [srv.smarthome_get] * 4]
            lang += [asyncio.ensure_future(am.setup_get(None)) for _ in range(2)]
            await asyncio.sleep(0.1)
            t0 = time.monotonic()
            zustand = await am.auth_state(self._Req())
            widerruf = await am.llm_clients_revoke(self._Req("POST", {"confirm": True}, cid=cid))
            dauer = time.monotonic() - t0
            await asyncio.gather(*lang, return_exceptions=True)
            return zustand, widerruf["revoked"] == cid, dauer
        try:
            with mock.patch.object(srv, "read_text", langsam):
                (zustand, weg, dauer), pause = self._mit_takt(alles)
        finally:
            lp.STATE = alt
        self.assertTrue(zustand is not None and weg)
        self.assertLess(dauer, 0.4)
        self.assertLess(pause, 0.3)

    def test_gesamtfrist_und_wartende_anfragen(self):
        import threading
        import time
        srv, asyncio, gestartet = self.srv, self.asyncio, []
        weiter = threading.Event()

        @srv.offload("write", timeout=0.4)
        async def schreiben(n):
            gestartet.append(n)
            weiter.wait(5)
            return n

        async def alles():
            t0 = time.monotonic()
            r = await asyncio.gather(*[schreiben(i) for i in range(3)], return_exceptions=True)
            return r, time.monotonic() - t0
        try:
            (r, dauer), pause = self._mit_takt(alles)
        finally:
            weiter.set()
        self.assertEqual([e.status_code for e in r], [503] * 3)
        self.assertLess((dauer, pause)[0], 1.5)
        time.sleep(0.2)
        self.assertEqual(gestartet, [0])                        # Wartende beginnen nach ihrer Frist nie mehr

    def test_frist_gilt_fuer_jeden_aufruf_des_dateidienstes(self):
        import socket
        import threading
        import time
        import nuorb_hfs
        srv, asyncio = self.srv, self.asyncio
        pfad = str(self.T / "hfs-z9")
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        s.bind(pfad)
        s.listen(8)
        offen: list = []
        threading.Thread(target=lambda: [offen.append(s.accept()) for _ in range(3)], daemon=True).start()
        c = nuorb_hfs.Client(pfad)
        c.deadline = srv.REQUEST_DEADLINE
        fertig: list = []

        @srv.offload("read", timeout=0.5)
        async def lesen():
            t0 = time.monotonic()
            for fn in (lambda: c.call("stat", path="/opt/data/x"),):
                try:
                    fn()
                except OSError:
                    fertig.append(time.monotonic() - t0)
            try:                                                # auch über to_thread, und danach sofort
                await asyncio.to_thread(c.call, "hermes", timeout=90, args=["x"])
            except OSError:
                fertig.append(time.monotonic() - t0)

        async def alles():
            with self.assertRaises(self.am.HTTPException):
                await lesen()
        self._mit_takt(alles)
        time.sleep(0.5)
        self.assertEqual(len(fertig), 2)                        # der Thread ist nach der Frist wieder frei
        self.assertLess(max(fertig), 1.0)
        panel = type("Panel", (), {"HERMES_HOME": self.T / "h", "FILES": {}, "REQUEST_DEADLINE": srv.REQUEST_DEADLINE,
                                   "atomic_write": staticmethod(lambda *a: None)})
        alt = nuorb_hfs.HPath.client
        try:
            self.assertIs(nuorb_hfs.install(panel, pfad).deadline, srv.REQUEST_DEADLINE)
        finally:
            nuorb_hfs.HPath.client = alt

    def test_schreibende_wege_nie_gleichzeitig(self):
        import time
        srv, asyncio = self.srv, self.asyncio
        stand, laufend = {"n": 0}, [0, 0]

        @srv.offload("write")
        async def zaehlen():
            laufend[0] += 1
            laufend[1] = max(laufend)
            n = stand["n"]
            await asyncio.sleep(0.01)                           # zwischen Lesen und Schreiben wird gewartet
            time.sleep(0.005)
            stand["n"] = n + 1
            laufend[0] -= 1

        @srv.offload("write")
        async def aussen():                                     # verschachtelt: kein Selbstblockieren
            await zaehlen()

        async def alles():
            await asyncio.gather(*[f() for f in [zaehlen, aussen] * 10])
        self._mit_takt(alles)
        self.assertEqual((stand["n"], laufend[1]), (20, 1))

    def test_zusatzzeit_zum_zuruecknehmen(self):
        import time
        srv = self.srv
        reste: list = []

        @srv.offload("write", timeout=0.3)
        async def schreiben():
            time.sleep(0.4)
            reste.append(srv.REQUEST_DEADLINE.get() - time.monotonic())
            with srv.rollback_time():
                reste.append(srv.REQUEST_DEADLINE.get() - time.monotonic())
            reste.append(srv.REQUEST_DEADLINE.get() - time.monotonic())

        async def alles():
            with self.assertRaises(self.am.HTTPException):
                await schreiben()
        self._mit_takt(alles)
        time.sleep(0.4)
        self.assertEqual([r > 5 for r in reste], [False, True, False])
        for quelle in (SRC / "admin/server.py", APP / "admin_main.py"):
            self.assertIn("rollback_time():", quelle.read_text(encoding="utf-8"), quelle)

    def test_sprache_und_body_kommen_im_thread_an(self):
        from starlette.requests import Request
        srv, am = self.srv, self.am

        @srv.offload("read")
        async def lesen(request: Request):
            return await srv.body(request), am.jc.REQ_LANG.get()
        teile = [{"type": "http.request", "body": b'{"a":', "more_body": True},
                 {"type": "http.request", "body": b" 1}", "more_body": False}]

        async def receive():
            await self.asyncio.sleep(0.01)
            return teile.pop(0)

        async def alles():
            am.jc.REQ_LANG.set("en")
            return await lesen(Request({"type": "http", "method": "POST", "headers": []}, receive))
        self.assertEqual(self._mit_takt(alles)[0], ({"a": 1}, "en"))

    def test_hoechstens_500_skills_und_begrenztes_frontmatter(self):
        from unittest import mock
        srv = self.srv
        root = srv.HERMES_HOME / "skills"
        for i in range(12):
            (root / "kat" / f"s{i:02}").mkdir(parents=True, exist_ok=True)
            (root / "kat" / f"s{i:02}" / "SKILL.md").write_text(f"---\nname: s{i}\n---\n")
        with mock.patch.object(srv, "SKILLS_MAX", 5):
            d = self.asyncio.run(srv.skills_list())
            self.assertEqual((len(d["items"]), d["truncated"]), (5, True))
        d = self.asyncio.run(srv.skills_list())
        self.assertEqual((len(d["items"]), d["truncated"]), (12, False))
        a = "a0: &a0 [x,x,x,x,x,x,x,x,x,x]\n"
        for i in range(1, 5):                                   # 100000 Werte: ohne Grenze noch harmlos
            a += f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 10) + "]\n"
        self.assertEqual(srv.parse_frontmatter(f"---\n{a}description: *a4\n---\n"), {})
        self.assertEqual(srv.parse_frontmatter("---\nx: " + "y" * 70_000 + "\n---\n"), {})
        self.assertEqual(srv.parse_frontmatter("---\nname: gut\n---\n"), {"name": "gut"})
        import shutil
        shutil.rmtree(root)

    def test_betroffene_wege_sind_ausgelagert(self):
        lesen = ("config_get status models providers_get brain_get internal_brain_get persona_get memory_get ui_settings_get "
                 "skills_list skill_content approvals_get smarthome_get mcp_get env_get services logs jobs_list "
                 "sessions_list").split()
        lang = ("llm_test llm_tools ollama_test models_check models_unload providers_models jobs_create jobs_action tts_test "
                "skills_probe smarthome_test export doctor").split()
        schreiben = ("change_apply backups_restore config_set_ep config_multi models_save providers_key providers_endpoint "
                     "providers_routing brain_save internal_brain_set brain_projekt persona_save memory_save ui_settings_save "
                     "internal_ui_set skills_toggle skills_save skills_delete approvals_save smarthome_access smarthome_toggle "
                     "mcp_save env_save").split()
        for art, namen in (("read", lesen), ("slow", lang), ("write", schreiben)):
            for n in namen:
                with self.subTest(weg=n):
                    self.assertEqual(getattr(getattr(self.srv, n), "offloaded", None), art)
        for art, namen in (("read", "setup_get mcp_get_plus internal_ui_context"),
                           ("slow", "setup_ollama_probe llm_routing_set llm_targets_get llm_targets_set"),
                           ("write", "setup_apply setup_language internal_assistant api_assistant tools_api tools_rules "
                                     "change_apply")):
            for n in namen.split():
                with self.subTest(weg=n):
                    self.assertEqual(getattr(getattr(self.am, n), "offloaded", None), art)
                    wege = [r.endpoint for r in self.am.app.routes if getattr(r, "name", "") == n]
                    self.assertTrue(wege and all(getattr(w, "offloaded", None) == art for w in wege))
        for modul, n in ((self.srv, "auth_login"), (self.srv, "auth_logout_all"), (self.am, "auth_state"),
                         (self.am, "llm_clients_revoke"), (self.am, "llm_roles_set"), (self.am, "llm_targets_remove"),
                         (self.am, "llm_lock_repair"), (self.am, "pairing_revoke")):
            with self.subTest(weg=n):                           # Anmeldung, Healthcheck und Entzug nie in diesen Pools
                self.assertIsNone(getattr(getattr(modul, n), "offloaded", None))

    def test_verschachtelte_yaml_aliase_begrenzt(self):
        """Review 3b X5: auch das Panel vervielfacht Aliase aus config.yaml nicht unbegrenzt."""
        a = ["x"] * 10
        for _ in range(5):                     # 1 Mio. Knoten: auch ohne Grenze noch harmlos für die Testmaschine
            a = [a] * 10
        with self.assertRaises(self.am.HTTPException) as cm:
            self.srv.to_plain({"providers": a})
        self.assertEqual(cm.exception.status_code, 409)
        kreis: dict = {}
        kreis["a"] = kreis
        with self.assertRaises(self.am.HTTPException):
            self.srv.to_plain(kreis)
        self.assertEqual(self.srv.to_plain({1: [{"a": 2}], "b": None}), {"1": [{"a": 2}], "b": None})

    def test_guard_state(self):
        mark = self.T / "blocked"
        self.os.environ["NUORB_GUARD_MARK"] = str(mark)
        try:
            self.assertEqual(self.am.guard_state(), {"blocked": False, "reason": ""})
            mark.write_text("plugin folder x shadows NuOrb's bundled nuorb-guard plugin\n")
            g = self.am.guard_state()
            self.assertTrue(g["blocked"])
            self.assertIn("shadows", g["reason"])
            mark.write_text("x" * 5000)
            self.assertEqual(len(self.am.guard_state()["reason"]), 1000)
            mark.unlink()
            ziel = self.T / "fremd"
            ziel.write_text("geheim")
            mark.symlink_to(ziel)   # Symlink von hermes: nicht folgen
            self.assertEqual(self.am.guard_state(), {"blocked": False, "reason": ""})
            mark.unlink()
            self.os.mkfifo(mark)    # FIFO: kein Hängen
            self.assertFalse(self.am.guard_state()["blocked"])
        finally:
            self.os.environ.pop("NUORB_GUARD_MARK", None)

    def test_api_mcp_zeigt_freigabe(self):
        am, jc = self.am, self.am.jc
        cfg = self.srv.FILES["config"][0]
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("mcp_servers:\n  fremd:\n    command: /bin/echo\n    args: [a]\n"
                       "  frei:\n    command: /bin/echo\n    args: [b]\n"
                       "  entfernt:\n    url: http://192.168.1.50:8123/mcp\n")
        allow = self.T / "mcp-allow.json"
        jc.MCP_ALLOW = allow
        jc.approve_mcp({"frei": {"command": "/bin/echo", "args": ["b"]}}, path=allow)
        os_chmod = self.os.chmod
        os_chmod(allow, 0o644)
        res = self.asyncio.run(am.mcp_get_plus(None))
        by = {i["name"]: i for i in res["items"]}
        self.assertEqual(by["frei"]["approval"], "approved")
        self.assertEqual(by["fremd"]["approval"], "not_approved")
        self.assertIsNone(by["entfernt"]["approval"])
        self.assertEqual(res["mode"], "narrow")

    def test_tools_get_enthaelt_guard(self):
        mark = self.T / "blocked2"
        self.os.environ["NUORB_GUARD_MARK"] = str(mark)
        try:
            mark.write_text("mcp_servers.x starts a local command")
            class R:
                method = "GET"
            d = self.asyncio.run(self.am.tools_api(R()))
            self.assertTrue(d["guard"]["blocked"])
            self.assertIn("mcp_servers.x", d["guard"]["reason"])
        finally:
            self.os.environ.pop("NUORB_GUARD_MARK", None)

    # ---------------------------------------------------------------- PK6: /api/projects/* (nur im Image vollständig)
    def _projekte(self):
        """Eigenes Register im Temp-Ordner (jc.J gibt es hier nicht), Sandbox nicht eingehängt."""
        import base64
        pj = self.am.nuorb_projects
        d = self.T / f"proj{len(list(self.T.iterdir()))}"
        (d / "state").mkdir(parents=True, mode=0o700)
        (d / "ws").mkdir()
        self.am._projects_reg = pj.Registry(d / "state", local_root=str(d / "ws"), sandbox_root="")
        ed = base64.b64encode(b"\0\0\0\x0bssh-ed25519" + b"\0\0\0\x20" + bytes(range(32))).decode()
        return pj, d, f"ssh-ed25519 {ed}"

    class _Req:
        def __init__(self, method="GET", body=None, **params):
            self.method, self._body, self.path_params = method, body, params
            self.client = type("C", (), {"host": "192.168.1.50"})()
            self.cookies: dict = {}
            self.headers: dict = {}

        async def json(self):
            return self._body

    def _ruf(self, fn, method="GET", body=None, **params):
        return self.asyncio.run(fn(self._Req(method, body, **params)))

    def _fehler(self, fn, code, method="POST", body=None, **params):
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as cm:
            self._ruf(fn, method, body, **params)
        self.assertEqual(cm.exception.status_code, code)
        return cm.exception.detail

    def test_projekte_routen_registriert(self):
        want = {("/api/projects", "GET"), ("/api/projects/create", "POST"), ("/api/projects/remotes/preview", "POST"),
                ("/api/projects/remotes/add", "POST"), ("/api/projects/remotes/{rid}/remove", "POST"),
                ("/api/projects/{pid}", "GET"), ("/api/projects/{pid}/{op}", "POST")}
        have = [(r.path, m) for r in self.am.app.routes if getattr(r, "path", "").startswith("/api/projects")
                for m in (getattr(r, "methods", None) or ())]
        self.assertTrue(want <= set(have), set(have))
        pfade = [r.path for r in self.am.app.routes if getattr(r, "path", "").startswith("/api/projects")]
        self.assertLess(pfade.index("/api/projects/remotes/add"), pfade.index("/api/projects/{pid}/{op}"))
        self.assertIn("projekte", self.am.PARTS)

    def test_projekte_ablauf(self):
        am = self.am
        pj, d, key = self._projekte()
        o = self._ruf(am.projects_overview)
        self.assertEqual((o["projects"], o["default_kind"]), ([], "sandbox"))
        p = self._ruf(am.projects_create, "POST", {"name": "App", "kind": "local", "path": "app"})["project"]
        self.assertTrue((d / "ws" / "app").is_dir())
        self.assertIn("Komponente", self._fehler(am.projects_create, 400,
                                                 body={"name": "X", "kind": "local", "path": "../x"}))
        self.assertEqual(self._ruf(am.projects_get, pid=p["id"])["project"]["verified"], True)
        self._fehler(am.projects_op, 404, body={}, pid=p["id"], op="delete")
        for op in ("remove", "rebind"):
            self._fehler(am.projects_op, 400, body={}, pid=p["id"], op=op)          # ohne confirm
        self._ruf(am.projects_op, "POST", {"name": "App 2"}, pid=p["id"], op="rename")
        r = self._ruf(am.projects_op, "POST", {"confirm": True}, pid=p["id"], op="remove")
        self.assertTrue(r["files_kept"])
        self.assertTrue((d / "ws" / "app").is_dir())                                   # nichts gelöscht
        audit = (self.srv.DATA / "audit.log").read_text()
        self.assertIn("Project remove", audit)

    def test_projekte_remote_zweistufig(self):
        am = self.am
        pj, d, key = self._projekte()
        b = {"name": "NAS", "host": "192.168.1.50", "user": "dev", "root": "/srv", "host_key": key}
        fp = self._ruf(am.projects_remote_preview, "POST", dict(b))["preview"]["fingerprint"]
        self.assertEqual(self._ruf(am.projects_overview)["remotes"], [])
        self._fehler(am.projects_remote_add, 400, body=dict(b))
        self._fehler(am.projects_remote_add, 400, body=dict(b, confirm_fingerprint="SHA256:x"))
        w = self._ruf(am.projects_remote_add, "POST", dict(b, confirm_fingerprint=fp))["remote"]
        self._fehler(am.projects_remote_add, 400, body=dict(b, host_key=""))
        self._fehler(am.projects_remote_remove, 400, body={}, rid=w["id"])
        self._ruf(am.projects_remote_remove, "POST", {"confirm": True}, rid=w["id"])

    def test_projekte_register_manipuliert_409(self):
        am = self.am
        pj, d, _ = self._projekte()
        self._ruf(am.projects_create, "POST", {"name": "A", "kind": "local", "path": "a"})
        f = d / "state" / "projects" / "registry.json"
        f.write_text('{"schema": 99, "workspaces": {}, "projects": {}}')
        vorher = f.read_text()
        self._fehler(am.projects_overview, 409, method="GET")
        self._fehler(am.projects_create, 409, body={"name": "B", "kind": "local", "path": "b"})
        self.assertEqual(f.read_text(), vorher)
        self.assertFalse((d / "ws" / "b").exists())

    # ---------------------------------------------------------------- LLM-Proxy: /api/llm-clients (nur im Image vollständig)
    def test_ki_zugaenge_routen(self):
        am = self.am
        lp = am.nuorb_llmproxy
        st = self.T / f"llmproxy{len(list(self.T.iterdir()))}"
        alt = lp.STATE
        lp.STATE = str(st)
        lp.init_gate(lp.STATE)
        try:
            have ={(r.path, m) for r in am.app.routes if getattr(r, "path", "").startswith("/api/llm-clients")
                    for m in (getattr(r, "methods", None) or ())}
            self.assertTrue({("/api/llm-clients", "GET"), ("/api/llm-clients/create", "POST"),
                             ("/api/llm-clients/{cid}/revoke", "POST")} <= have, have)
            self.assertIn("ki-zugaenge", am.PARTS)
            o = self._ruf(am.llm_clients_get)
            self.assertEqual(o["clients"], [])
            self._fehler(am.llm_clients_create, 400, body={"name": "x", "roles": ["coding"], "allow_cloud": True})
            r = self._ruf(am.llm_clients_create, "POST", {"name": "coding", "roles": ["coding"]})
            self.assertTrue(r["token"])
            o = self._ruf(am.llm_clients_get)
            self.assertNotIn(r["token"], str(o))
            self._fehler(am.llm_clients_revoke, 400, body={}, cid=r["id"])
            self._ruf(am.llm_clients_revoke, "POST", {"confirm": True}, cid=r["id"])
            self.assertEqual(self._ruf(am.llm_clients_get)["clients"], [])
            audit = (self.srv.DATA / "audit.log").read_text()
            self.assertIn("LLM client created", audit)
            self.assertNotIn(r["token"], audit)
            # Routing je Rolle (M13-01): lesen, setzen (Ziele gegen die Anbieter des Panels), Cloud nur bestätigt
            self.assertTrue({("/api/llm-clients/routing", "GET"), ("/api/llm-clients/routing", "POST")} <= have, have)
            self.assertEqual(self._ruf(am.llm_routing_get)["routes"]["roles"], {})
            alt_tg = am.adm.prov_targets
            am.adm.prov_targets = lambda cfg=None: lp.providers_module().targets(
                {"pc-ollama": {"api": "http://192.168.1.50:11434/v1"}}, "pc-ollama")
            try:
                cloud = {"routes": {"roles": {"coding": {"primary": {"target": "openai", "model": "m"},
                                                         "fallback": [{"target": "local", "model": "l"}],
                                                         "allow_cloud": True}}}}
                self._fehler(am.llm_routing_set, 400, body=cloud)
                self._fehler(am.llm_routing_set, 400, body={"routes": {"roles": {"coding": {
                    "primary": {"target": "ep:weg", "model": "m"}}}}})
                voll = {**cloud, "confirm_cloud": True, "rev": self._ruf(am.llm_routing_get)["rev"]}
                self._fehler(am.llm_routing_set, 409, body={**voll, "rev": "alt"})
                antwort = self._ruf(am.llm_routing_set, "POST", dict(voll))       # Review 3d Z8: jede Lockerung nennen
                liste = json.loads(antwort.body)["loosens"]
                self.assertEqual((antwort.status_code, liste), (409, ["coding:allow_cloud", "coding:fallback",
                                                                      "coding:primary"]))
                r = self._ruf(am.llm_routing_set, "POST", {**voll, "confirm_loosen": liste})
                self.assertEqual((r["cloud_roles"], r["cloud_targets"]), (["coding"], ["openai"]))
            finally:
                am.adm.prov_targets = alt_tg
            self.assertIn("LLM proxy routing saved", (self.srv.DATA / "audit.log").read_text())
        finally:
            lp.STATE = alt

    def test_ki_zugaenge_zieladressen(self):
        """Review W1: Zieladresse im Panel bestätigen und zurücknehmen, beides mit Audit-Eintrag."""
        am = self.am
        lp = am.nuorb_llmproxy
        have = {(r.path, m) for r in am.app.routes if getattr(r, "path", "").startswith("/api/llm-clients")
                for m in (getattr(r, "methods", None) or ())}
        self.assertTrue({("/api/llm-clients/targets", "GET"), ("/api/llm-clients/targets", "POST"),
                         ("/api/llm-clients/targets/{tid}/remove", "POST")} <= have, have)
        url = "http://192.168.1.50:11434/v1"
        alt = lp.STATE, lp.own_ip, am.adm.prov_targets
        alt_res, lp.default_resolver = lp.default_resolver, lambda: lp.Resolver(*[str(self.T / "leer/x")] * 3)
        lp.STATE = str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        res = self._resolver("pc-ollama", url)
        lp.default_resolver = lambda: res
        lp.own_ip = lambda ip: False
        am.adm.prov_targets = lambda cfg=None: lp.providers_module().targets({"pc-ollama": {"api": url}}, "pc-ollama")
        try:
            self.assertEqual([(t["id"], t["state"]) for t in self._ruf(am.llm_targets_get)["targets"]],
                             [("local", "missing")])
            self._fehler(am.llm_targets_set, 400, body={"target": "local", "url": url})
            self._fehler(am.llm_targets_set, 400, body={"target": "local", "url": "http://172.16.0.51/v1", "confirm": True,
                                                        "check": "x"})
            self.assertNotIn("LLM proxy target confirmed: local", (self.srv.DATA / "audit.log").read_text())
            check = self._ruf(am.llm_targets_get)["targets"][0]["check"]
            self._ruf(am.llm_targets_set, "POST", {"target": "local", "url": url, "confirm": True, "check": check})
            self.assertEqual(self._ruf(am.llm_targets_get)["targets"][0]["state"], "ok")
            self._fehler(am.llm_targets_remove, 400, body={}, tid="local")
            self._ruf(am.llm_targets_remove, "POST", {"confirm": True}, tid="local")
            audit = (self.srv.DATA / "audit.log").read_text()
            self.assertIn(f"LLM proxy target confirmed: local {url}", audit)
            self.assertIn("LLM proxy target confirmation removed: local", audit)
        finally:
            lp.STATE, lp.own_ip, am.adm.prov_targets = alt
            lp.default_resolver = alt_res


if __name__ == "__main__":
    unittest.main()
