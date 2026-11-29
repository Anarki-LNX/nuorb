#!/usr/bin/env python3
"""NuOrb-Server (Docker): Coding-Gateway als eigener Benutzer hermescode (PK2-Kern, Review S9, coding-sandbox.md §6).

Warum: Im PoC lief das Coding-Gateway als hermes mit HERMES_HOME unter /opt/data. Dann kann der Policy-Dienst Coding
und Sprache nicht trennen (beide uid hermes), ein erweitertes Sprach-Terminal könnte Coding-Konfiguration und
Sandbox-Schlüssel ändern, und der Rückweg sync_back der Sandbox schriebe in Dateien desselben Benutzers. Darum:

  * Benutzer hermescode (eigene uid, nicht in den Gruppen hermes oder nuorb), HERMES_HOME /opt/coding/home in einem
    eigenen Volume (nur im Sandbox-Overlay, docker/sandbox/compose.sandbox.yaml). hermes kann /opt/coding nicht lesen.
  * Der Policy-Dienst erkennt hermescode am SO_PEERCRED (eigener Hook-Socket /run/nuorb-policy-coding) und entscheidet
    im Modus „coding“: nur file/terminal/todo (laufen per ssh in der Sandbox), nie Heimnetz, MCP, NuOrb-Werkzeuge.
  * Bei jedem Start (nuorb-init, als root, nur über Deskriptoren): config.yaml aus der festen Vorlage (nur model und
    providers werden aus der alten Datei übernommen), .env mit eigenem API-Schlüssel, Hook-Zustimmung, Skills-Ordner
    root-eigen und LEER (sync_back hat dann keinen Schreibweg zurück, coding-sandbox.md §6, im Lauf nachgewiesen),
    Cache und Profile beiseite (nichts gelöscht, quarantine/<Zeit>/).
  * Vor dem Start des Gateways (als hermescode) prüft `guard` die Erlaubnisliste (config_problems) und den Zustand.

Aufbau von /opt/coding (Einhängepunkt root 0711: nur durchgehen, hermes sieht nicht einmal die Namen):
  home/                  hermescode 0700  HERMES_HOME (Hermes schreibt Sitzungen, state.db, Protokolle)
    config.yaml .env shell-hooks-allowlist.json   hermescode 0600, bei jedem Start neu geschrieben
    skills/              root 0755, leer
  ssh/                   root:hermescode 0750   sandbox-ed25519 root:hermescode 0640 (ssh akzeptiert das, weil die Datei
                         nicht dem eigenen Benutzer gehört), sandbox-ed25519.pub 0644
  gateway/               root:nuorb 0750   api.key root:nuorb 0640 (für tasks_api coding_key_file; hermescode kann ihn
                         nicht ersetzen und so die Aufgabenverwaltung nicht auf einen fremden Schlüssel lenken)
  quarantine/            root 0700   Beiseitegelegtes

Aufruf:  nuorb_coding.py prepare   (root, aus nuorb-init, nur wenn das Overlay aktiv ist)
         nuorb_coding.py guard     (hermescode, im s6-Dienst nuorb-coding-gw vor „hermes gateway run“)
         nuorb_coding.py token     (hermescode, im run-Skript: Proxy-Token auf stdout für PROXY_KEY_ENV)
         nuorb_coding.py enabled   (Exit 0, wenn das Overlay aktiv ist)
"""
from __future__ import annotations

import errno
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nuorb_fsops as fs  # noqa: E402

ROOT = os.environ.get("NUORB_CODING_ROOT", "/opt/coding")
USER = os.environ.get("NUORB_CODING_USER", "hermescode")
PORT = 8643
SANDBOX_HOST, SANDBOX_USER, WORKSPACE = "nuorb-sandbox", "coder", "/workspace"
POLICY_SOCKET = "/run/nuorb-policy-coding/policy.sock"
READY_MARK = "coding-ready"          # /run/nuorb/coding-ready: der s6-Dienst startet nur damit
POLICY_CMD = "/opt/nuorb/venv/bin/python -I /opt/nuorb/app/nuorb_policy.py"
ALLOWED_TOOLSETS = frozenset({"file", "terminal", "todo"})
ACTIVE_PLATFORMS = ("api_server", "cli")
PLATFORMS = ("api_server", "cli", "cron", "telegram", "discord", "slack", "whatsapp", "whatsapp_cloud", "signal",
             "bluebubbles", "email", "mattermost", "matrix", "dingtalk", "feishu", "wecom", "wecom_callback", "weixin",
             "qqbot", "webhook")
