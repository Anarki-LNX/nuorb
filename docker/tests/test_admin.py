"""Unit-Tests für das Admin-Panel (docker/src/admin/server.py): Einrichtung, Anmeldung, Sperre, CSRF, Cookies,
Vorschau mit Sicherung und Rückgängig, Pfadprüfungen, Schwärzung."""
from __future__ import annotations

import json
import stat
import unittest

from fastapi.testclient import TestClient

from _lade import APP, SRC, lade, temp_ordner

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


class PanelLaufzeit(unittest.TestCase):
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
        try:
            have = {(r.path, m) for r in am.app.routes if getattr(r, "path", "").startswith("/api/llm-clients")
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
                r = self._ruf(am.llm_routing_set, "POST", {**cloud, "confirm_cloud": True})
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
        lp.STATE = str(self.T / f"llmproxy{len(list(self.T.iterdir()))}")
        lp.own_ip = lambda ip: False
        am.adm.prov_targets = lambda cfg=None: lp.providers_module().targets({"pc-ollama": {"api": url}}, "pc-ollama")
        try:
            self.assertEqual([(t["id"], t["state"]) for t in self._ruf(am.llm_targets_get)["targets"]],
                             [("local", "missing")])
            self._fehler(am.llm_targets_set, 400, body={"target": "local", "url": url})
            self._fehler(am.llm_targets_set, 400, body={"target": "local", "url": "http://172.16.0.51/v1", "confirm": True})
            self.assertNotIn("LLM proxy target confirmed", (self.srv.DATA / "audit.log").read_text())
            self._ruf(am.llm_targets_set, "POST", {"target": "local", "url": url, "confirm": True})
            self.assertEqual(self._ruf(am.llm_targets_get)["targets"][0]["state"], "ok")
            self._fehler(am.llm_targets_remove, 400, body={}, tid="local")
            self._ruf(am.llm_targets_remove, "POST", {"confirm": True}, tid="local")
            audit = (self.srv.DATA / "audit.log").read_text()
            self.assertIn(f"LLM proxy target confirmed: local {url}", audit)
            self.assertIn("LLM proxy target confirmation removed: local", audit)
        finally:
            lp.STATE, lp.own_ip, am.adm.prov_targets = alt


if __name__ == "__main__":
    unittest.main()
