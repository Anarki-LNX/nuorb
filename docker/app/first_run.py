#!/usr/bin/env python3
"""NuOrb-Server (Docker): Vorbereitung bei jedem Containerstart, Grundkonfiguration nur beim ersten Start.

Ab v0.7.8 in drei Teilen ohne jede Fähigkeit (nuorb-init ruft sie nacheinander auf, siehe dort):
  * `first_run.py nuorb` als nuorb: Ordner im NuOrb-Bereich, Zertifikate (Heim-CA), interne Tokens, Werkzeugmodus,
    Regeldatei der Policy, Pflege von ui.json und brain.json
  * `first_run.py hermes` als hermes: .env (API-Server), config.yaml (Grundeinstellungen beim ersten Start, MCP-Einträge,
    Werkzeuge und Policy-Hooks), Skills, Stimmen im Modell-Volume. Was beim ersten Start für NuOrb anfällt (Gehirn,
    ui.json, setup-done), schreibt er als JSON auf fd 3, nie selbst in den NuOrb-Bereich.
  * `first_run.py nuorb-finish` als nuorb: liest dieses JSON von stdin, prüft es und schreibt ui.json, brain.json,
    setup-done.json und die Marke first-run.json.
Bis v0.7.7 lief alles als nuorb mit CHOWN, DAC_OVERRIDE und FOWNER (feste Zwischendateien unter /opt/data: H2).
Idempotent.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuorb_common as jc  # noqa: E402
import personas  # noqa: E402

DATA = jc.DATA
MARK = jc.CONF / "first-run.json"
ENV = DATA / ".env"
VOICES = jc.MODELS / "voices"


def log(msg: str) -> None:
    print(f"[nuorb-init] {msg}", flush=True)


def hermes(*args: str) -> tuple[int, str]:
    """Hermes-CLI, nur im Hermes-Teil (als hermes)."""
    p = subprocess.run(["hermes", *args], capture_output=True, text=True, timeout=180,
                       env={**os.environ, "HOME": str(DATA), "NO_COLOR": "1", "TERM": "dumb"})
    return p.returncode, (p.stdout + p.stderr)[-2000:]


def atomic_text(path: Path, text: str, mode: int) -> None:
    """Atomar schreiben: Zwischendatei mit Zufallsnamen im Zielordner (O_EXCL, kein Symlink), fsync, Modus, Umbenennen.
    Ersetzt die festen Zwischennamen bis v0.7.7 (.env.tmp-nuorb, .config.yaml.migrate, .ui.json.*)."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def env_lines() -> list[str]:
    return ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []


def env_get(name: str) -> str:
    for line in env_lines():
        if line.split("=", 1)[0].strip() == name:
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


def env_set(values: dict[str, str]) -> None:
    lines, seen = [], set()
    for line in env_lines():
        k = line.split("=", 1)[0].strip()
        if k in values and not line.lstrip().startswith("#"):
            lines.append(f"{k}={values[k]}")
            seen.add(k)
        else:
            lines.append(line)
    lines += [f"{k}={v}" for k, v in values.items() if k not in seen]
    # ab v0.7.8 nur für hermes: die Oberfläche bekommt API_SERVER_KEY vom Panel (/internal/ui-context)
    atomic_text(ENV, "\n".join(lines) + "\n", 0o600)


def dirs_nuorb() -> None:
    """NuOrb-Bereich. Besitz und Modus der festen Ordner setzt nuorb-init (nuorb_fsops), hier nur anlegen, falls nötig
    (Start außerhalb des Images)."""
    for d in (jc.CONF, jc.CERTS, jc.J / "admin", jc.J / "ctl"):
        d.mkdir(parents=True, exist_ok=True)


def dirs_hermes() -> None:
    """Bereich von Hermes: Cache-Ordner, Stimmen-Link im Hermes-Cache auf das Modell-Volume."""
    for d in (VOICES, jc.MODELS / "stt", DATA / "cache"):
        d.mkdir(parents=True, exist_ok=True)
    link = DATA / "cache/piper-voices"
    if link.is_symlink() or not link.exists():
        if link.is_symlink() and os.readlink(link) == str(VOICES):
            return
        link.unlink(missing_ok=True)
        link.symlink_to(VOICES)
    else:
        log(f"Note: {link} is a real folder, voices from {VOICES} are not shown there.")