# Lokal im NuOrb-Container laufend: aus (zweite Schicht zum Modus „coding“ im Policy-Dienst). Nicht die Sammel-
# Toolsets coding/debugging (die nähmen file und terminal mit, coding-sandbox.md §9).
DISABLED_TOOLSETS = ("web", "search", "x_search", "browser", "vision", "image_gen", "code_execution", "delegation",
                     "cronjob", "memory", "skills", "session_search", "connections", "computer_use", "kanban", "tts",
                     "video", "video_gen", "discord", "discord_admin")
# Hermes-Ordner im Coding-Profil, deren Inhalt die Sandbox per sync_back schreiben könnte oder die Profile/Ausführung
# ohne Werkzeugaufruf bringen: bei jedem Start beiseite (cache wird neu und leer angelegt, skills root-eigen und leer)
SET_ASIDE = ("cache", "document_cache", "image_cache", "audio_cache", "video_cache", "browser_screenshots",
             "web_cache", "delegation_cache", "profiles", "active_profile", "plugins", "hooks", ".ssh", "scripts",
             "installs", ".local", "skills")
MAX_YAML = 1 << 20
# Umgebungsnamen, die nach Zugangsdaten aussehen: im Coding-Gateway nicht erlaubt (das run-Skript nimmt sie heraus),
# sonst fände Hermes' Anbieter-Erkennung Schlüssel an den Proxy vorbei. Nur PROXY_KEY_ENV bleibt.
SECRET_ENV = ("API_KEY", "_TOKEN", "SECRET", "PASSWORD", "_AUTH", "APIKEY", "ACCESS_KEY")
# LLM nur über den NuOrb-Proxy (nuorb_llmproxy.py, nuorb, 127.0.0.1:LLMPROXY_PORT). Token: Übergabedatei des Proxys
# (0640 nuorb:hermescode), liest das run-Skript ALS hermescode in genau diese Variable (P1: an den Eintragsnamen
# gebunden, nuorb_common.endpoint_key_env("nuorb-proxy")). Kein anderer Anbieter, kein Fallback, keine Hilfsmodelle.
PROXY_PROVIDER = "nuorb-proxy"
PROXY_URL = f"http://127.0.0.1:{int(os.environ.get('LLMPROXY_PORT') or 8650)}/v1"
PROXY_KEY_ENV = "NUORB_EP_NUORB_PROXY_API_KEY"
PROXY_ROLES = ("coding", "architecture", "tests", "docs")
PROXY_MODEL = "nuorb/coding"
HANDOFF_DIR = os.environ.get("NUORB_LLMPROXY_OUT") or (os.environ.get("NUORB_STATE_ROOT", "/opt/nuorb-state")
                                                       + "/llmproxy-out")
TOKEN_NAME = "coding.token"
TOKEN_RE = re.compile(r"nuorbp_[A-Za-z0-9_-]{20,200}")
BLOCKED_MARK = "coding-blocked"      # /run/nuorb/coding-blocked: Grund, warum das Coding-Gateway nicht läuft


@dataclass
class CodingIds:
    root: int = 0
    code: int = 10020
    code_g: int = 10020
    nuorb_g: int = 10010

    @classmethod
    def from_system(cls) -> "CodingIds":
        import grp
        import pwd
        pw = pwd.getpwnam(USER)
        return cls(0, pw.pw_uid, pw.pw_gid, grp.getgrnam("nuorb").gr_gid)


def log(msg: str) -> None:
    print(f"[nuorb-coding] {msg}", flush=True)


def enabled(env=os.environ, root: str = ROOT) -> bool:
    """Sandbox-Overlay aktiv: NUORB_CODING=1 (setzt compose.sandbox.yaml) UND /opt/coding ist ein eigenes Volume."""
    return env.get("NUORB_CODING") == "1" and fs.is_mountpoint(root)


# ------------------------------------------------------------------ Konfiguration (Vorlage und Erlaubnisliste)
def _model_part(old) -> dict:
    """Modell nur über den NuOrb-Proxy. Aus der alten Datei bleibt allein die gewählte Rolle (nuorb/<rolle>)."""
    default = PROXY_MODEL
    m = old.get("model") if isinstance(old, dict) else None
    if isinstance(m, dict) and m.get("default") in tuple(f"nuorb/{r}" for r in PROXY_ROLES):
        default = m["default"]
    return {"model": {"provider": f"custom:{PROXY_PROVIDER}", "default": default, "base_url": PROXY_URL},
            "providers": {PROXY_PROVIDER: {"name": "NuOrb", "api": PROXY_URL, "key_env": PROXY_KEY_ENV}}}


