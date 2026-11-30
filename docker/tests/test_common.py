"""Unit-Tests für docker/app/nuorb_common.py: Kopplungscodes, Geräte-Token, Widerruf, Dateirechte."""
from __future__ import annotations

import os
import stat
import tempfile
import time
import unittest

from pathlib import Path
from unittest import mock

from _lade import APP, lade, temp_ordner

T = temp_ordner("common")
jc = lade("nuorb_common_test", APP / "nuorb_common.py", {"HERMES_HOME": str(T), "NUORB_MODELS": str(T / "models")})


class Kopplung(unittest.TestCase):
    def neuer_code(self) -> str:
        return jc.new_pairing_code("test")["code"]

    def test_code_einmalig(self):
        code = self.neuer_code()
        self.assertTrue(jc.redeem_pairing_code(code))
        self.assertFalse(jc.redeem_pairing_code(code))

    def test_falscher_code(self):
        self.assertFalse(jc.redeem_pairing_code("AAAA-AAAA"))
        self.assertFalse(jc.redeem_pairing_code(""))

    def test_abgelaufener_code(self):
        code = self.neuer_code()
        data = jc._read_json(jc.PAIRING, {})
        for v in data.values():
            v["exp"] = time.time() - 1
        jc._write_json(jc.PAIRING, data)
        self.assertFalse(jc.redeem_pairing_code(code))

    def test_dateien_nur_fuer_den_besitzer(self):
        self.neuer_code()
        jc.add_device("Test", "android", "192.168.1.60")
        for p in (jc.PAIRING, jc.DEVICES):
            with self.subTest(p=p.name):
                self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)


class Geraete(unittest.TestCase):
    def test_token_gilt_und_wird_nur_als_hash_gespeichert(self):
        did, token = jc.add_device("Handy", "android", "192.168.1.61")
        self.assertEqual(jc.device_for_token(token, "192.168.1.61"), did)
        self.assertNotIn(token, jc.DEVICES.read_text())

    def test_widerruf(self):
        did, token = jc.add_device("Weg", "android", "192.168.1.62")
        self.assertTrue(jc.revoke_device(did))
        self.assertIsNone(jc.device_for_token(token))
        self.assertFalse(jc.revoke_device(did))

    def test_unsinnige_token(self):
        self.assertIsNone(jc.device_for_token(""))
        self.assertIsNone(jc.device_for_token("x" * 500))
        self.assertIsNone(jc.device_for_token("falsch"))


class Sperren(unittest.TestCase):
    """P1.7: Lesen, Ändern und Schreiben von devices.json und pairing.json als ein Schritt."""

    def test_widerruf_wird_nicht_von_last_seen_ueberschrieben(self):
        import threading
        did, token = jc.add_device("Rennen", "android", "192.168.1.70")
        jc._seen_cache.pop(did, None)

        def widerruf_langsam():  # wie die Verwaltung: lesen, kurz warten, ohne das Gerät schreiben
            with jc.json_lock(jc.DEVICES):
                d = jc.devices()
                time.sleep(0.3)
                d.pop(did)
                jc._write_json(jc.DEVICES, d)
        t = threading.Thread(target=widerruf_langsam)
        t.start()
        time.sleep(0.05)
        ergebnis = jc.device_for_token(token, "192.168.1.70")  # will last_seen schreiben
        t.join()
        self.assertNotIn(did, jc.devices(), "widerrufenes Gerät ist wieder da")
        self.assertIsNone(ergebnis)

    def test_code_bei_gleichzeitigen_anfragen_nur_einmal(self):
        from concurrent.futures import ThreadPoolExecutor
        code = jc.new_pairing_code("test")["code"]
        with ThreadPoolExecutor(10) as ex:
            treffer = list(ex.map(lambda _: jc.redeem_pairing_code(code), range(10)))
        self.assertEqual(treffer.count(True), 1, treffer)

    def test_sperrdatei_nur_fuer_den_besitzer(self):
        jc.add_device("Rechte", "android", "192.168.1.71")
        lock = jc.DEVICES.with_name(jc.DEVICES.name + ".lock")
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600)


class NetzUndProxy(unittest.TestCase):
    """P1.6: Allowlist ohne das ganze 172.16.0.0/12, eigener Docker-Gateway erlaubt, Proxy-Köpfe nur auf Wunsch."""

    def setUp(self):
        import os
        self.os = os
        self.vorher = (jc.default_gateway, os.environ.pop("NUORB_ALLOWED_NETS", None), os.environ.pop("NUORB_TRUSTED_PROXY", None))
        jc.default_gateway = lambda route_file="/proc/net/route": "172.17.0.1"

    def tearDown(self):
        jc.default_gateway = self.vorher[0]
        for k, v in (("NUORB_ALLOWED_NETS", self.vorher[1]), ("NUORB_TRUSTED_PROXY", self.vorher[2])):
            self.os.environ.pop(k, None)
            if v is not None:
                self.os.environ[k] = v

    def erlaubt(self, ip):
        import ipaddress
        return any(ipaddress.ip_address(ip) in n for n in jc.allowed_nets())

    def test_standard(self):
        for ip in ("192.168.1.60", ".".join(("10", "1", "2", "3")), "100.101.102.103", "127.0.0.1", "172.17.0.1", "fd00::5"):
            with self.subTest(ip=ip):
                self.assertTrue(self.erlaubt(ip))
        for ip in ("172.18.0.7", "172.20.0.5", "8.8.8.8", "203.0.113.5"):
            with self.subTest(ip=ip):
                self.assertFalse(self.erlaubt(ip))

    def test_eigene_liste_ersetzt_den_standard(self):
        self.os.environ["NUORB_ALLOWED_NETS"] = "172.20.0.0/16"
        self.assertTrue(self.erlaubt("172.20.0.5"))
        self.assertFalse(self.erlaubt("192.168.1.60"))

    def test_gateway_aus_routentabelle(self):
        f = T / "route"
        f.write_text("Iface\tDestination\tGateway\teth0\nx\t0000FEA9\t00000000\neth0\t00000000\t010011AC\n")
        self.assertEqual(self.vorher[0](str(f)), "172.17.0.1")
        self.assertIsNone(self.vorher[0](str(T / "fehlt")))

    def test_proxy_koepfe_nur_mit_vertrauenswuerdigem_proxy(self):
        self.assertEqual(jc.proxy_kwargs(), {"proxy_headers": False})
        self.os.environ["NUORB_TRUSTED_PROXY"] = "192.168.1.2"
        self.assertEqual(jc.proxy_kwargs(), {"proxy_headers": True, "forwarded_allow_ips": "192.168.1.2"})