def api_key() -> None:
    want = {"API_SERVER_ENABLED": "true", "API_SERVER_HOST": "127.0.0.1",
            "API_SERVER_PORT": jc.env("HERMES_API_PORT", "8642")}
    if not env_get("API_SERVER_KEY"):
        want["API_SERVER_KEY"] = secrets.token_hex(32)
    if any(env_get(k) != v for k, v in want.items()):
        env_set(want)
        log("Hermes API server enabled (127.0.0.1 inside the container only).")
        restart_gateways()
    k = jc.env("NUORB_INIT_ANTHROPIC_API_KEY")
    if k and not env_get("ANTHROPIC_API_KEY"):
        env_set({"ANTHROPIC_API_KEY": k})
        log("Anthropic key taken from .env (change it in the admin panel from now on).")


def restart_gateways() -> None:
    """Falls Hermes' Gateway schon vor dieser Vorbereitung lief, liest es die neue .env erst nach einem Neustart."""
    root = Path("/run/hermes-service")
    for slot in (sorted(root.glob("*")) if root.is_dir() else []):
        if (slot / "supervise").exists():
            subprocess.run(["s6-svc", "-r", str(slot)], check=False)
            log(f"Gateway {slot.name} restarted (new .env).")


def voice_name() -> str:
    v = jc.env("NUORB_VOICE") or jc.DEFAULT_VOICE["en" if jc.lang() == "en" else "de"]
    return jc.voice_replacement(v) or v


def first_config(result: dict) -> None:
    """Hermes-Teil, nur beim ersten Start. Schreibt config.yaml (als hermes); was NuOrb gehört (brain.json, ui.json,
    setup-done.json, Marke) landet in result und wird von nuorb-finish geschrieben."""
    lg = jc.lang()
    sets = [
        ("approvals.mode", "manual"),
        ("updates.check", "false"),
        ("telemetry.shared_metrics.enabled", "false"),
        ("telemetry.shared_metrics.send", "false"),
        ("stt.enabled", "true"),
        ("stt.provider", "openai"),
        ("stt.openai.base_url", f"http://127.0.0.1:{jc.env('STT_ROUTER_PORT', '8178')}/v1"),
        ("stt.openai.model", "parakeet"),
        ("stt.language", lg),
        ("stt.openai.language", lg),
        ("tts.provider", "piper"),
        ("tts.piper.voice", str(VOICES / f"{voice_name()}.onnx")),
    ]
    for k, v in sets:
        code, out = hermes("config", "set", k, v)
        if code != 0:
            log(f"hermes config set {k} failed: {out[-300:]}")
    # LLM aus der .env (optional; sonst Einrichtung im Admin-Panel)
    # Lokales Gehirn: Ollama (Standard) oder jeder OpenAI-kompatible Server (llama.cpp, vLLM, LM Studio, LocalAI)
    url = (jc.env("NUORB_INIT_LLM_URL") or jc.env("NUORB_INIT_OLLAMA_URL")).rstrip("/").removesuffix("/v1")
    model = jc.env("NUORB_INIT_LLM_MODEL") or jc.env("NUORB_INIT_OLLAMA_MODEL")
    ltype = "openai" if jc.env("NUORB_INIT_LLM_TYPE").lower() == "openai" else "ollama"
    lkey = jc.env("NUORB_INIT_LLM_API_KEY")
    try:
        ctx = int(jc.env("NUORB_INIT_CONTEXT", "65536") or 65536)
    except ValueError:
        ctx = 65536
    if ctx < 64000:   # Hermes braucht mindestens 64k Kontext (wie das Panel, admin_main.py)
        log(f"NUORB_INIT_CONTEXT={ctx} ist zu klein, verwende 64000")
        ctx = 64000
    adm = admin_module()   # NuOrb-Admin: dieselbe Logik wie im Panel
    path = adm.FILES["config"][0]
    server = "Ollama"
    if url and model:
        data = adm.load_config_rt()
        prov = getattr(adm, "OLLAMA_PROVIDER", "pc-ollama")
        server = "Ollama"
        if ltype == "openai":
            det = jc.llm_detect(url, lkey)
            server = det["server"]
            if det.get("ctx"):
                ctx = max(65536, int(det["ctx"]))
        adm.cfg_set(data, f"providers.{prov}.api", f"{url}/v1")
        adm.cfg_set(data, f"providers.{prov}.name", server)
        adm.cfg_set(data, f"providers.{prov}.models", {model: {"context_length": ctx}})
        if lkey:
            adm.cfg_set(data, f"providers.{prov}.api_key", lkey)
        for k, v in (("provider", f"custom:{prov}"), ("base_url", f"{url}/v1"), ("default", model), ("context_length", ctx)):
            adm.cfg_set(data, f"model.{k}", v)
        if ltype == "ollama":
            adm.cfg_set(data, "model.ollama_num_ctx", ctx)   # bei openai nicht: verdeckt sonst ein zu kleines -c am Server
        else:
            (data.get("model") or {}).pop("ollama_num_ctx", None)
        adm.atomic_write(path, adm.dump_rt(data))
        local = {"provider": f"custom:{prov}", "base_url": f"{url}/v1", "default": model, "type": ltype, "server": server}
        adm.save_brain_saved({"local": local})   # im Hermes-Teil: privater Zwischenordner (ADMIN_DATA, admin_module)
        log(f"Local brain from .env: {server} ({ltype}) {url} · {model}")
    has_key = bool(env_get("ANTHROPIC_API_KEY"))
    mode = jc.env("NUORB_INIT_BRAIN") or ("auto" if (url and model and has_key) else "remote" if has_key else "local")
    ui = {"mode": "live", "persona": personas.PERSONA[lg], "piper_voice": voice_name(), "length_scale": 0.95,
          "features_zuhause": False, "features_geraet": False, "lang": lg}
    if (url and model) or has_key:
        try:
            ch = adm.build_brain_change(mode, jc.env("NUORB_INIT_CLAUDE_MODEL") or None, jc.env("NUORB_INIT_CLAUDE_MODEL") or None)
            adm.atomic_write(path, ch["text"])
            saved = ch["saved"]
            if url and model and isinstance(saved.get("local"), dict):
                saved["local"].update(type=ltype, server=server)   # Typ gehört NuOrb, nicht Hermes (§1.3)
            adm.save_brain_saved(saved)
            ui.update(ch["ui"])
            result["setup_done"] = {"time": jc.now_iso(), "mode": mode, "via": ".env"}
            log(f"Brain from .env: {ch['desc']}")
        except Exception as exc:  # z. B. Modus ohne Schlüssel
            log(f"Brain setting from .env skipped: {getattr(exc, 'detail', exc)}")
    code, out = hermes("config", "check")
    log("hermes config check: " + ("ok" if code == 0 else out[-400:]))
    result["brain_saved"] = adm.load_brain_saved() or None
    result["ui"] = ui
    result["mark"] = {"time": jc.now_iso(), "lang": lg}
    log(f"Base configuration prepared (language {lg}, voice {voice_name()}).")