def render_config(old=None) -> dict:
    """Coding-config.yaml: feste Vorlage, LLM nur über den Proxy (aus old bleibt nur die Rolle)."""
    cfg = {
        **_model_part(old),
        "terminal": {"backend": "ssh", "ssh_host": SANDBOX_HOST, "ssh_user": SANDBOX_USER, "ssh_port": 22,
                     "ssh_key": f"{ROOT}/ssh/sandbox-ed25519", "cwd": WORKSPACE, "timeout": 180, "persistent_shell": True,
                     "degraded_mode": "warn", "env_passthrough": [], "credential_files": [],
                     "sync_back_max_bytes": 1048576},
        "platform_toolsets": {p: (sorted(ALLOWED_TOOLSETS) if p in ACTIVE_PLATFORMS else []) for p in PLATFORMS},
        "agent": {"disabled_toolsets": list(DISABLED_TOOLSETS)},
        "mcp_servers": {},
        "plugins": {"enabled": []},
        "skills": {"inline_shell": False, "external_dirs": []},
        "cron": {"allow_agent_scheduling": False},
        "gateway": {"multiplex_profiles": False, "auto_multiplex_migration": False},
        "delegation": {"worktree_isolation": False},
        "security": {"allow_lazy_installs": False},
        "hooks_auto_accept": False,
        "quick_commands": {},
        "approvals": {"mode": "manual", "cron_mode": "deny", "unattended_mode": "deny", "single_query_mode": "deny"},
        "hooks": {"pre_tool_call": [{"matcher": ".*", "command": f"{POLICY_CMD} pre", "timeout": 10,
                                     "fail_closed": True}],
                  "post_tool_call": [{"matcher": ".*", "command": f"{POLICY_CMD} post", "timeout": 10}]},
    }
    return cfg