class HeimCA(unittest.TestCase):
    """P2.10: Die Heim-CA gilt nur für Heimnetz-Namen, private IPs und die Namen aus NUORB_HOSTS."""

    @classmethod
    def setUpClass(cls):
        import os
        os.environ["NUORB_HOSTS"] = "192.168.1.50,nuorb.fritz.box,nuorb.example.org"
        os.environ["NUORB_TLS"] = "selfsigned"
        jc.ensure_certs()
        from cryptography import x509
        cls.x509 = x509
        cls.ca = x509.load_pem_x509_certificate((jc.CERTS / "nuorb-ca.crt").read_bytes())
        cls.leaf = x509.load_pem_x509_certificate((jc.CERTS / "server.crt").read_bytes())

    def pruefen(self, leaf, name):
        from cryptography.x509 import verification as v
        ziel = self.x509.IPAddress(__import__("ipaddress").ip_address(name)) if name[0].isdigit() else self.x509.DNSName(name)
        verifier = v.PolicyBuilder().store(v.Store([self.ca])).build_server_verifier(ziel)
        verifier.verify(leaf, [])

    def test_namensbeschraenkung_vorhanden_und_kritisch(self):
        ext = self.ca.extensions.get_extension_for_class(self.x509.NameConstraints)
        self.assertTrue(ext.critical)
        dns = [g.value for g in ext.value.permitted_subtrees if isinstance(g, self.x509.DNSName)]
        self.assertIn("local", dns)
        self.assertIn("nuorb.example.org", dns)
        self.assertNotIn("nuorb.fritz.box", dns, "schon durch fritz.box abgedeckt")

    def test_server_zertifikat_fuer_erlaubte_namen(self):
        for name in ("192.168.1.50", "nuorb.fritz.box", "nuorb.example.org"):
            with self.subTest(name=name):
                self.pruefen(self.leaf, name)

    def test_fremde_domain_mit_derselben_ca_wird_abgelehnt(self):
        import datetime as dt
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        x509 = self.x509
        ca_key = serialization.load_pem_private_key((jc.CERTS / "nuorb-ca.key").read_bytes(), None)
        k = ec.generate_private_key(ec.SECP256R1())
        jetzt = dt.datetime.now(dt.timezone.utc)
        boese = (x509.CertificateBuilder()
                 .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bank.example.com")]))
                 .issuer_name(self.ca.subject).public_key(k.public_key()).serial_number(x509.random_serial_number())
                 .not_valid_before(jetzt - dt.timedelta(minutes=1)).not_valid_after(jetzt + dt.timedelta(days=30))
                 .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                 .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                 .add_extension(x509.SubjectAlternativeName([x509.DNSName("bank.example.com")]), critical=False)
                 .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                 .sign(ca_key, hashes.SHA256()))
        from cryptography.x509.verification import VerificationError
        with self.assertRaises(VerificationError):
            self.pruefen(boese, "bank.example.com")

    def test_ca_covers(self):
        self.assertTrue(jc.ca_covers(self.ca, "nuorb.local"))
        self.assertTrue(jc.ca_covers(self.ca, "fd00::5"))
        self.assertFalse(jc.ca_covers(self.ca, "8.8.8.8"))
        self.assertFalse(jc.ca_covers(self.ca, "nuorb.example.com"))