def ensure_mcp() -> None:
    """MCP-Server „nuorb“ (Name ändern, Nutzername, Kennenlernen) bei jedem Start sicherstellen (Hermes-Teil).
    Das Token mcp.token legt der NuOrb-Teil vorher an (ensure_tokens)."""
    adm = admin_module()
    data = adm.load_config_rt()
    want = {"command": "/opt/nuorb/venv/bin/python", "args": ["-I", "/opt/nuorb/app/nuorb_mcp.py"],
            "env": {"ADMIN_URL": os.environ.get("ADMIN_URL", "https://127.0.0.1:8444"),
                    "ADMIN_TOKEN_FILE": str(jc.CONF / "mcp.token")},   # enges Token, nur /internal/assistant
            "trust": "full", "timeout": 15, "tools": {"resources": False, "prompts": False}}
    cur = adm.to_plain((data.get("mcp_servers") or {}).get("nuorb") or {})
    if {k: cur.get(k) for k in want} != want:
        adm.cfg_set(data, "mcp_servers.nuorb", want)
        adm.atomic_write(adm.FILES["config"][0], adm.dump_rt(data))
        log("MCP tool \"nuorb\" (name, onboarding) registered.")


def ensure_tools_file(existing: bool) -> None:
    """NuOrb-Teil: Werkzeugmodus (tools.json, für hermes lesbar) und Regeldatei der Policy anlegen.
    Enger Standard, solange im Admin-Panel nicht „Erweiterte Werkzeuge“ eingeschaltet ist. Eine Installation von vor
    v0.7.1 (keine tools.json) bekommt einen Hinweis im Admin-Panel, was abgeschaltet wurde."""
    if not jc.TOOLS_FILE.exists():
        jc._write_json(jc.TOOLS_FILE, {"mode": "narrow", "notice": existing, "since": jc.now_iso()})
        if existing:
            log("Hermes tools: narrow default (shell, files, browser off). Switch: admin panel, Tools.")
    if jc.ensure_policy_rules():
        log("Tool rules file created (empty, built-in defaults apply). Admin panel: Files, Tool rules.")
    # Modus für den Policy-Dienst: schreibt nur nuorb (im Hermes-Teil scheitert write_policy_mode still, gewollt)
    jc.write_policy_mode(jc.tools_state()["mode"])