def config_problems(cfg) -> list[str]:
    """Erlaubnisliste für die Coding-config.yaml (Guard). Leer = darf starten."""
    if not isinstance(cfg, dict):
        return ["config.yaml is empty or not a mapping"]
    out: list[str] = []

    def d(k) -> dict:
        v = cfg.get(k)
        return v if isinstance(v, dict) else {}

    # LLM: genau der NuOrb-Proxy, nichts sonst (kein Fallback, keine Hilfsmodelle mit eigenem Anbieter)
    m = cfg.get("model")
    if not isinstance(m, dict) or m.get("provider") != f"custom:{PROXY_PROVIDER}" \
            or m.get("default") not in tuple(f"nuorb/{r}" for r in PROXY_ROLES) \
            or str(m.get("base_url", PROXY_URL)).rstrip("/") != PROXY_URL or "api_key" in m:
        out.append(f"model must be custom:{PROXY_PROVIDER} with nuorb/<role> (LLM only through the NuOrb proxy)")
    pv = cfg.get("providers")
    want_p = {PROXY_PROVIDER: {"name": "NuOrb", "api": PROXY_URL, "key_env": PROXY_KEY_ENV}}
    if pv != want_p:
        out.append(f"providers must be exactly {PROXY_PROVIDER} -> {PROXY_URL} with key_env {PROXY_KEY_ENV}")
    for k in ("fallback_providers", "fallback_model", "custom_providers", "auxiliary", "delegation_model"):
        if cfg.get(k) not in (None, [], {}):
            out.append(f"{k} must not be set (only the NuOrb proxy)")
    if isinstance(d("delegation").get("provider"), str) or d("delegation").get("base_url"):
        out.append("delegation must not name its own provider")
    t = d("terminal")
    want = {"backend": "ssh", "ssh_host": SANDBOX_HOST, "ssh_user": SANDBOX_USER, "ssh_key": f"{ROOT}/ssh/sandbox-ed25519"}
    for k, v in want.items():
        if t.get(k) != v:
            out.append(f"terminal.{k} must be {v!r} (only ssh to the sandbox, no local shell)")
    for k in ("env_passthrough", "credential_files"):
        if t.get(k) not in ([], None):
            out.append(f"terminal.{k} must be empty")
    cwd = t.get("cwd")
    if not isinstance(cwd, str) or not (cwd == WORKSPACE or cwd.startswith(WORKSPACE + "/")) or ".." in cwd:
        out.append(f"terminal.cwd must be inside {WORKSPACE}")
    if t.get("docker_mount_cwd_to_workspace") or t.get("ssh_proxy_command") or t.get("ssh_options"):
        out.append("terminal: no extra ssh/docker options")
    pt = cfg.get("platform_toolsets")
    if not isinstance(pt, dict):
        out.append("platform_toolsets missing")
    else:
        for p, v in pt.items():
            sets = v if isinstance(v, list) else None
            if sets is None:
                out.append(f"platform_toolsets.{p} must be a list")
            elif not set(map(str, sets)) <= ALLOWED_TOOLSETS:
                out.append(f"platform_toolsets.{p}: only {sorted(ALLOWED_TOOLSETS)} ({sorted(set(map(str, sets)) - ALLOWED_TOOLSETS)})")
            elif sets and p not in ACTIVE_PLATFORMS:
                out.append(f"platform_toolsets.{p} must be empty (only {', '.join(ACTIVE_PLATFORMS)})")
        missing = [p for p in PLATFORMS if p not in pt]
        if missing:
            out.append(f"platform_toolsets without {', '.join(missing[:5])} (every platform explicitly)")
    dis = d("agent").get("disabled_toolsets")
    if not isinstance(dis, list) or not set(DISABLED_TOOLSETS) <= set(map(str, dis)):
        out.append("agent.disabled_toolsets is missing NuOrb's coding blocks")
    if cfg.get("mcp_servers") not in ({}, None):
        out.append("mcp_servers must be empty (no MCP in the coding profile)")
    pl = d("plugins")
    if pl.get("enabled") not in ([], None):
        out.append("plugins.enabled must be empty")
    if set(map(str, pl.get("disabled") or [])) & {"nuorb_guard", "nuorb-guard"}:
        out.append("the nuorb_guard plugin must not be disabled")
    sk = d("skills")
    if sk.get("inline_shell") is not False or sk.get("external_dirs") not in ([], None):
        out.append("skills.inline_shell must be false and skills.external_dirs empty")
    if d("cron").get("allow_agent_scheduling") is not False:
        out.append("cron.allow_agent_scheduling must be false")
    gw = d("gateway")
    if gw.get("multiplex_profiles") is not False or gw.get("auto_multiplex_migration") is not False:
        out.append("gateway.multiplex_profiles and auto_multiplex_migration must be false")
    if d("delegation").get("worktree_isolation"):
        out.append("delegation.worktree_isolation must be off")
    if d("security").get("allow_lazy_installs"):
        out.append("security.allow_lazy_installs must be off")
    if cfg.get("hooks_auto_accept"):
        out.append("hooks_auto_accept must be off")
    if cfg.get("quick_commands") not in ({}, None):
        out.append("quick_commands must be empty")
    ap = d("approvals")
    if ap.get("mode") != "manual" or any(ap.get(k) != "deny" for k in ("cron_mode", "unattended_mode", "single_query_mode")):
        out.append("approvals: mode manual, cron_mode/unattended_mode/single_query_mode deny")
    hooks = d("hooks")
    for ev, arg in (("pre_tool_call", "pre"), ("post_tool_call", "post")):
        hs = hooks.get(ev)
        if not isinstance(hs, list) or len(hs) != 1 or not isinstance(hs[0], dict) \
                or hs[0].get("command") != f"{POLICY_CMD} {arg}" or str(hs[0].get("matcher", ".*")) != ".*" \
                or (arg == "pre" and hs[0].get("fail_closed") is not True):
            out.append(f"hooks.{ev}: exactly the NuOrb policy hook ({arg}{', fail_closed' if arg == 'pre' else ''}, matcher .*)")
    other = [k for k in hooks if k not in ("pre_tool_call", "post_tool_call")]
    if other:
        out.append(f"hooks: no other hooks ({', '.join(map(str, other[:5]))})")
    return out


def _yaml_dump(cfg: dict) -> bytes:
    import yaml  # type: ignore[import-untyped]
    return ("# NuOrb: Coding-Profil, bei jedem Start neu geschrieben (nuorb_coding.py). Nur model/providers bleiben.\n"
            + yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)).encode()