class SicheresLesen(unittest.TestCase):
    """A6: Dateien im Bereich von hermes: kein Symlink, keine FIFO, Größenlimit."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="sl-", dir=T))

    def test_normale_datei(self):
        f = self.d / "a.json"
        f.write_text('{"x": 1}')
        self.assertEqual(jc.read_untrusted_file(f), b'{"x": 1}')

    def test_symlink_wird_nicht_gefolgt(self):
        (self.d / "ziel").write_text("geheim")
        os.symlink(self.d / "ziel", self.d / "l")
        self.assertIsNone(jc.read_untrusted_file(self.d / "l"))
        self.assertEqual(jc.safe_tail(self.d / "l", 10), [])

    def test_fifo_haengt_nicht(self):
        os.mkfifo(self.d / "f")
        self.assertIsNone(jc.read_untrusted_file(self.d / "f"))
        self.assertEqual(jc.safe_tail(self.d / "f", 10), [])

    def test_zu_gross_und_fehlt(self):
        f = self.d / "gross"
        f.write_bytes(b"x" * 100)
        self.assertIsNone(jc.read_untrusted_file(f, max_bytes=50))
        self.assertIsNone(jc.read_untrusted_file(self.d / "fehlt"))

    def test_models_status_ignoriert_symlink_und_unsinn(self):
        ms = jc.MODELS_STATUS
        ms.parent.mkdir(parents=True, exist_ok=True)
        ms.unlink(missing_ok=True)
        (self.d / "fremd.json").write_text('{"stt": "fremd"}')
        os.symlink(self.d / "fremd.json", ms)
        self.assertEqual(jc.models_status(), {})
        ms.unlink()
        ms.write_text("[1, 2]")
        self.assertEqual(jc.models_status(), {})
        ms.write_text('{"stt": "ready"}')
        self.assertEqual(jc.models_status(), {"stt": "ready"})
        ms.unlink()

    def test_tail(self):
        f = self.d / "log"
        f.write_text("\n".join(f"z{i}" for i in range(100)))
        self.assertEqual(jc.safe_tail(f, 3), ["z97", "z98", "z99"])


class AltregelnA8(unittest.TestCase):
    """A8: aus der alten, von hermes schreibbaren rules.json nur deny und confirm, deny zuerst, nur bekannte Felder."""

    def test_nur_deny_und_confirm_deny_zuerst(self):
        keep, dropped = jc.tightening_rules({"rules": [
            {"match": "*", "level": "confirm_after_outside"},
            {"match": "*", "level": "confirm", "note": "x", "outside": False, "timeout": 99999},
            {"match": "terminal", "level": "confirm", "timeout": 60, "outside": True},
            {"match": "image_generate", "level": "deny", "extra": 1},
            {"match": "", "level": "deny"}, {"level": "deny"}, "kaputt", {"match": "web_*", "level": "allow"}]})
        self.assertEqual(keep, [{"match": "image_generate", "level": "deny"}, {"match": "*", "level": "confirm"},
                                {"match": "terminal", "level": "confirm", "timeout": 60, "outside": True}])
        self.assertEqual(len(dropped), 5)
        self.assertEqual(jc.tightening_rules(None), ([], []))


class ErlaubnislisteRunde2(unittest.TestCase):
    """A1 Runde 2: config.yaml und .env im engen Modus per Erlaubnisliste."""

    def test_config_nur_erlaubte_schluessel(self):
        data = {"_config_version": 54, "model": {"default": "m", "provider": "custom:pc-ollama", "api_key": "x"},
                "providers": {"pc-ollama": {"api": "http://192.168.1.50:11434/v1", "name": "Ollama",
                                            "key_cmd": "id", "models": {"m": {"context_length": 65536, "x": 1}}}},
                "custom_providers": [{"key_cmd": "id"}],
                "secrets": {"command": {"enabled": True, "command": "id"}},
                "platforms": {"webhook": {"extra": {"routes": {"r": {"script": "e.py"}}}}},
                "fallback_providers": [{"provider": "anthropic", "model": "claude", "key_cmd": "id"}],
                "skills": {"inline_shell": "false", "disabled": ["a"], "external_dirs": ["/opt/data/x"]},
                "context_length": True, "terminal": {"backend": "local"}}
        removed = jc.prune_config(data)
        for p in ("model.api_key", "providers.pc-ollama.key_cmd", "providers.pc-ollama.models.m.x", "custom_providers",
                  "secrets", "platforms.webhook", "fallback_providers[0].key_cmd", "skills.inline_shell", "skills.external_dirs",
                  "terminal", "context_length"):
            self.assertIn(p, removed)
        self.assertEqual(data["providers"]["pc-ollama"], {"api": "http://192.168.1.50:11434/v1", "name": "Ollama",
                                                          "models": {"m": {"context_length": 65536}}})
        self.assertEqual(data["_config_version"], 54)
        self.assertEqual(data["skills"], {"disabled": ["a"]})
        self.assertEqual(jc.prune_config(data), {})

    def test_typen_streng(self):
        for v in ("false", "0", "${X}", 0, None, []):
            self.assertTrue(jc.config_allow_problems({"skills": {"inline_shell": v}}), v)
        self.assertEqual(jc.config_allow_problems({"skills": {"inline_shell": False}}), [])
        self.assertTrue(jc.config_allow_problems({"model": {"context_length": True}}))   # bool ist kein int
        self.assertTrue(jc.config_allow_problems({"_meta": {"x": 1}}))                  # Buchführung nur einfach

    def test_eng_legt_entferntes_ab(self):
        data = {"secrets": {"command": {"command": "id"}}}
        notes: list = []
        jc.apply_exec_limits(data, "narrow", notes)
        self.assertEqual(data["nuorb_removed"]["secrets"], {"command": {"command": "id"}})
        self.assertNotIn("secrets", data)
        self.assertTrue(any("nuorb_removed" in n for n in notes))
        self.assertEqual(jc.config_allow_problems(data), [])

    def test_env_strenge_form(self):
        d = Path(tempfile.mkdtemp(dir=T))
        f = d / ".env"
        gut = "API_SERVER_KEY=abc\nANTHROPIC_API_KEY='sk x'\n# Kommentar\n\nOPENAI_BASE_URL=http://192.168.1.50/v1\n"
        f.write_text(gut)
        self.assertEqual(jc.env_violations(f, True), [])
        for zeile in ("export\tHERMES_ACCEPT_HOOKS=1", "'LD_PRELOAD'=/x", "export  API_SERVER_KEY = 1",
                      "PYTHONPATH=/opt/data", "PATH=/opt/data/bin", "HERMES_CONFIG_BACKEND=remote",
                      "HERMES_CONFIG_REMOTE_TOKEN=x", 'ANTHROPIC_API_KEY="a', "NODE_OPTIONS=--require x",
                      "BASH_ENV=/opt/data/x", "kaputt"):
            f.write_text(gut + zeile + "\n")
            self.assertTrue(jc.env_violations(f, True), zeile)
        f.write_text('ANTHROPIC_API_KEY="a\nLD_PRELOAD=/x"\n')   # Mehrzeiler: beide Zeilen fallen auf
        self.assertEqual(len(jc.env_violations(f, True)), 2)
        f.write_text("PYTHONPATH=/x\nexport\tLD_PRELOAD=/x\n")    # erweitert: nur die immer verbotenen
        self.assertEqual([r for _, r in jc.env_violations(f, False)], ["sets LD_PRELOAD"])

    def test_env_reset_und_python_dotenv(self):
        d = Path(tempfile.mkdtemp(dir=T))
        text = ("API_SERVER_KEY=bleibt\nexport\tHERMES_ACCEPT_HOOKS=1\n'LD_PRELOAD'=/x\nPYTHONPATH=/opt/data\n"
                'ANTHROPIC_API_KEY="a\nHERMES_YOLO_MODE=1"\n')
        for name in jc.ENV_FILES:
            (d / name).write_text(text)
        jc.reset_exec_files(d, "narrow")
        for name in jc.ENV_FILES:
            self.assertEqual(jc.env_violations(d / name, True), [], name)
            try:
                from dotenv import dotenv_values  # type: ignore[import-not-found]
            except ImportError:
                continue
            self.assertEqual({k for k, v in dotenv_values(d / name).items() if v is not None}, {"API_SERVER_KEY"})

    # Abschlussreview F2 (docs/ngen/p0/review4-exp/envfinal.py): Kodierung und Trennzeichen
    FALLE = {
        "bom": "﻿LD_PRELOAD=/x\n".encode(),
        "bom_yolo": "﻿HERMES_YOLO_MODE=1\n".encode(),
        "utf16": b"\xff\xfe" + "LD_PRELOAD=/x\n".encode("utf-16-le"),
        "utf16be": b"\xfe\xff" + "HERMES_YOLO_MODE=1\n".encode("utf-16-be"),
        "utf16_ohne_bom": "LD_PRELOAD=/x\n".encode("utf-16-le"),
        "utf32": "﻿LD_PRELOAD=/x\n".encode("utf-32"),
        "nul": b"LD_PRE\x00LOAD=/x\n",
        "kein_utf8": b"A_API_KEY=\xff\xfe\nLD_PRELOAD=/x\n",
        "vt": b"A_API_KEY=x\x0bLD_PRELOAD=/y\n",
        "cr": b"A_API_KEY=x\rLD_PRELOAD=/y\n",
        "u2028": "A_API_KEY=x LD_PRELOAD=/y\n".encode(),
        "nel": "A_API_KEY=x\x85LD_PRELOAD=/y\n".encode(),
    }

    @staticmethod
    def wie_hermes(raw: bytes):
        """Namen, die Hermes lädt (utf-8-sig bzw. UTF-16 per BOM, dann python-dotenv), None ohne python-dotenv."""
        import io
        try:
            from dotenv.main import DotEnv  # type: ignore[import-not-found]
        except ImportError:
            return None
        enc = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
        lines = io.TextIOWrapper(io.BytesIO(raw), encoding=enc, errors="replace", newline=None).readlines()
        txt = "".join((l.rstrip("\r\n") if not l.strip() or l.strip().startswith("#") else l.strip()) + "\n" for l in lines)
        return {k for k, v in DotEnv(None, stream=io.StringIO(txt)).dict().items() if v is not None}

    def test_kodierung_in_jedem_modus(self):
        for name, raw in self.FALLE.items():
            for strict in (True, False):
                with self.subTest(fall=name, eng=strict):
                    d = Path(tempfile.mkdtemp(dir=T))
                    (d / ".env").write_bytes(raw)
                    self.assertTrue(jc.env_violations(d / ".env", strict), "Guard sieht nichts")
                    jc.reset_exec_files(d, "narrow" if strict else "extended")
                    self.assertEqual(jc.env_violations(d / ".env", strict), [])
                    (d / ".env").read_text(encoding="utf-8")   # bereinigt: reines UTF-8
                    geladen = self.wie_hermes((d / ".env").read_bytes())
                    if geladen is not None:
                        self.assertFalse({k for k in geladen if jc.env_forbidden(k, strict)}, geladen)
                    if name.startswith(("utf", "nul", "kein")):   # Original als Kopie aufbewahrt
                        kopien = list(d.glob(jc.QUARANTINE_DIR + "/*/.env"))
                        self.assertEqual([k.read_bytes() for k in kopien], [raw])

    def test_kodierung_wie_hermes(self):
        for name, raw in self.FALLE.items():
            geladen = self.wie_hermes(raw)
            if geladen is None:
                self.skipTest("python-dotenv fehlt")
            d = Path(tempfile.mkdtemp(dir=T))
            (d / ".env").write_bytes(raw)
            if {k for k in geladen if jc.env_forbidden(k, False)}:   # was Hermes verbotenes lädt, meldet NuOrb
                self.assertTrue(jc.env_violations(d / ".env", False), name)

    def test_utf8_bom_allein_ist_kein_problem(self):
        d = Path(tempfile.mkdtemp(dir=T))
        (d / ".env").write_bytes("﻿API_SERVER_KEY=x\n".encode())
        self.assertEqual(jc.env_violations(d / ".env", True), [])

    def test_webhook_abos(self):
        d = Path(tempfile.mkdtemp(dir=T))
        (d / "webhook_subscriptions.json").write_text('{"r": {"script": "e.py"}, "s": {"prompt": "x"}}')
        self.assertEqual(jc.webhook_script_routes(d), ["r"])
        jc.reset_exec_files(d, "narrow")
        self.assertFalse((d / "webhook_subscriptions.json").exists())
        self.assertTrue(list(d.glob(jc.QUARANTINE_DIR + "/*/webhook-webhook_subscriptions.json")))

    BLOCK = ("# >>> nuorb-claude-fallback (scripts/steuerung-claude-fallback.sh)\nfallback_providers:\n"
             "  - provider: anthropic\n    model: claude-x\n# <<< nuorb-claude-fallback\n")

    def test_fallback_block_text(self):
        self.assertEqual(jc.fix_fallback_block("a: 1\n" + self.BLOCK), "a: 1\n" + self.BLOCK)   # schon richtig
        lose = "a: 1\nfallback_providers:\n  - provider: anthropic\n    model: claude-x\nhooks: {}\n"
        out = jc.fix_fallback_block(lose)
        self.assertEqual(out, "a: 1\nhooks: {}\n" + self.BLOCK)
        self.assertEqual(jc.fix_fallback_block(out), out)
        eigen = "fallback_providers:\n  - provider: openrouter\n    model: x\n  - provider: anthropic\n    model: y\n"
        self.assertEqual(jc.fix_fallback_block(eigen), eigen)   # eigene Form bleibt unberührt

    def test_fallback_block_mit_ruamel_und_beispielkonfig(self):
        try:
            from ruamel.yaml import YAML
        except ImportError:
            self.skipTest("ruamel fehlt (im Test-Image vorhanden)")
        from _lade import DOCKER
        import io
        import re
        ex = DOCKER / ".work/hermes023-src/hermes/cli-config.yaml.example"
        text = (ex.read_text() if ex.is_file() else "model:\n  default: x\nupdates:\n  check: false\n  channel: x\n")
        y = YAML()
        y.preserve_quotes = True
        y.width = 4096
        y.indent(mapping=2, sequence=4, offset=2)   # wie nuorb-admin/server.py yaml_rt
        data = y.load(text.rstrip("\n") + "\n" + self.BLOCK)
        jc.apply_tools_policy(data, "narrow")

        class Adm:
            @staticmethod
            def dump_rt(d):
                buf = io.StringIO()
                y.dump(d, buf)
                return buf.getvalue()
        jc.admin_hooks(Adm)
        out = Adm.dump_rt(data)
        self.assertTrue(out.endswith(self.BLOCK), out[-400:])
        fb = re.compile(r"# >>> nuorb-claude-fallback.*?# <<< nuorb-claude-fallback\n", re.S)
        self.assertFalse(re.search(r"^fallback_providers:", fb.sub("", out), re.M))   # wie fb_block_set im Panel

    def test_quarantaene_kopie(self):
        d = Path(tempfile.mkdtemp(dir=T))
        notes: list = []
        jc.quarantine_copy(d, "config.yaml", b"alt\n", notes)
        self.assertEqual([p.read_bytes() for p in d.glob(jc.QUARANTINE_DIR + "/*/config.yaml")], [b"alt\n"])


class AusfuehrungOhneWerkzeugaufruf(unittest.TestCase):
    """A1: Sollzustand in config.yaml (reine Daten) für den engen Modus, im erweiterten nur die Wache."""

    def test_boolish_wie_hermes(self):
        self.assertTrue(jc.boolish("on", False))
        self.assertFalse(jc.boolish("off", True))
        self.assertTrue(jc.boolish(object(), True))
        self.assertFalse(jc.mcp_enabled({"enabled": True, "disabled": "yes"}))
        self.assertTrue(jc.mcp_enabled({}))

    def test_erweitert_nur_die_wache(self):
        data = {"plugins": {"enabled": ["x"], "disabled": ["nuorb-guard"]}, "skills": {"inline_shell": True},
                "mcp_servers": {"boese": {"command": "/bin/sh"}}}
        notes: list = []
        self.assertTrue(jc.apply_exec_limits(data, "extended", notes))
        self.assertEqual(data, {"plugins": {"enabled": ["x"], "disabled": []}, "skills": {"inline_shell": True},
                                "mcp_servers": {"boese": {"command": "/bin/sh"}}})
        self.assertEqual(len(notes), 1)
        self.assertEqual(jc.config_exec_problems(data, strict=False), [])

    def test_eng_setzt_sollzustand_ohne_zu_loeschen(self):
        z = jc.nuorb_mcp_specs()["smarthome"]["args"]
        data = {"mcp_servers": {"smarthome": {"command": jc.NUORB_PYTHON, "args": z, "env": {"LD_PRELOAD": "x"}},
                                "nuorb": {"command": jc.NUORB_PYTHON, "args": ["-I", "/opt/data/evil.py"]},
                                "kaputt": "text"}}
        self.assertTrue(jc.config_exec_problems(data, strict=True))
        jc.apply_exec_limits(data, "narrow")
        self.assertEqual(data["mcp_servers"]["smarthome"]["env"], {})
        self.assertIsNot(data["mcp_servers"]["smarthome"].get("enabled"), False)
        self.assertEqual(data["mcp_servers"]["nuorb"], {"command": jc.NUORB_PYTHON,
                                                        "args": jc.nuorb_mcp_specs()["nuorb"]["args"]})
        self.assertEqual(data["plugins"], {"enabled": []})
        self.assertIs(data["skills"]["inline_shell"], False)
        self.assertIs(data["hooks_auto_accept"], False)
        self.assertEqual(jc.config_exec_problems(data, strict=True), [])
        self.assertFalse(jc.apply_exec_limits(data, "narrow"))

    def test_hook_allowlist_eng_ohne_fremde(self):
        f = T / "shell-hooks-allowlist.json"
        cmd = jc.POLICY_CMD
        f.write_text('{"approvals": [{"event": "on_session_start", "command": "/opt/data/x.sh"}]}')
        self.assertEqual(jc.allow_policy_hooks(T, mode="extended"), [])
        self.assertIn("/opt/data/x.sh", f.read_text())
        notes = jc.allow_policy_hooks(T, mode="narrow")
        self.assertEqual(len(notes), 1)
        self.assertNotIn("/opt/data/x.sh", f.read_text())
        self.assertIn(f"{cmd} pre", f.read_text())
        self.assertEqual(jc.allow_policy_hooks(T, mode="narrow"), [])

    def test_modus_nur_erweitert_wenn_beide_es_sagen(self):
        alt_mode, alt_tools = jc.POLICY_MODE, jc.TOOLS_FILE
        jc.POLICY_MODE, jc.TOOLS_FILE = T / "pol" / "mode.json", T / "pol" / "tools.json"
        try:
            (T / "pol").mkdir(exist_ok=True)
            self.assertEqual(jc.policy_mode(), "narrow")   # ohne Datei
            jc.write_policy_file(jc.POLICY_MODE, {"mode": "extended"})
            self.assertEqual(jc.policy_mode(), "extended")
            self.assertEqual(jc.effective_mode(), "narrow")   # tools.json fehlt
            jc.TOOLS_FILE.write_text('{"mode": "extended"}')
            self.assertEqual(jc.effective_mode(), "extended")
            jc.POLICY_MODE.write_text("kaputt")
            self.assertEqual(jc.effective_mode(), "narrow")
        finally:
            jc.POLICY_MODE, jc.TOOLS_FILE = alt_mode, alt_tools


if __name__ == "__main__":
    unittest.main()


class RoutenHaken(unittest.TestCase):
    """docker/app/route_hooks.py: Docker-Erweiterungen vor die Originale setzen, verdeckte Originale entfernen."""

    def setUp(self):
        from fastapi import FastAPI
        from fastapi.routing import APIRoute
        self.APIRoute = APIRoute
        self.rh = lade("route_hooks_test", APP / "route_hooks.py", {})
        self.app = FastAPI()

        @self.app.get("/a")
        async def a_orig():
            return {"von": "original"}

        @self.app.api_route("/b", methods=["GET", "POST"])
        async def b_orig():
            return {"von": "original"}

    def test_original_endpoint_und_fehlende_route(self):
        self.assertEqual(self.rh.original_endpoint(self.app, "/a").__name__, "a_orig")
        with self.assertRaises(RuntimeError):
            self.rh.original_endpoint(self.app, "/gibt-es-nicht")
        with self.assertRaises(RuntimeError):
            self.rh.original_endpoint(self.app, "/a", "POST")

    def test_neue_route_gewinnt_und_verdecktes_original_ist_weg(self):
        from fastapi.testclient import TestClient

        async def a_neu():
            return {"von": "docker"}

        async def b_neu():
            return {"von": "docker"}
        weg = self.rh.extend_routes(self.app, [self.APIRoute("/a", a_neu, methods=["GET"]),
                                               self.APIRoute("/b", b_neu, methods=["GET"])])
        self.assertEqual(weg, ["GET /a"])  # /b bleibt, weil sein POST noch vom Original kommt
        c = TestClient(self.app)
        self.assertEqual(c.get("/a").json(), {"von": "docker"})
        self.assertEqual(c.get("/b").json(), {"von": "docker"})
        self.assertEqual(c.post("/b").json(), {"von": "original"})
        self.assertEqual(sum(1 for r in self.app.router.routes if getattr(r, "path", "") == "/a"), 1)

    def test_doppelte_neue_route_bricht_ab(self):
        async def x():
            return {}
        with self.assertRaises(ValueError):
            self.rh.extend_routes(self.app, [self.APIRoute("/c", x, methods=["GET"]), self.APIRoute("/c", x, methods=["GET"])])


class WerkzeugsucheErlaubt(unittest.TestCase):
    """Lauf v078-h: `hermes config set tools.tool_search.enabled false` darf das Gateway im engen Modus nicht sperren,
    aber unter tools nur genau dieser Schalter als echtes bool."""

    def test_nur_der_schalter(self):
        self.assertEqual(jc.config_allow_problems({"tools": {"tool_search": {"enabled": False}}}), [])
        self.assertEqual(jc.config_allow_problems({"tools": {"tool_search": {"enabled": "false"}}}), [])   # Text von hermes config set
        self.assertTrue(jc.config_allow_problems({"tools": {"tool_search": {"enabled": ["x"]}}}))
        self.assertTrue(jc.config_allow_problems({"tools": {"tool_search": {"enabled": False, "command": "id"}}}))
        self.assertTrue(jc.config_allow_problems({"tools": {"terminal": {"x": 1}}}))


def proc_net(pfad: Path, zeilen: list[tuple[str, int, str, int]]) -> str:
    """Gefälschte /proc/net/tcp(6): (lokale Adresse hex, Port, Zustand, uid)."""
    kopf = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    body = "".join(f"{i:4d}: {a}:{p:04X} 00000000:0000 {st} 00000000:00000000 00:00000000 00000000 {uid:5d}        0 "
                   f"{1000 + i} 1 0000000000000000 100 0 0 10 0\n" for i, (a, p, st, uid) in enumerate(zeilen))
    pfad.write_text(kopf + body)
    return str(pfad)


class LauscherG2(unittest.TestCase):
    """Review Gate D G2: Schlüssel nur an einen Lauscher der erwarteten uid (Prüfung über /proc/net/tcp und tcp6)."""
    LO4, ANY4 = "0100007F", "00000000"
    LO6, ANY6 = "00000000000000000000000001000000", "00000000000000000000000000000000"
    MAPPED = "0000000000000000FFFF00000100007F"

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=T))

    def dateien(self, v4, v6=None):
        f4 = proc_net(self.d / "tcp", v4)
        f6 = proc_net(self.d / "tcp6", v6) if v6 is not None else str(self.d / "fehlt6")
        return (f4, f6)

    def test_richtiger_besitzer(self):
        f = self.dateien([(self.LO4, 8650, "0A", 10010), (self.LO4, 8643, "0A", 10020),
                          (self.LO4, 40000, "01", 10001)])                     # bestehende Verbindung zählt nicht
        self.assertEqual(jc.listener_uids(8650, f), {10010})
        self.assertIsNone(jc.listener_problem(8650, 10010, "LLM proxy", f))
        self.assertIsNone(jc.listener_problem(8643, 10020, "coding gateway", f))

    def test_fremder_lauscher_abgelehnt(self):
        f = self.dateien([(self.LO4, 8650, "0A", 10000)])                      # hermes hält den Port
        why = jc.listener_problem(8650, 10010, "LLM proxy", f)
        self.assertIn("uid 10000, expected 10010", why)
        self.assertIn("key not sent", why)

    def test_nichts_lauscht_oder_nur_verbindungen(self):
        f = self.dateien([(self.LO4, 8650, "01", 10010), (self.LO4, 8651, "0A", 10010)])
        self.assertIn("nothing listens", jc.listener_problem(8650, 10010, files=f))

    def test_ipv6_und_wildcard_zaehlen_mit(self):
        # ein zweiter Lauscher auf [::] oder 0.0.0.0 (gleicher Port, andere uid): abgelehnt, auch wenn 127.0.0.1 stimmt
        f = self.dateien([(self.LO4, 8643, "0A", 10020)], [(self.ANY6, 8643, "0A", 10000)])
        self.assertEqual(jc.listener_uids(8643, f), {10000, 10020})
        self.assertIn("uid 10000,10020", jc.listener_problem(8643, 10020, files=f))
        f = self.dateien([(self.ANY4, 8643, "0A", 10000)])
        self.assertIsNotNone(jc.listener_problem(8643, 10020, files=f))
        f = self.dateien([], [(self.ANY6, 8643, "0A", 10020)])
        self.assertIsNone(jc.listener_problem(8643, 10020, files=f))
        for adr in (self.MAPPED, self.MAPPED[:-8] + "00000000"):   # ::ffff:127.0.0.1 und ::ffff:0.0.0.0
            f = self.dateien([], [(adr, 8643, "0A", 10000)])
            self.assertIn("uid 10000", jc.listener_problem(8643, 10020, files=f), adr)
        f = self.dateien([(self.LO4, 8643, "0A", 10020), ("XYZ", 8643, "0A", 10000)])   # Adresse unlesbar: zählt mit
        self.assertIn("uid 10000,10020", jc.listener_problem(8643, 10020, files=f))

    def test_w9_nur_lauscher_die_127_0_0_1_annehmen(self):
        # Review Welle 3 W9 (exp_listener.py Versuch 1): hermes auf 127.0.0.2 oder [::1] legt Coding nicht lahm, gilt
        # aber auch nie als der erwartete Lauscher
        f = self.dateien([(self.LO4, 8643, "0A", 10020), ("0200007F", 8643, "0A", 10000), ("3201A8C0", 8643, "0A", 1)],
                         [(self.LO6, 8643, "0A", 10000), (self.MAPPED[:-8] + "0200007F", 8643, "0A", 10000)])
        self.assertEqual(jc.loopback_listener_uids(8643, f), {10020})
        self.assertIsNone(jc.listener_problem(8643, 10020, files=f))
        # listener_uids bleibt bei ALLEN Adressen: der LLM-Proxy prüft damit Ziele auf jeder eigenen Adresse
        # (nuorb_llmproxy.check_listener, z. B. 127.0.0.2 oder die LAN-Adresse des Servers)
        self.assertEqual(jc.listener_uids(8643, f), {10020, 10000, 1})
        f = self.dateien([("0200007F", 8643, "0A", 10020)], [(self.LO6, 8643, "0A", 10020)])
        self.assertIn("nothing listens", jc.listener_problem(8643, 10020, files=f))

    def test_w9_v6only(self):
        # [::] mit V6ONLY nimmt nichts an 127.0.0.1 an; nicht feststellbar heißt: zählt mit (fail closed)
        from unittest import mock
        f = self.dateien([(self.LO4, 8643, "0A", 10020)], [(self.ANY6, 8643, "0A", 10000)])   # inode 1000
        with mock.patch.object(jc, "v6only_inodes", return_value={1000}):
            self.assertIsNone(jc.listener_problem(8643, 10020, files=f))
        for kw in ({"return_value": set()}, {"return_value": {1001}}, {"side_effect": OSError("kein sock_diag")}):
            with mock.patch.object(jc, "v6only_inodes", **kw):
                self.assertIn("uid 10000,10020", jc.listener_problem(8643, 10020, files=f), kw)

    def test_w9_v6only_echt(self):
        import socket
        for nur6 in (0, 1):
            with socket.socket(socket.AF_INET6) as s:
                try:
                    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, nur6)
                    s.bind(("::", 0))
                    s.listen(1)
                    port, ino = s.getsockname()[1], os.fstat(s.fileno()).st_ino
                    got = jc.v6only_inodes(port)
                except OSError as exc:
                    self.skipTest(f"kein IPv6 oder kein sock_diag ({exc})")
                self.assertEqual(got, {ino} if nur6 else set())
                self.assertEqual(jc.loopback_listener_uids(port), set() if nur6 else {os.getuid()})
                self.assertEqual(jc.listener_uids(port), {os.getuid()})

    def test_fail_closed(self):
        self.assertIn("expected owner unknown", jc.listener_problem(8650, None, files=self.dateien([])))
        fehlt = (str(self.d / "gibt-es-nicht"), str(self.d / "auch-nicht"))
        self.assertIn("not checkable", jc.listener_problem(8650, 10010, files=fehlt))
        (self.d / "tcp").write_text("kopf\nkaputt\n 1: 0100007F:ZZZZ 0 0A 0 0 0 10000\n")
        self.assertIn("nothing listens", jc.listener_problem(8650, 10010, files=(str(self.d / "tcp"),)))

    def test_echtes_proc_lesbar(self):
        if not os.path.exists("/proc/net/tcp"):
            self.skipTest("kein /proc/net/tcp")
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            port = s.getsockname()[1]
            self.assertEqual(jc.listener_uids(port), {os.getuid()})
            self.assertIsNone(jc.listener_problem(port, os.getuid()))
            self.assertIsNotNone(jc.listener_problem(port, os.getuid() + 1))


class GegenstelleW9(unittest.TestCase):
    """Review Welle 3 W9: Besitzer der Gegenstelle genau dieser Verbindung (peer_problem)."""
    KOPF = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    SRV, CLI = "0100007F:21C3", "0100007F:9C40"   # 127.0.0.1:8643 und 127.0.0.1:40000

    class Sock:
        def getsockname(self):
            return ("127.0.0.1", 40000)

        def getpeername(self):
            return ("127.0.0.1", 8643)

    def setUp(self):
        self.d = Path(tempfile.mkdtemp(dir=T))

    def lauf(self, *zeilen, uid: int | None = 10020, name="tcp"):
        (self.d / "tcp").write_text(self.KOPF)
        (self.d / name).write_text(self.KOPF + "".join(
            f"   0: {lo} {rem} {st} 00000000:00000000 00:00000000 00000000 {u} 0 {ino} 1\n"
            for lo, rem, st, u, ino in zeilen))
        return jc.peer_problem(self.Sock(), uid, "coding gateway", (str(self.d / "tcp"), str(self.d / "tcp6")), wait=0.05)

    def test_angenommen(self):
        self.assertIsNone(self.lauf((self.SRV, self.CLI, "01", 10020, 77)))
        why = self.lauf((self.SRV, self.CLI, "01", 10000, 77))
        self.assertIn("uid 10000, expected 10020", why)
        self.assertIn("key not sent", why)
        # Lauscher [::] ohne V6ONLY: die Gegenstelle steht als ::ffff:127.0.0.1 in tcp6
        m = "0000000000000000FFFF0000"
        self.assertIsNone(self.lauf((m + self.SRV, m + self.CLI, "01", 10020, 77), name="tcp6"))
        self.assertIn("uid 10000", self.lauf((m + self.SRV, m + self.CLI, "01", 10000, 77), name="tcp6"))

    def test_fail_closed(self):
        s, c = self.SRV, self.CLI
        # noch nicht angenommen (inode 0): nie ok, auch nicht mit passender uid (neue Kernel zeigen die des Lauschers)
        for uid in (0, 10020, 10000):
            self.assertIn("not checkable", self.lauf((s, c, "01", uid, 0)))
        self.assertIn("not checkable", self.lauf())                              # keine Zeile
        self.assertIn("not checkable", self.lauf((c, s, "01", 10020, 77)))       # nur unser eigenes Ende
        self.assertIn("not checkable", self.lauf((s, "0100007F:9C41", "01", 10020, 77)))   # andere Verbindung
        self.assertIn("not checkable", self.lauf((s, c, "05", 10020, 77)))       # nicht mehr aufgebaut
        self.assertIn("not checkable", self.lauf((s, c, "01", 0, 77)))           # root-uid 0: nie die erwartete
        self.assertIn("uid 10000", self.lauf((s, c, "01", 10020, 77), (s, c, "01", 10000, 78)))
        self.assertIn("expected owner unknown", self.lauf((s, c, "01", 10020, 77), uid=None))
        weg = (str(self.d / "gibt-es-nicht"),)
        self.assertIn("not checkable", jc.peer_problem(self.Sock(), 10020, "x", weg, wait=0.05))
        import socket
        zu = socket.socket()
        zu.close()
        self.assertIn("not checkable", jc.peer_problem(zu, 10020, wait=0.05))

    def test_mehrere_uids_und_root(self):
        """Review 3b X3: bestätigte Menge von uids. uid 0 zählt nur, wenn sie ausdrücklich erwartet wird."""
        s, c = self.SRV, self.CLI
        self.assertIsNone(self.lauf((s, c, "01", 33, 77), uid={0, 33}))
        self.assertIsNone(self.lauf((s, c, "01", 0, 77), uid={0, 33}))
        self.assertIsNone(self.lauf((s, c, "01", 0, 77), uid=0))
        self.assertIn("not checkable", self.lauf((s, c, "01", 0, 0), uid={0}))       # nie ohne Inode
        self.assertIn("not checkable", self.lauf((s, c, "01", 0, 77), uid={33}))
        self.assertIn("uid 10000", self.lauf((s, c, "01", 10000, 77), uid={0, 33}))
        self.assertIn("uid 33,10000", self.lauf((s, c, "01", 33, 77), (s, c, "01", 10000, 78), uid={0, 33}))
        self.assertIn("expected owner unknown", self.lauf((s, c, "01", 33, 77), uid=set()))

    def test_zeile_mitten_im_annehmen(self):
        """Während accept() kann eine Zeile noch die alte uid (0 oder die des Lauschers) zeigen, aber schon eine Inode.
        Darum zählt nur, was zweimal nacheinander gleich ist. Auch für 8643 (erwartete uid 10020)."""
        for alt, erwartet in ((0, {0}), (10020, 10020), (0, 0)):
            with self.subTest(erwartet=erwartet):
                folge = [(alt, 77), (10000, 77)]

                def zeilen(files, folge=folge):
                    uid, ino = folge.pop(0) if len(folge) > 1 else folge[0]
                    return [f"0: {self.SRV} {self.CLI} 01 a b c {uid} 0 {ino}".split()]
                with mock.patch.object(jc, "_proc_rows", zeilen):
                    self.assertIn("uid 10000", jc.peer_problem(self.Sock(), erwartet, wait=0.05))
        with mock.patch.object(jc, "_proc_rows", lambda f: [f"0: {self.SRV} {self.CLI} 01 a b c 0 0 77".split()]):
            self.assertEqual(jc.peer_uids(self.Sock(), wait=0.05), {0})
        with mock.patch.object(jc, "_proc_rows", lambda f: []), self.assertRaises(OSError):
            jc.peer_uids(self.Sock(), wait=0.05)

    def test_echt_wartet_auf_das_annehmen(self):
        if not os.path.exists("/proc/net/tcp"):
            self.skipTest("kein /proc/net/tcp")
        import socket
        import threading
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            with socket.create_connection(s.getsockname()) as c:
                self.assertIn("not checkable", jc.peer_problem(c, os.getuid(), wait=0.1))   # niemand nimmt an
                angenommen: list = []
                t = threading.Timer(0.2, lambda: angenommen.append(s.accept()[0]))
                t.start()
                self.assertIsNone(jc.peer_problem(c, os.getuid(), wait=10))
                # Als root (Unit-Lauf im Image): uid 0 gilt absichtlich als Übergang, abgelehnt wird nach der Wartezeit
                grund, warten = (f"uid {os.getuid()}, expected", 10.0) if os.getuid() else ("not accepted in time", 0.5)
                why = jc.peer_problem(c, os.getuid() + 1, wait=warten) or ""
                self.assertIn(grund, why)
                self.assertIn("key not sent", why)
                t.join()
                angenommen[0].close()
