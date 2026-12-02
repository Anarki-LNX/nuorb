# NuOrb

**Your own private AI assistant for Linux, self-hosted with Docker: talk to it, give it tasks and let it help with code.**

> **This is the development branch `work-next` (0.7.8-dev.2), not a release.** The newest release is **v0.7.7**. The one-line
> installers and the images tagged `latest` install v0.7.7, **without** the features marked 0.7.8 below. For 0.7.8 there are
> only **test images for amd64** (`0.7.8-dev.1`, and `0.7.8-dev.2` with the new Orb). You can [try them or build from source](INSTALL.md#6-build-from-source-or-install-manually).
> What works, what was tried in practice, test results, limits and the roadmap: **[STATUS.md](STATUS.md)** ·
> **[STATUS.de.md](STATUS.de.md)**.

**→ [Status and roadmap](STATUS.md) · [Install guide](INSTALL.md) · [Installationsanleitung](INSTALL.de.md) · [▶ Video tutorial](https://youtu.be/NO66dwKtCvg) · [▶ Video-Anleitung (DE)](https://youtu.be/xUsvfRHpvc8) · [Contributing](CONTRIBUTING.md) · [AI declaration](AI_DECLARATION.md)**. One command:
`curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/install.sh | bash`

Published image (v0.7.7, amd64 and arm64): `ghcr.io/anarki-lnx/nuorb` · also on [Docker Hub](https://hub.docker.com/r/anarkilnx/nuorb): `anarkilnx/nuorb`

**NuOrb** (say "Nu-Orb") is the assistant you get: on first start it introduces itself: *"My creator named me NuOrb.
If that's too complicated, just tell me what you'd like to call me"*. You can rename it any time ("From now on you're Max").
The NuOrb server is open source. It runs a complete voice assistant on your own hardware: an agent ([Hermes Agent](https://github.com/NousResearch/hermes-agent)),
a web UI with an animated orb, an admin panel, local speech recognition and local speech synthesis.
The "brain" is your own [Ollama](https://ollama.com) or another OpenAI-compatible server (e.g. on a gaming PC), the Claude API, or
both with a switch. You can also add other providers with your own API key. Audio is processed on your server. Your
conversations only go to a cloud model if you choose one. Tools such as web search or weather ask their services directly.

<p align="center">
  <img src="docs/screenshots/phone-voice-conversation.png" width="240" alt="Voice conversation">
  <img src="docs/screenshots/phone-confirmation-card.png" width="240" alt="Confirmation card before an action">
  <img src="docs/screenshots/phone-orb-local-commands.png" width="240" alt="Orb UI, idle">
</p>

---

## Get started in ~10 minutes

| Step | What |
|---|---|
| **1. Server** | Run the Docker container on any home server, VM or PC (amd64 or arm64): **[`docker/README.md`](docker/README.md)**, or use the ready-made **[Proxmox LXC](docs/proxmox.md)** |
| **2. Brain** | In the setup wizard choose your Ollama (≥ 64k context) and/or enter a Claude API key |
| **3. App** | Use any browser in your home network. The **NuOrb** Android app is not publicly released yet (Google Play planned) |
| **4. Pair** | Admin panel → *Pair device* → scan the QR code with the app. Done. |

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/install.sh | bash
# checks Docker and the firewall, asks 2-3 questions, starts NuOrb and shows the admin address + setup code
```

**Four ways to install** (what was tried with 0.7.8: [STATUS.md](STATUS.md#ways-to-install)):

| Way | For whom | How |
|---|---|---|
| **Installer** (Docker) | most people: any Linux machine, home server, VM or PC, amd64 or arm64 | one command, see below |
| **Build from source** (Docker) | people who want to try the development version 0.7.8, also with coding | `./install.sh --build`, see [INSTALL.md](INSTALL.md#6-build-from-source-or-install-manually) |
| **Docker Compose** (manual, without coding) | people who manage their containers with Compose themselves | `compose.yaml` + `.env`, see [INSTALL.md](INSTALL.md#6-build-from-source-or-install-manually) |
| **Proxmox LXC** | Proxmox VE users (amd64) who want NuOrb as its own container with `vzdump` backups | one command in the host shell or a ready-made template: **[docs/proxmox.md](docs/proxmox.md)**. Not verified with 0.7.8 |

The images can also come from Docker Hub: from 0.7.8 with `--registry dockerhub`. Released so far: only `nuorb` up to
v0.7.7. The coding images `nuorb-sandbox` and `nuorb-egress` exist only as the test versions `0.7.8-dev.1` and `0.7.8-dev.2` (amd64).

On Proxmox VE, in the host shell:

```bash
bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/nuorb-lxc.sh)"
```

**You need:** Docker with Compose v2 (not for the Proxmox LXC), ~4 GB free RAM, ~8 GB disk (coding and building need more, see [INSTALL.md](INSTALL.md)), internet once for the speech models (~530 MB),
and an Ollama or other OpenAI-compatible server or an [Anthropic API key](https://console.anthropic.com).
Phone and server in the same network, or connected via VPN (WireGuard, Tailscale). **Never expose the ports to the internet.**

### Features

- **Talk to it**: tap to talk with automatic end-of-speech detection, or hold to talk; answers are spoken back.
- **Brain switch**: *local* (only your Ollama, nothing leaves your network), *auto* (Ollama, Claude as fallback), *remote* (Claude Haiku/Sonnet/Opus).
- **German and English**: full UI in both languages, speech recognition (NVIDIA Parakeet-TDT v3, on CPU), voices (Piper).
- **Your assistant, your name**: NuOrb greets you, learns your name and answers to whatever name you give it.
- **Safe by design**: confirmation cards before risky actions, pairing with certificate pinning, no telemetry.
- **Conversations, general tasks and project tasks (0.7.8)**: you always choose which one you want. General tasks run in
  the background without a project. Project tasks need a project, otherwise they are rejected.
- **Coding in a sandbox (0.7.8, optional)**: project tasks change files and run commands only in an isolated container. It has no
  way into your home network and reaches the internet only through a proxy with a fixed list. Cancelling a task also ends the
  command that is running. Your own projects cannot be copied into the sandbox in a supported way yet, see [STATUS.md](STATUS.md#features).
- **New admin panel (0.7.8)**: Standard mode for everyday use, Expert mode with all technical settings, and the Orb as a button,
  docked or large. The microphone stays off in the admin panel.
- **Settings in the admin panel**: model & fallback, persona, memory, skills, schedules, MCP servers (connect e.g. Home Assistant), keys, logs, backups.

**Upgrading from v0.3.x or older?** Since v0.4.0 the compose project, service and container are called `nuorb`.
Stop the old one with `docker compose -p nuorb down` (**without** `-v`), take the new `docker/compose.yaml`, then
`docker compose pull && docker compose up -d`. It keeps using your existing data volumes, so password and paired
devices stay. See [`docker/README.md`](docker/README.md#umstieg-von-einer-älteren-installation-bis-v06x).

**Status:** early development, details in [STATUS.md](STATUS.md). A custom wake word "Hey NuOrb" for the app is in training. See [`docker/README.md`](docker/README.md) for details, security notes and troubleshooting.

---

# NuOrb on an old Xiaomi phone (bonus for tinkerers)

Where this project started: an old **Xiaomi Mi 11 Lite 4G (`courbet`)**, wiped and reborn with
**NixOS and a mainline Linux 7.3 kernel**: no Android left. A `cage` kiosk shows only the NuOrb orb UI, it listens
for a **wake word** (openWakeWord, on-device) and executes device commands (Wi-Fi, reboot, brightness, volume)
only after a confirmation tap. **This part is specific to that phone model and wipes it. Read the safety notes.**

<p align="center">
  <img src="docs/screenshots/admin-voice-settings.png" width="720" alt="Admin panel, voice settings">
</p>

### What it does

- **Talk to it in German.** Push-to-talk (hold) or tap-to-talk (hands-free with end-of-speech detection).
  Answers are spoken back by a local Piper voice; the orb reacts to listening / thinking / speaking.
- **Local brain first.** [Hermes Agent](https://github.com/NousResearch/hermes-agent) on a small Debian LXC talks to
  [Ollama](https://ollama.com) on the gaming PC (Gemma 4 26B-A4B QAT, 64k context, on an RX 7800 XT 16 GB).
- **Brain switch: local / auto / remote.** *Local* = only Gemma, everything stays in the house. *Auto* = Gemma while
  the PC is on, otherwise Claude. *Remote* = Claude only (Haiku / Sonnet / Opus), the PC's GPU is freed. Switch from
  the phone (tap the badge, or say "NuOrb, wechsel auf Sonnet") or the admin panel, effective from the next question.
- **Device control with confirmation.** Wi-Fi on/off, reboot, power off, brightness, volume, screen on/off, via an
  MCP tool on the backend that only expresses the *intent*; the phone executes it locally after you tap "Ja" on a
  confirmation card (real touch required, synthetic clicks are ignored). Simple commands like "heller" / "Lautstärke
  30 Prozent" are matched locally in the UI without asking the LLM.
- **Admin web panel** (desktop/tablet): model & fallback, persona, memory, skills, schedules, MCP servers,
  approvals, API keys (masked), voice, phone status, services, logs, backups/undo for every change.
- **Survives being offline.** The phone keeps a local copy of the UI (`nuorb-shell`); without Wi-Fi it shows a
  "Wi-Fi on / reboot" emergency page and returns to NuOrb automatically.

### Architecture

```mermaid
flowchart LR
  subgraph Phone["Phone · Xiaomi Mi 11 Lite 4G (courbet), NixOS, kernel 7.3"]
    K["cage kiosk<br/>Epiphany web-app mode"] --> S["NuOrb shell :8770<br/>local UI copy + proxy"]
    S --> G["device service :8765<br/>Wi-Fi · reboot · brightness · volume · screen"]
    P["power key handler"] --> G
  end

  subgraph LXC["Debian LXC (Proxmox)"]
    UI["NuOrb UI :8443<br/>FastAPI · Piper TTS"]
    AD["NuOrb admin :8444<br/>admin panel"]
    H["Hermes Agent<br/>gateway + MCP tools"]
    STT["STT router 127.0.0.1:8178<br/>Parakeet-TDT v3 (sherpa-onnx)"]
    UI --> H
    UI --> STT
    UI -- "brain switch (loopback + token)" --> AD
    AD --> H
  end

  subgraph PC["Gaming PC"]
    O["Ollama :11434<br/>Gemma 4 26B · RX 7800 XT"]
  end

  C["Claude API<br/>(optional fallback / remote)"]

  S -- "HTTPS /api/*" --> UI
  H --> O
  H -.-> C
  AD -- "SSH forced command<br/>(status, reboot, brightness …)" --> G
```

Audio never leaves your network: recording happens on the phone, STT and TTS run on the LXC's CPU. Only in *auto*
(when the PC is off) or *remote* mode are the **text** transcripts sent to Anthropic.

### Hardware & software

| Part | What |
|---|---|
| Phone | Xiaomi Mi 11 Lite 4G (`courbet`, M2101K9AG), Snapdragon 732G (SM7150), Adreno 618, 6 GB RAM, 128 GB UFS |
| Phone OS | NixOS (unstable, `stateVersion 26.11`) via [ElXreno/nixos-courbet](https://github.com/ElXreno/nixos-courbet), kernel [ElXreno/linux](https://github.com/ElXreno/linux) branch `courbet-7.3` |
| Phone UI | `cage` Wayland kiosk + Epiphany (WebKitGTK) in web-app mode, PipeWire/WirePlumber |
| Backend | Proxmox LXC, Debian 13, 6 cores, 12 GB RAM; Python 3.13, FastAPI/uvicorn |
| Agent | [Hermes Agent](https://github.com/NousResearch/hermes-agent) (NousResearch, MIT), manual approvals |
| LLM (local) | [Ollama](https://ollama.com) on a Ryzen 9 5950X + Radeon RX 7800 XT 16 GB; Gemma 4 26B-A4B QAT, 64k ctx, ~33 tok/s |
| LLM (cloud, optional) | Claude Haiku / Sonnet / Opus via the Anthropic API |
| STT | NVIDIA Parakeet-TDT-0.6B-v3 (int8) via [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), ~1.5 s per 5 s utterance on CPU |
| TTS | [Piper](https://github.com/OHF-Voice/piper1-gpl) with the [Thorsten](https://www.thorsten-voice.de) voice `de_DE-thorsten-medium`, first audio after 45-240 ms |

### Status (honest)

**Works (tested on the device):**
- NixOS boots from `boot` + `userdata`; display, touch, buttons, speaker + microphone, GPU (with the zap shader),
  Wi-Fi, battery with a 60-80 % charge limit for 24/7 operation on a USB power supply.
- Kiosk comes up full-screen after every reboot (~55 s), NuOrb is the only UI.
- Voice loop speaker → mic → STT → Hermes → TTS, about 3 s for simple questions in local mode.
- Brain switch from phone and admin panel; Claude fallback when the PC is off.
- **Wake word** on the phone ([openWakeWord](https://github.com/dscripka/openWakeWord), RAM ring buffer only, nothing stored or sent before detection), tap-to-talk and a conversation mode (keeps listening after an answer).
- Confirmation cards for device actions (local patterns and the decline path tested on the device; the full
  reboot-through-the-card path is still in final testing).

**Work in progress / planned:**
- **Own voice:** recording tools and a 1000-sentence corpus are in `voice/`; a Piper fine-tune is in training.
- Device commands through Gemma without "thinking" are hit-and-miss (local pattern matching in the UI is the main path).
- Occasional `dpu frame done timeout` display hang observed once; suspend, modem/telephony, sensors untested.

### Repository layout

```
docker/    the self-hosted server as one container (start here)  → docker/README.md
  src/     server code of the voice UI, the admin panel, the STT router and the smart home tools
  app/     container start, setup and helpers around it, tests in docker/tests/
proxmox/   Proxmox VE LXC installer and template build  → docs/proxmox.md
nixos/     phone NixOS configuration (flake, kiosk, device service, restricted SSH entry)  → nixos/README.md
scripts/   helper scripts from the phone and LXC build (backend-*, handy-* = phone, sprache-* = voice, steuerung-* = control/MCP)
voice/     own-voice recording tools + sentence corpus (WIP)
website/   the project website
docs/      Proxmox guide, privacy notes, screenshots
```

Where each part of the code comes from and where to change it: **[SOURCES.md](SOURCES.md)**.
Comments and most docs inside the code are in German.

### Configuration

The Docker server needs no address configuration (see [`docker/.env.example`](docker/.env.example)). For the phone
and the helper scripts, all private LAN addresses were replaced by placeholders: `NUORB_SERVER_IP` (NuOrb server),
`PHONE_HOST`, `OLLAMA_HOST` (GPU PC), `PROXMOX_HOST`, `APT_CACHE_HOST`. See
**[`config.env.example`](config.env.example)** for where each one is used. Shell scripts read them from the
environment, for the phone build edit `nixos/site.nix`.

Nothing secret is in this repository. NuOrb creates its home CA and certificates itself, the admin password is set
on first login with a one-time code, API keys are entered in the admin panel.

### Phone build overview

> This is a hobby build log made reusable, not a one-click installer. Expect to adapt paths and names.

1. **Server:** install NuOrb with the installer, Docker Compose or the Proxmox LXC (see above).
2. **Phone:** unlock the bootloader, build and flash NixOS, see [`nixos/README.md`](nixos/README.md). Copy the home
   CA from `https://<server-ip>:8443/nuorb-ca.crt` to `nixos/nuorb-ca.crt` first. Later updates:
   `scripts/handy-deploy.sh` over Wi-Fi.

Up to v0.7.0 the repository also had the old manual LXC setup without Docker (`ui/`, `admin/`, deploy scripts and
systemd units). These were outdated copies of the code in `docker/src` and were removed in v0.7.1. They are still
in the [v0.7.0 tag](https://github.com/Anarki-LNX/nuorb/tree/v0.7.0) for reference.

### Safety notes: read before touching your phone

- **This wipes the phone.** `userdata` becomes the NixOS root filesystem, `boot` is overwritten and `dtbo` erased.
  Android will not start any more. Back up everything first, including the critical partitions such as `persist`,
  `modemst1/2`, `fsg`, `boot`, `dtbo`, `vbmeta*` (see `scripts/handy-backup.sh`). Keep them safe, they contain
  device-unique calibration data, and the original `boot`/`dtbo` are your way back.
- **Bootloader unlock** is required (Xiaomi's official unlock procedure with a Mi account and waiting period).
  Unlocking voids warranty-related trust states and erases data.
- **Anti-rollback:** this device reported anti-rollback index **3** (`fastboot getvar anti`). **Never flash a MIUI /
  HyperOS fastboot ROM with a lower rollback index**: that can hard-brick the phone. Check your own value first.
  The way back to Android is a ROM/firmware with index ≥ your device's.
- `fastboot boot` (RAM boot) does not work on courbet; testing means flashing.
- Proprietary firmware blobs (GPU zap shader, IPA, Wi-Fi/modem firmware) are **not** included; extract them from
  your own device.
- Ollama has no authentication. Do not expose port 11434 beyond the hosts that need it.
- Everything here is provided as-is, without warranty. You can brick your phone. Your responsibility.

## Credits & licenses

NuOrb's own code is [MIT](LICENSE). Every third-party component keeps its license; the full list with versions and
obligations is in **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)** and, inside the Docker image, in
`/usr/share/doc/nuorb/`. The most important points:

- [Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research: the agent and base image (MIT).
- [Piper](https://github.com/OHF-Voice/piper1-gpl) with eSpeak NG: text-to-speech, **GPL-3.0**. It runs inside the
  NuOrb container; whoever passes the image on must also pass on the GPL and its sources (links in the license file).
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (Apache-2.0) and NVIDIA
  [Parakeet-TDT-0.6B-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3): speech recognition, model under
  **CC-BY-4.0** (attribution).
- Voices from [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices):
  [Thorsten](https://www.thorsten-voice.de) by Thorsten Müller (German) and Joe from
  [OHF-Voice/voice-datasets](https://github.com/OHF-Voice/voice-datasets) (English), both CC0: free to use, also
  commercially.
- Orb shader noise: [webgl-noise](https://github.com/stegu/webgl-noise) by Ashima Arts and Stefan Gustavson (MIT).
- Fonts: [Inter](https://github.com/rsms/inter), [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono),
  [Space Grotesk](https://github.com/floriankarsten/space-grotesk): SIL OFL 1.1, license files in `ui/static/fonts/`.
- [Mozilla Common Voice](https://commonvoice.mozilla.org): German sentences for the voice corpus (CC0).
- Phone port: [ElXreno/nixos-courbet](https://github.com/ElXreno/nixos-courbet) and
  [ElXreno/linux](https://github.com/ElXreno/linux) (`courbet-7.3`), huge thanks; [NixOS](https://nixos.org),
  [cage](https://github.com/cage-kiosk/cage), [Epiphany / WebKitGTK](https://webkitgtk.org).
- Brains you connect yourself, [Ollama](https://ollama.com), llama.cpp, vLLM, LM Studio, the models you run there
  (e.g. Google [Gemma](https://ai.google.dev/gemma)) and [Claude](https://www.anthropic.com) by Anthropic, are not
  part of NuOrb; their own licenses and terms apply.

## License

Code: [MIT](LICENSE) © 2026 Anarki-LNX. Third-party files keep their own licenses (see
[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)).

## Disclaimer

The project was renamed to NuOrb. Old repository URLs redirect here; technical names such as the `NUORB_*`
settings, `/opt/nuorb` paths and the `nuorb_data` / `nuorb_models` volume names are kept so existing
installations keep working.
Xiaomi, Snapdragon, Claude, Gemma and other names are trademarks of their respective owners.

---

## Kurzfassung (Deutsch)

> **Das ist der Entwicklungs-Branch `work-next` (0.7.8-dev.2), kein Release.** Das neueste Release ist **v0.7.7**. Die Einzeiler und die
> veröffentlichten Images installieren v0.7.7, **ohne** die neuen Funktionen von 0.7.8. Für 0.7.8 gibt es nur **Testimages für
> amd64** (`0.7.8-dev.1`, und `0.7.8-dev.2` mit dem neuen Orb). Du kannst sie ausprobieren oder NuOrb
> [aus dem Quellcode bauen](INSTALL.de.md#6-aus-dem-quellcode-bauen-oder-von-hand-installieren). Was funktioniert, was praktisch geprüft ist,
> Testergebnisse, Grenzen und Roadmap: **[STATUS.de.md](STATUS.de.md)**.

**NuOrb** ist ein privater KI-Assistent für Linux zum Selbsthosten mit Docker (Proxmox, Heimserver oder PC): mit Agent,
Orb-Oberfläche, Admin-Panel, lokaler Spracherkennung und Sprachausgabe. Gedacht wird mit dem eigenen **Ollama** oder einem anderen
OpenAI-kompatiblen Server, mit **Claude** oder beidem (umschaltbar). Andere Anbieter gehen optional mit eigenem API-Schlüssel. Bedient
wird er im Browser im Heimnetz. Die **Android-App** ist noch nicht öffentlich erschienen (Play Store geplant).

**Neu in 0.7.8:** Verwaltung mit Standard- und Expertenmodus und Orb in drei Größen. **Gespräch**, **allgemeine Aufgabe** oder
**Projektaufgabe** wählst du immer selbst. **Coding** ist optional und läuft nur in einer abgeschotteten Sandbox ohne Weg ins
Heimnetz und mit kontrolliertem Internetzugriff. Ein Abbruch beendet auch den laufenden Befehl. Eigene Projekte lassen sich noch
nicht über einen unterstützten Weg in die Sandbox kopieren. Das Mikrofon in der Verwaltung bleibt aus. Der Assistent heißt **NuOrb** („Nu-Orb“), stellt sich beim ersten Start vor
(„Mein Schöpfer hat mich NuOrb getauft …“) und lässt sich jederzeit umbenennen. Container starten, Einrichtung im Admin-Panel, Smartphone per QR-Code koppeln. Fertig.
Umstieg von v0.3.x: `docker compose -p nuorb down` (ohne `-v`), neue `compose.yaml` holen, `docker compose up -d`. Daten bleiben.
Installation mit einem Befehl: `curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/latest/download/install.sh | bash -s -- --lang de`. Anleitung: [INSTALL.de.md](INSTALL.de.md).
Auf **Proxmox VE** gibt es NuOrb auch als fertiges LXC (Einzeiler in der Host-Shell oder Template zum Herunterladen): [docs/proxmox.de.md](docs/proxmox.de.md).

| Weg | Für wen |
|---|---|
| **Installationsskript** (Docker) | die meisten: jeder Linux-Rechner, Heimserver, VM oder PC |
| **Aus dem Quellcode bauen** (`./install.sh --build`) | wer die Entwicklungsversion 0.7.8 ausprobieren will, auch mit Coding |
| **Docker Compose** (von Hand, ohne Coding) | wer seine Container selbst mit Compose verwaltet |
| **Proxmox-LXC** | Nutzer von Proxmox VE (amd64), die einen eigenen CT mit `vzdump`-Sicherung wollen. Mit 0.7.8 nicht geprüft |

Images von Docker Hub gehen ab 0.7.8 mit `--registry dockerhub`. Freigegeben ist bisher nur `nuorb` bis v0.7.7. Testversionen für amd64: `0.7.8-dev.1` und `0.7.8-dev.2`, auch mit `nuorb-sandbox` und `nuorb-egress`. Als Release sind diese beiden
Images noch nicht veröffentlicht.

**Für Bastler:** Das Projekt begann mit einem alten **Xiaomi Mi 11 Lite 4G**, auf dem jetzt **NixOS** läuft und
NuOrb die einzige Oberfläche ist (mit Weckwort und Gerätesteuerung). Das ist gerätespezifisch und löscht das
Smartphone: Bootloader-Entsperrung nötig, **niemals MIUI mit niedrigerem Anti-Rollback-Index flashen**. Alle privaten
Adressen sind durch Platzhalter ersetzt (`config.env.example`).