def _yaml_load(raw: bytes | None):
    if not raw:
        return None
    import yaml  # type: ignore[import-untyped]
    try:
        return yaml.safe_load(raw.decode("utf-8"))
    except Exception:   # noqa: BLE001 (kaputte Datei: Vorlage ohne model)
        return None


def hook_allowlist() -> bytes:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    return json.dumps({"approvals": [{"event": ev, "command": f"{POLICY_CMD} {a}", "approved_at": now,
                                      "script_mtime_at_approval": None}
                                     for ev, a in (("pre_tool_call", "pre"), ("post_tool_call", "post"))]},
                      indent=1).encode()


# ------------------------------------------------------------------ Vorbereitung (root, nur Deskriptoren)
def _keygen(tmpdir_fd: int) -> tuple[bytes, bytes]:
    """ed25519-Paar mit ssh-keygen in einem root-eigenen Ordner (über /proc/self/fd, kein Pfad in fremder Hand)."""
    d = f"/proc/self/fd/{tmpdir_fd}"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "nuorb-coding", "-f", f"{d}/k"], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30,
                   pass_fds=(tmpdir_fd,))   # gleiche Nummer im Kindprozess, sonst zeigt /proc/self/fd/N ins Leere
    priv, pub = fs.read_at(tmpdir_fd, "k", 1 << 16), fs.read_at(tmpdir_fd, "k.pub", 1 << 16)
    for n in ("k", "k.pub"):
        os.unlink(n, dir_fd=tmpdir_fd)
    if not priv or not pub:
        raise OSError(errno.EIO, "ssh-keygen gave no key")
    return priv, pub


def _quarantine(base: int, ids: CodingIds, stamp: str) -> int:
    q = fs.mkdir_at(base, "quarantine", 0o700, ids.root, ids.root)
    try:
        return fs.mkdir_at(q, stamp, 0o700, ids.root, ids.root)
    finally:
        os.close(q)


def _empty(dfd: int) -> bool:
    with os.scandir(dfd) as it:
        return not any(True for _ in it)


def policy_run_dir(ids: CodingIds, run: str = "/run") -> None:
    """Ordner des Hook-Sockets für hermescode (nuorbpol:hermescode 0750): nur hermescode verbindet sich, nicht hermes.
    Vor dem Start des Policy-Dienstes (nuorb-init)."""
    import pwd
    rfd = fs.open_dir(run, trusted={0})
    try:
        pol = pwd.getpwnam("nuorbpol").pw_uid
        os.close(fs.mkdir_at(rfd, "nuorb-policy-coding", 0o750, pol, ids.code_g))
    finally:
        os.close(rfd)


