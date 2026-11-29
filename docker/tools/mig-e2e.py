#!/usr/bin/env python3
"""Hilfe für die Migrationstests (tools/mig-e2e.sh, tools/mig-fake-e2e.sh) gegen den Testcontainer (Ports 19443/19444):
  mig-e2e.py pair   -> Admin-Anmeldung mit E2E_PASSWORD, ein Gerät koppeln, Token nach $MIG_TOKEN (0600)
  mig-e2e.py check  -> Admin-Anmeldung mit E2E_PASSWORD und Status der Oberfläche mit dem gemerkten Token
Exit 0 nur, wenn alles wie erwartet ist."""
import importlib.util
import os
import ssl
import sys
from pathlib import Path

HIER = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("e2e", HIER / "e2e-test.py")
e2e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e2e)
ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE     # Heim-CA des Testcontainers, nur 127.0.0.1
adm = e2e.Client("https://127.0.0.1:19444", ctx)
adm.headers["X-NuOrb"] = "1"
app = e2e.Client("https://127.0.0.1:19443", ctx)
tf = Path(os.environ["MIG_TOKEN"])

st, d = adm.req("POST", "/api/auth/login", {"password": os.environ["E2E_PASSWORD"]})
print("admin-login", st)
if st != 200:
    sys.exit(1)
if sys.argv[1:2] == ["pair"]:
    st, pc = adm.req("POST", "/api/pairing/new", {})
    st, d = app.req("POST", "/api/pair", {"code": pc.get("code", ""), "device": "Migration-Test", "platform": "android"})
    print("pair", st)
    if st != 200 or not isinstance(d, dict) or not d.get("token"):
        sys.exit(1)
    os.umask(0o077)
    tf.write_text(d["token"])
    sys.exit(0)
app.headers["Authorization"] = f"Bearer {tf.read_text().strip()}"
st, s = app.req("GET", "/api/status")
print("ui-status-mit-token", st, {k: s.get(k) for k in ("hermes", "brain_ok")} if isinstance(s, dict) else s)
st2, _ = e2e.Client("https://127.0.0.1:19443", ctx).req("GET", "/api/status")
print("ui-status-ohne-token", st2)
st3, devs = adm.req("GET", "/api/devices")
print("devices", st3, [x.get("name") for x in devs] if isinstance(devs, list) else str(devs)[:200])
sys.exit(0 if st == 200 and st2 == 401 else 1)
