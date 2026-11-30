"""Unit-Tests für docker/tools/voice-bench.py: Statistik (Median, p90), Auswertung, Tabelle, Weiche, multipart."""
from __future__ import annotations

import contextlib
import http.server
import importlib.util
import io
import json
import threading
import unittest
import wave
from unittest import mock

from _lade import DOCKER

spec = importlib.util.spec_from_file_location("voice_bench", DOCKER / "tools/voice-bench.py")
assert spec is not None and spec.loader is not None
vb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vb)


class Statistik(unittest.TestCase):
    def test_median_ungerade_gerade(self):
        self.assertEqual(vb.statistik([3, 1, 2])["median"], 2)
        self.assertEqual(vb.statistik([4, 1, 2, 3])["median"], 2.5)

    def test_p90_interpoliert(self):
        w = list(range(1, 11))  # 1..10 -> pos 8.1 -> 9.1
        self.assertAlmostEqual(vb.perzentil(w, 90), 9.1)
        self.assertEqual(vb.perzentil(w, 0), 1)
        self.assertEqual(vb.perzentil(w, 100), 10)

    def test_einzelwert_und_leer(self):
        s = vb.statistik([7])
        self.assertEqual((s["median"], s["p90"], s["n"]), (7, 7, 1))
        self.assertEqual(vb.statistik([]), {"n": 0})
        self.assertEqual(vb.statistik([None]), {"n": 0})
        with self.assertRaises(ValueError):
            vb.perzentil([], 50)
        with self.assertRaises(ValueError):
            vb.perzentil([1], 101)

    def test_unsortiert(self):
        self.assertEqual(vb.perzentil([10, 1, 5], 50), 5)


class Auswertung(unittest.TestCase):
    M = [{"satz": "a", "stt": 100, "tts": 50, "fast": 1, "gesamt": 151, "audio_s": 1.0, "rtf": 0.05},
         {"satz": "a", "stt": 200, "tts": 70, "fast": 1, "gesamt": 271, "audio_s": 1.0, "rtf": 0.07},
         {"satz": "b", "tts": 30, "fast": 2, "gesamt": 32, "audio_s": 0.5, "rtf": 0.06}]

    def test_stat_und_je_satz(self):
        a = vb.auswerten(self.M)
        self.assertEqual(a["stat"]["stt"]["n"], 2)       # Satz b ohne STT zählt nicht
        self.assertEqual(a["stat"]["stt"]["median"], 150)
        self.assertEqual(a["stat"]["tts"]["median"], 50)
        self.assertEqual(a["je_satz"]["a"]["tts"], 60)
        self.assertNotIn("stt", a["je_satz"]["b"])

    def test_tabelle(self):
        t = vb.tabelle(vb.auswerten(self.M))
        self.assertIn("median", t)
        self.assertIn("stt ms", t)
        self.assertNotIn("llm_ttft", t)  # nicht gemessen -> keine Zeile

    def test_normalisiere(self):
        self.assertEqual(vb.normalisiere("Wie spät ist es?"), vb.normalisiere("wie  spät ist es"))


class Bausteine(unittest.TestCase):
    def test_weiche_aus_server_py(self):
        m = vb.lade_weiche()
        self.assertEqual(vb.weiche(m, "Mach das Licht an"), "geraet")
        self.assertEqual(vb.weiche(m, "Wie ist das Wetter morgen?"), "geraet")
        self.assertEqual(vb.weiche(m, "Was ist die Hauptstadt von Frankreich?"), "standard")

    def test_multipart(self):
        body, ct = vb.multipart({"model": "parakeet"}, ("a.wav", b"RIFF", "audio/wav"))
        grenze = ct.split("boundary=")[1].encode()
        self.assertIn(b'name="model"', body)
        self.assertIn(b'filename="a.wav"', body)
        self.assertTrue(body.rstrip().endswith(b"--" + grenze + b"--"))

    def test_saetze_nicht_leer_und_ohne_gedankenstrich(self):
        self.assertGreaterEqual(len(vb.SAETZE), 10)
        self.assertFalse(any("–" in s or "—" in s for s in vb.SAETZE))