def ensure_policy() -> None:
    """Hermes-Teil: Werkzeuge von Hermes und Sicherheits-Hooks (S5/S6) bei jedem Start in config.yaml und der
    Hook-Allowlist sicherstellen. Modus: erweitert nur, wenn tools.json (Panel) und mode.json (Policy-Dienst) beide
    erweitert sagen (jc.effective_mode). Im engen Modus außerdem der Sollzustand für Ausführung ohne Werkzeugaufruf
    (A1): fremde stdio-MCP-Server aus, plugins.enabled leer, inline_shell aus, fremde Hook-Zustimmungen weg, Plugin-
    Ordner und Gateway-Hooks in /opt/data/nuorb-quarantine, Cron-Jobs mit Skript pausiert. Nichts wird gelöscht."""
    adm = admin_module()
    mode = jc.effective_mode()
    data = adm.load_config_rt()
    notes: list[str] = []
    if mode == "narrow" and jc.config_allow_problems(adm.to_plain(data)):
        # A1 Runde 2: Erlaubnisliste entfernt Einträge (stehen danach unter nuorb_removed); die alte Datei bleibt
        # zusätzlich als Kopie in der Quarantäne
        with contextlib.suppress(OSError):
            jc.quarantine_copy(DATA, "config.yaml", (DATA / "config.yaml").read_bytes(), notes)
    if jc.apply_tools_policy(data, mode, notes):
        adm.atomic_write(adm.FILES["config"][0], adm.dump_rt(data))
        log(f"Hermes tools and safety hooks set ({mode}).")
    notes += jc.allow_policy_hooks(mode=mode)
    notes += jc.reset_exec_files(DATA, mode)
    for n in notes:
        log(f"Narrow tools: {n}" if mode == "narrow" else n)


SMARTHOME = Path("/opt/nuorb/smarthome")


def ensure_smarthome() -> None:
    """Smart Home (Home Assistant / ioBroker), optional: Skill + zwei MCP-Einträge aus einem Skript.
    smarthome (lesen, trust full) und smarthome_schalten (schalten, trust untrusted -> Bestätigungskarte).
    Standard aus. NUORB_SMARTHOME=1 schaltet ein, wenn die Zugangsdatei existiert; =0 schaltet aus;
    nicht gesetzt: Schalter bleibt, wie er in der Verwaltung steht. Zugang nur als Datei (600), nie im Image."""
    script, skill = SMARTHOME / "smarthome_mcp.py", SMARTHOME / "SKILL.md"
    if not script.is_file():
        return
    zugang = Path(os.environ.get("NUORB_SMARTHOME_ZUGANG") or DATA / "smarthome.env")   # dieselbe Datei wie in der Verwaltung
    dest = DATA / "skills/smart-home/smarthome/SKILL.md"
    if skill.is_file() and (not dest.is_file() or dest.read_bytes() != skill.read_bytes()):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(skill, dest)
    adm = admin_module()
    data = adm.load_config_rt()
    servers = adm.to_plain(data.get("mcp_servers") or {})
    schalter = os.environ.get("NUORB_SMARTHOME", "").strip()
    if schalter == "1" and not zugang.is_file():
        log(f"Smart home: NUORB_SMARTHOME=1, but the access file {zugang} is missing - staying off.")
    changed = False
    for name, teil, trust in (("smarthome", "lesen", "full"), ("smarthome_schalten", "schalten", "untrusted")):
        cur = servers.get(name) or {}
        enabled = bool(cur.get("enabled", False))
        if schalter == "1":
            enabled = zugang.is_file()
        elif schalter == "0":
            enabled = False
        want = {"command": "/opt/nuorb/venv/bin/python", "args": ["-I", str(script), teil, "--zugang", str(zugang)],
                "enabled": enabled, "trust": trust, "timeout": 25, "tools": {"resources": False, "prompts": False}}
        if teil == "schalten":
            want["supports_parallel_tool_calls"] = False
        if {k: cur.get(k) for k in want} != want:
            adm.cfg_set(data, f"mcp_servers.{name}", {**cur, **want})
            changed = True
    if changed:
        adm.atomic_write(adm.FILES["config"][0], adm.dump_rt(data))
        on = adm.to_plain(data.get("mcp_servers") or {}).get("smarthome", {}).get("enabled")
        log(f"Smart home MCP entries updated (smarthome, smarthome_schalten), {'on' if on else 'off'}.")
    if zugang.is_file() and zugang.stat().st_mode & 0o077:
        log(f"Smart home: {zugang} is readable by others - please chmod 600.")