def prepare(ids: CodingIds | None = None, root: str = ROOT, keygen=_keygen) -> list[str]:
    """Aufbau von /opt/coding bei jedem Start (siehe Moduldoku). Gibt Meldungen zurück; OSError bei Fehlern."""
    ids = ids or CodingIds.from_system()
    notes: list[str] = []
    base = fs.open_dir(root)
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    qfd: int | None = None
    try:
        st = os.fstat(base)
        if (st.st_uid, st.st_gid) != (ids.root, ids.root):
            os.fchown(base, ids.root, ids.root)
        if stat.S_IMODE(st.st_mode) != 0o711:
            os.fchmod(base, 0o711)   # durchgehen ja (nuorb zu gateway/, hermescode zu home/), auflisten nein
        # Ordner (ein Symlink oder eine Datei an der Stelle ist ein Fehler, fs.mkdir_at)
        home = fs.mkdir_at(base, "home", 0o700, ids.code, ids.code_g)
        sshd = fs.mkdir_at(base, "ssh", 0o750, ids.root, ids.code_g)
        gwd = fs.mkdir_at(base, "gateway", 0o750, ids.root, ids.nuorb_g)
        try:
            # 1. Beiseite: alles, was sync_back schreiben kann oder Ausführung/Profile bringt (nichts gelöscht)
            for name in SET_ASIDE:
                try:
                    est = os.stat(name, dir_fd=home, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                want = {"skills": (ids.root, 0o755), "cache": (ids.code, 0o700)}.get(name)
                if want and stat.S_ISDIR(est.st_mode) and (est.st_uid, stat.S_IMODE(est.st_mode)) == want:
                    sfd = fs.open_dir(name, dir_fd=home)
                    try:
                        if _empty(sfd):
                            continue   # schon richtig
                    finally:
                        os.close(sfd)
                if qfd is None:
                    qfd = _quarantine(base, ids, stamp)
                os.rename(name, name, src_dir_fd=home, dst_dir_fd=qfd)
                notes.append(f"home/{name} set aside to quarantine/{stamp}/{name} (nothing deleted)")
            # 2. Skills root-eigen und leer, Cache leer für hermescode
            os.close(fs.mkdir_at(home, "skills", 0o755, ids.root, ids.root))
            os.close(fs.mkdir_at(home, "cache", 0o700, ids.code, ids.code_g))
            # 3. Gateway-Schlüssel (bleibt über Neustarts), für nuorb lesbar; .env des Profils mit demselben Schlüssel
            raw = None
            try:
                raw = fs.read_at(gwd, "api.key", 4096)
            except OSError:
                raw = None
            key = (raw or b"").decode("ascii", "replace").strip().removeprefix("API_SERVER_KEY=")
            if len(key) < 32 or not key.replace("-", "").replace("_", "").isalnum():
                key = secrets.token_urlsafe(32)
                notes.append("new API key for the coding gateway")
            fs.write_at(gwd, "api.key", f"API_SERVER_KEY={key}\n".encode(), 0o640, ids.root, ids.nuorb_g)
            env = (f"API_SERVER_ENABLED=true\nAPI_SERVER_HOST=127.0.0.1\nAPI_SERVER_PORT={PORT}\n"
                   f"API_SERVER_KEY={key}\n").encode()
            fs.write_at(home, ".env", env, 0o600, ids.code, ids.code_g)
            # 4. config.yaml neu (nur model/providers aus der alten), Hook-Zustimmung
            try:
                old = _yaml_load(fs.read_at(home, "config.yaml", MAX_YAML))
            except OSError:
                old = None
                notes.append("old config.yaml not readable (symlink or special file), model settings not kept")
            fs.write_at(home, "config.yaml", _yaml_dump(render_config(old)), 0o600, ids.code, ids.code_g)
            fs.write_at(home, "shell-hooks-allowlist.json", hook_allowlist(), 0o600, ids.code, ids.code_g)
            # 5. ssh-Schlüssel der Sandbox-Verbindung: einmal erzeugen, root-eigen, für hermescode nur lesbar
            try:
                have = fs.read_at(sshd, "sandbox-ed25519", 1 << 16)
            except OSError:
                have = None
            if not have:
                tfd = fs.mkdir_at(base, f".keygen-{secrets.token_hex(4)}", 0o700, ids.root, ids.root)
                try:
                    priv, pub = keygen(tfd)
                finally:
                    os.close(tfd)
                    for n in os.listdir(base):
                        if n.startswith(".keygen-"):
                            fs.remove_tree_at(base, n)
                fs.write_at(sshd, "sandbox-ed25519.pub", pub, 0o644, ids.root, ids.root)
                fs.write_at(sshd, "sandbox-ed25519", priv, 0o640, ids.root, ids.code_g)
                notes.append(f"new ssh key for the sandbox: {root}/ssh/sandbox-ed25519.pub (authorized_keys of the sandbox)")
            else:
                fs.fix_file_at(sshd, "sandbox-ed25519", owner=ids.root, uid=ids.root, gid=ids.code_g, mode=0o640)
        finally:
            for fd in (home, sshd, gwd):
                os.close(fd)
    finally:
        os.close(base)
        if qfd is not None:
            os.close(qfd)
    return notes


# ------------------------------------------------------------------ Guard (als hermescode vor dem Start)
def state_problems(root: str = ROOT, uid: int | None = None, root_uid: int = 0) -> list[str]:
    uid = os.geteuid() if uid is None else uid
    out = []
    home = Path(root) / "home"
    try:
        st = os.lstat(home)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid or stat.S_IMODE(st.st_mode) & 0o077:
            out.append(f"{home} must be a directory of uid {uid} without group/other access")
    except OSError as exc:
        return [f"{home} not usable ({exc.__class__.__name__})"]
    try:
        st = os.lstat(home / "skills")
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != root_uid or stat.S_IMODE(st.st_mode) & 0o022:
            out.append("skills/ must be a root-owned directory (no write path back from the sandbox)")
        else:
            with os.scandir(home / "skills") as it:
                if any(True for _ in it):
                    out.append("skills/ must be empty")
    except OSError as exc:
        out.append(f"skills/ not checkable ({exc.__class__.__name__})")
    for n in ("profiles", "active_profile", "plugins", ".ssh"):
        if os.path.lexists(home / n):
            out.append(f"home/{n} must not exist")
    try:
        allow = json.loads((home / "shell-hooks-allowlist.json").read_text(encoding="utf-8")).get("approvals") or []
    except (OSError, ValueError, AttributeError):
        allow = []
    for ev, a in (("pre_tool_call", "pre"), ("post_tool_call", "post")):
        if not any(isinstance(e, dict) and e.get("event") == ev and e.get("command") == f"{POLICY_CMD} {a}" for e in allow):
            out.append(f"policy hook {a} not in shell-hooks-allowlist.json")
    return out


def read_token(out_dir: str | None = None) -> str:
    """Proxy-Token aus der Übergabedatei (ohne Symlink-Folgen, Format geprüft). ValueError mit Grund."""
    out_dir = out_dir or HANDOFF_DIR
    try:
        dfd = fs.open_dir(out_dir)
        try:
            raw = fs.read_at(dfd, TOKEN_NAME, 4096)
        finally:
            os.close(dfd)
    except OSError as exc:
        raise ValueError(f"LLM proxy token not readable ({exc.__class__.__name__})") from None
    tok = (raw or b"").decode("ascii", "replace").strip()
    if not raw:
        raise ValueError(f"no LLM proxy token for the coding gateway ({out_dir}/{TOKEN_NAME}). Issue one in the admin "
                         "panel (AI access, hand over to the coding gateway) or restart NuOrb")
    if not TOKEN_RE.fullmatch(tok):
        raise ValueError(f"{out_dir}/{TOKEN_NAME} does not look like a NuOrb proxy token")
    return tok


def guard(root: str = ROOT, env=os.environ, check_service: bool = True) -> list[str]:
    out = []
    if os.geteuid() == 0:
        return ["guard must run as the coding user, not root"]
    if env.get("HERMES_HOME") != f"{root}/home":
        out.append(f"HERMES_HOME must be {root}/home")
    if env.get("NUORB_POLICY_SOCKET") != POLICY_SOCKET:
        out.append(f"NUORB_POLICY_SOCKET must be {POLICY_SOCKET} (policy mode coding by SO_PEERCRED)")
    try:
        raw = (Path(root) / "home/config.yaml").read_bytes()
        if len(raw) > MAX_YAML:
            raise ValueError("too large")
        import yaml  # type: ignore[import-untyped]
        cfg = yaml.safe_load(raw.decode("utf-8"))
    except Exception as exc:   # noqa: BLE001
        return out + [f"config.yaml not readable ({exc.__class__.__name__})"]
    out += config_problems(cfg)
    out += state_problems(root)
    try:
        read_token()
    except ValueError as exc:
        out.append(str(exc))
    leaked = sorted(k for k in env if k != PROXY_KEY_ENV and any(x in k.upper() for x in SECRET_ENV))
    if leaked:
        out.append(f"provider secrets in the environment ({', '.join(leaked[:5])}): only the NuOrb proxy token")
    import hermes_guard
    out += hermes_guard.env_problems(env)
    if check_service and (svc := hermes_guard.service_problem(POLICY_SOCKET)):
        out.append(svc)
    return out


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "enabled":
        return 0 if enabled() else 1
    if cmd == "prepare":
        if os.geteuid() != 0:
            log("prepare must run as root")
            return 2
        if not enabled():
            log("coding sandbox overlay not active (NUORB_CODING=1 and volume /opt/coding), nothing prepared")
            return 0
        try:
            ids = CodingIds.from_system()
            for n in prepare(ids):
                log(n)
            policy_run_dir(ids)
        except (OSError, KeyError) as exc:
            log(f"ERROR: coding profile not prepared ({exc.__class__.__name__}: {exc}); the coding gateway stays off")
            return 1
        fs.write_marker(READY_MARK, "1")
        return 0
    if cmd == "token":   # als hermescode im run-Skript: Token auf stdout (nie ins Protokoll)
        try:
            print(read_token())
        except ValueError as exc:
            log(f"NOT starting the coding gateway: {exc}")
            return 1
        return 0
    if cmd == "guard":
        found = guard()
        if found:
            log("NOT starting the coding gateway: " + "; ".join(found))
            return 1
        return 0
    print("usage: nuorb_coding.py prepare | guard | token | enabled", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