class Ergebnis(unittest.TestCase):
    """Review Welle 3 W14: fehlende oder schlechte Teile der Kette sehen nie wie ein gutes Ergebnis aus."""

    class Tts:
        ladezeit_ms = 0.0

        def __init__(self, *a):
            pass

        def synth(self, text):
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(3200))
            return buf.getvalue()

    def lauf(self, *argv, erkannt=None):
        stt = mock.Mock(ladezeit_ms=None)
        stt.erkenne.side_effect = erkannt
        out = io.StringIO()
        with mock.patch.object(vb, "PiperLokal", self.Tts), mock.patch.object(vb, "SttHttp", return_value=stt), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                rc = vb.main(["--piper-model", "x", "--wiederholungen", "1", "--warmup", "0", "--saetze", "2", *argv])
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue()

    def test_ohne_stt_nur_ausdruecklich(self):
        rc, out = self.lauf()
        self.assertNotIn(rc, (0, None))
        self.assertIn("--ohne-stt", f"{rc} {out}")
        rc, out = self.lauf("--ohne-stt")
        self.assertEqual(rc, 0)
        self.assertIn("STT nicht gemessen", out)
        self.assertNotIn("gesamt ms", out)             # ohne STT wäre die Summe zu schnell
        rc, out = self.lauf("--ohne-stt", "--stt-url", "http://127.0.0.1:1/x")
        self.assertNotIn(rc, (0, None))
        self.assertNotIn(self.lauf("--ohne-stt", "--wiederholungen", "0")[0], (0, None))

    def test_schlechte_erkennung_ist_ein_fehler(self):
        url = ("--stt-url", "http://127.0.0.1:1/x")
        gut = list(vb.SAETZE[:2])
        rc, out = self.lauf(*url, erkannt=gut)
        self.assertEqual(rc, 0, out)
        self.assertIn("gesamt ms", out)
        self.assertEqual(self.lauf(*url, erkannt=["", ""])[0], 1)
        self.assertEqual(self.lauf(*url, erkannt=[gut[0], "falsch"])[0], 0)            # genau 50 %
        self.assertEqual(self.lauf(*url, "--min-erkennung", "0.9", erkannt=[gut[0], "falsch"])[0], 1)
        self.assertEqual(self.lauf(*url, "--min-erkennung", "0", erkannt=["", ""])[0], 1)   # gar nichts erkannt
        self.assertEqual(self.lauf(*url, "--min-erkennung", "0", erkannt=["falsch", ""])[0], 0)
        self.assertNotIn(self.lauf(*url, "--min-erkennung", "1.5", erkannt=gut)[0], (0, None))

    def test_llm_ohne_inhalt_ist_ein_fehler(self):
        antwort = {"b": b""}

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(antwort["b"])

            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_address[1]}/v1/chat/completions"

        def zeile(delta):
            return b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n"
        for b in (b"", b"data: [DONE]\n\n", zeile({"role": "assistant"}) + zeile(None) + b"data: kaputt\n\n",
                  b"data: {\"choices\": []}\n\ndata: [1]\n\n"):
            antwort["b"] = b
            with self.assertRaises(RuntimeError, msg=b):
                vb.llm_messen(url, "mock", "x")
            self.assertEqual(self.lauf("--ohne-stt", "--llm-url", url)[0], 1, b)
        antwort["b"] = zeile({"role": "assistant"}) + zeile({"content": "Hallo"}) + b"data: [DONE]\n\n"
        ttft, gesamt = vb.llm_messen(url, "mock", "x")
        self.assertTrue(0 < ttft <= gesamt)


if __name__ == "__main__":
    unittest.main()