WEATHER_SKILL = Path("/opt/nuorb/app/skills/wetter/SKILL.md")


def ensure_weather() -> None:
    """Eingebautes Wetter: Skill + MCP-Eintrag „wetter“ (nur lesend, trust full) bei jedem Start sicherstellen.
    Standard an (ohne eingerichteten Ort sagt das Werkzeug das ehrlich). Ein Schalter aus der Verwaltung
    (enabled) bleibt erhalten. Ort und Schlüssel liegen in CONF/weather.json bzw. weather.env (600)."""
    dest = DATA / "skills/nuorb/wetter/SKILL.md"
    if WEATHER_SKILL.is_file() and (not dest.is_file() or dest.read_bytes() != WEATHER_SKILL.read_bytes()):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(WEATHER_SKILL, dest)
    adm = admin_module()
    data = adm.load_config_rt()
    cur = adm.to_plain((data.get("mcp_servers") or {}).get("wetter") or {})
    # ab v0.7.8: Ort/Schlüssel im NuOrb-Bereich (lesen), Zwischenspeicher im Bereich von hermes im Zustands-Volume
    env = {"HERMES_HOME": str(DATA), "NUORB_CONF": str(jc.CONF), "NUORB_WEATHER_CACHE": str(jc.HERMES_AREA / "cache" / "weather")}
    if os.environ.get("NUORB_WEATHER_MOCK", "").startswith("http://127.0.0.1:"):   # nur Tests (docker/tools/weather-e2e.py)
        env["NUORB_WEATHER_MOCK"] = os.environ["NUORB_WEATHER_MOCK"]
    want = {"command": "/opt/nuorb/venv/bin/python", "args": ["-I", "/opt/nuorb/app/nuorb_weather_mcp.py"],
            "env": env, "enabled": bool(cur.get("enabled", True)),
            "trust": "full", "timeout": 30, "tools": {"resources": False, "prompts": False}}
    if {k: cur.get(k) for k in want} != want:
        adm.cfg_set(data, "mcp_servers.wetter", {**cur, **want})
        adm.atomic_write(adm.FILES["config"][0], adm.dump_rt(data))
        log(f"MCP tool \"wetter\" (weather) registered, {'on' if want['enabled'] else 'off'}.")


def migrate_ollama_provider() -> None:
    """Bis v0.3.0 hieß der Ollama-Eintrag „lan-ollama“; die NuOrb-Verwaltung nutzt „pc-ollama“ (eine Quelle der Wahrheit).
    Einmalig umbenennen, in config.yaml und in den gemerkten Gehirn-Einstellungen. Eigene Einträge bleiben unberührt."""
    cfg = DATA / "config.yaml"
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        return
    if "lan-ollama" not in text or re.search(r"^\s+pc-ollama:", text, re.M):
        return
    atomic_text(cfg, text.replace("lan-ollama", "pc-ollama"), cfg.stat().st_mode & 0o777)
    log("Ollama entry renamed lan-ollama -> pc-ollama (same as Model & Fallback in the admin panel).")


def migrate_ollama_brain() -> None:
    """NuOrb-Teil von migrate_ollama_provider: die gemerkten Gehirn-Einstellungen (admin/brain*.json)."""
    for p in (jc.J / "admin").glob("brain*.json"):
        with contextlib.suppress(OSError):
            t = p.read_text(encoding="utf-8")
            if "lan-ollama" in t:
                atomic_text(p, t.replace("lan-ollama", "pc-ollama"), 0o600)


