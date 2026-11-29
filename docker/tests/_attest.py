"""Stellvertreter für die Herkunftsprüfung (v0.7.8): GitHub-Attestierungs-API als kleiner HTTP-Server auf 127.0.0.1
und eine GitHub-CLI, die nur ihre Argumente und die übergebenen Bundles festhält."""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import threading

REPO_ID = 1470388425
# gh als Stellvertreter: Argumente nach $GH_CALLS, das Bundle daneben, Ergebnis aus FAKE_GH_RC.
# "attestation verify --help" wie ein aktuelles gh (ab v0.7.8 prüft die Hilfe damit, ob gh geeignet ist);
# FAKE_GH_OLD=1 spielt ein altes gh aus der Distribution ohne --source-ref.
FAKE_GH = """#!/usr/bin/env bash
if [ "$*" = "attestation verify --help" ]; then
  [ -n "${FAKE_GH_OLD:-}" ] && { echo "  -b, --bundle string"; echo "      --signer-workflow string"; exit 0; }
  printf '%s\\n' "  -b, --bundle string" "      --deny-self-hosted-runners" "      --signer-workflow string" \\
    "      --source-ref string"
  exit 0
fi
printf '%s\\n' "$*" >> "$GH_CALLS"
while [ $# -gt 0 ]; do [ "$1" = --bundle ] && cp "$2" "$GH_CALLS.bundle"; shift; done
exit "${FAKE_GH_RC:-0}"
"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def antwort(digest: str, repo_id: int = REPO_ID) -> bytes:
    """Antwort von GET /repos/.../attestations/sha256:<digest>, wie GitHub sie liefert (kompakt, ein Bundle).
    Mit Klammern und Anführungszeichen in Zeichenketten, damit json_bundles wirklich zählen muss."""
    stmt = {"_type": "https://in-toto.io/Statement/v1", "predicateType": "https://slsa.dev/provenance/v1",
            "subject": [{"name": "SHA256SUMS", "digest": {"sha256": digest}}]}
    payload = base64.b64encode(json.dumps(stmt, separators=(",", ":")).encode()).decode()
    bundle = {"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
              "verificationMaterial": {"note": 'a } { \\" "bundle":{ b', "certificate": {"rawBytes": "AAAA"}},
              "dsseEnvelope": {"payload": payload, "payloadType": "application/vnd.in-toto+json",
                               "signatures": [{"sig": "MEUC"}]}}
    d = {"attestations": [{"repository_id": repo_id, "bundle_url": "https://example.invalid/x?a=1", "initiator": "user",
                           "bundle": bundle}]}
    return json.dumps(d, separators=(",", ":")).encode()


class Api:
    """routes: Pfad -> (Status, Inhalt). Unbekannte Pfade: 404 wie GitHub."""

    def __init__(self):
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.calls: list[str] = []
        api = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                api.calls.append(self.path)
                code, body = api.routes.get(self.path, (404, b'{"message":"Not Found"}'))
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def attestiere(self, data: bytes, repo_id: int = REPO_ID, code: int = 200) -> None:
        h = sha(data)
        self.routes[f"/repos/Anarki-LNX/nuorb/attestations/sha256:{h}"] = (code, antwort(h, repo_id))

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