def upgrade_persona() -> None:
    """Standard-Sätze älterer Versionen in der Persona (ui.json) auf den aktuellen Stand bringen (siehe personas.UPGRADES)."""
    f = jc.CONF / "ui.json"
    if not f.is_file():
        return
    ui = json.loads(f.read_text(encoding="utf-8"))
    old = ui.get("persona")
    if not isinstance(old, str):
        return
    new = personas.upgrade(old)
    if new != old:
        ui["persona"] = new
        atomic_text(f, json.dumps(ui, indent=2, ensure_ascii=False) + "\n", 0o640)
        log("Persona updated: internal system info is never read aloud or quoted.")


def migrate_voices() -> None:
    """v0.6.3: Stimmen ohne Freigabe für kommerzielle Nutzung (jc.RESTRICTED_VOICE) ersetzen – EN → Joe, DE → Thorsten –
    in ui.json (NuOrb-Teil) und der Hermes-Konfiguration mit den Dateien im Modell-Volume (migrate_voices_hermes)."""
    f = jc.CONF / "ui.json"
    ui = json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None
    if ui is not None:
        cur = ui.get("piper_voice") if isinstance(ui.get("piper_voice"), str) and ui.get("piper_voice") else jc.env("NUORB_VOICE")
        new = jc.voice_replacement(cur or "")
        if new:
            ui["piper_voice"] = new
            atomic_text(f, json.dumps(ui, indent=2, ensure_ascii=False) + "\n", 0o640)
            log(f"Voice {cur} is not licensed for commercial use - switched to {new}.")
            if jc.voice_replacement(jc.env("NUORB_VOICE")):
                log(f"Please remove NUORB_VOICE={jc.env('NUORB_VOICE')} from your .env (ignored from now on).")


def migrate_voices_hermes() -> None:
    """Hermes-Teil von migrate_voices: Stimme in config.yaml, Dateien im Modell-Volume (gehört hermes)."""
    cfg = DATA / "config.yaml"
    with contextlib.suppress(OSError):
        m = re.search(r"piper-voices/([A-Za-z0-9_\-]+)\.onnx|/voices/([A-Za-z0-9_\-]+)\.onnx", cfg.read_text(encoding="utf-8"))
        old = m and (m.group(1) or m.group(2))
        if old and jc.voice_replacement(old):
            new = jc.voice_replacement(old)
            code, out = hermes("config", "set", "tts.piper.voice", str(VOICES / f"{new}.onnx"))
            log(f"Hermes voice {old} -> {new}" + ("" if code == 0 else f" failed: {out[-200:]}"))
    for p in sorted(VOICES.glob("*.onnx*")):
        name = p.name.split(".onnx")[0]
        if jc.voice_replacement(name):
            p.unlink(missing_ok=True)
            log(f"Removed voice file {p.name} (not licensed for commercial use).")


def admin_module():
    """nuorb-admin/server.py als Modul (dieselbe Logik wie im Panel). Im Hermes-Teil mit privatem Zwischenordner als
    ADMIN_DATA: hermes kommt nicht in den Admin-Ordner von nuorb, und gemerkte Gehirn-Einstellungen landen dort, bis
    nuorb-finish sie übernimmt."""
    if "server" in sys.modules:
        return sys.modules["server"]
    os.environ.setdefault("NUORB_HOME", "/opt/nuorb/home")
    if os.environ.get("NUORB_FIRST_RUN_PART") == "hermes":
        os.environ["ADMIN_DATA"] = tempfile.mkdtemp(prefix="nuorb-first-run-")
    sys.path.insert(0, "/opt/nuorb/admin")
    import server as adm
    jc.admin_hooks(adm)
    return adm


def step(name: str, fn, *args) -> None:
    try:
        fn(*args)
    except Exception as exc:
        log(f"{name} failed: {exc.__class__.__name__}: {getattr(exc, 'detail', exc)}")


def ensure_tokens() -> None:
    adm = admin_module()
    adm.ensure_internal_token()   # legt auch mcp.token an (0640, Gruppe hermes), bevor Hermes den MCP-Server startet


def main_nuorb() -> None:
    """Als nuorb, ohne Fähigkeiten."""
    dirs_nuorb()
    jc.ensure_certs()
    step("Tokens", ensure_tokens)
    existing = MARK.exists()
    step("Tool mode", ensure_tools_file, existing)
    step("Brain settings (lan-ollama)", migrate_ollama_brain)
    step("Voices (ui.json)", migrate_voices)
    step("Persona", upgrade_persona)
    log(f"NuOrb part ready. Home CA fingerprint: {jc.ca_fingerprint() or '(own certificate)'}")


def main_hermes(out) -> None:
    """Als hermes, ohne Fähigkeiten. out: Strom für das Ergebnis (fd 3), gelesen von nuorb-finish."""
    result: dict = {"first_config": False}
    dirs_hermes()
    api_key()
    step("Ollama entry", migrate_ollama_provider)
    if not MARK.exists():
        result["first_config"] = True
        step("Base configuration", first_config, result)
    step("Voices (Hermes)", migrate_voices_hermes)
    step("MCP \"nuorb\"", ensure_mcp)
    step("Smart home", ensure_smarthome)
    step("Weather", ensure_weather)
    step("Tool safety rules", ensure_policy)   # nach allen MCP-Einträgen
    if out is not None:
        out.write(json.dumps(result, ensure_ascii=False) + "\n")
        out.flush()
    log("Hermes part ready.")


UI_FIELDS = {"mode", "persona", "piper_voice", "length_scale", "features_zuhause", "features_geraet", "lang",
             "brain_mode", "brain_model", "brain_model_remote"}


def _clean(d, depth: int = 0):
    """Nur einfache JSON-Werte übernehmen (Text begrenzt), keine tiefen Strukturen."""
    if isinstance(d, (bool, int, float)) or d is None:
        return d
    if isinstance(d, str):
        return d[:4000]
    if isinstance(d, dict) and depth < 3:
        return {str(k)[:60]: _clean(v, depth + 1) for k, v in list(d.items())[:40]}
    return None


def main_finish(raw: str) -> None:
    """Als nuorb: Ergebnis des Hermes-Teils prüfen und nur beim ersten Start in den NuOrb-Bereich übernehmen. Der Inhalt
    kommt von hermes und wird wie Inhalt von hermes behandelt (nur bekannte Felder, nur einfache Werte)."""
    try:
        res = json.loads(raw[:1 << 20] or "{}")
    except ValueError:
        log("Hermes part: no valid result, nothing taken over.")
        return
    if not isinstance(res, dict) or not res.get("first_config") or MARK.exists():
        return
    adm = admin_module()
    ui_raw = res.get("ui")
    ui = ui_raw if isinstance(ui_raw, dict) else {}
    ui = {k: _clean(v) for k, v in ui.items() if k in UI_FIELDS}
    if ui:
        cur = adm.read_ui_settings()
        adm.atomic_write(jc.CONF / "ui.json", json.dumps({**cur, **ui}, indent=2, ensure_ascii=False) + "\n", 0o600)
    if isinstance(res.get("brain_saved"), dict):
        adm.save_brain_saved(_clean(res["brain_saved"]))
    if isinstance(res.get("setup_done"), dict):
        jc._write_json(jc.CONF / "setup-done.json", _clean(res["setup_done"]))
    mark = res.get("mark") if isinstance(res.get("mark"), dict) else {"time": jc.now_iso()}
    jc._write_json(MARK, _clean(mark))
    log(f"Base configuration done (language {ui.get('lang', jc.lang())}, voice {ui.get('piper_voice', voice_name())}).")


def main(argv: list[str]) -> int:
    part = argv[1] if len(argv) > 1 else ""
    if part not in ("nuorb", "hermes", "nuorb-finish"):
        # bis v0.7.7 ohne Argument (als nuorb mit Fähigkeiten): jetzt den Teil zum eigenen Benutzer wählen
        part = "hermes" if (jc.user_ids(jc.HERMES_USER) or (None,))[0] == os.geteuid() else "nuorb"
        log(f"first_run.py without part: running the {part} part (v0.7.8: nuorb, hermes, nuorb-finish)")
    os.environ["NUORB_FIRST_RUN_PART"] = part
    if part == "nuorb":
        main_nuorb()
    elif part == "hermes":
        try:
            out = os.fdopen(3, "w", encoding="utf-8")
        except OSError:
            out = None
        main_hermes(out)
    else:
        main_finish(sys.stdin.read(1 << 20))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
