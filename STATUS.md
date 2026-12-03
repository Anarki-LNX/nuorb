# NuOrb: status and roadmap

[Deutsch](STATUS.de.md) · [README](README.md) · [Quality](docs/quality.md)

**[NuOrb v0.7.8](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8)**, December 2026. The first stable release of the new generation: **new installation only** and
**amd64 only**. Older installations are not updated. Install with one command: [INSTALL.md](INSTALL.md).

## Where NuOrb is going

NuOrb is a **personal, locally run, open-source AI assistant**: one dependable agent on your own hardware, with your own models,
under your control. Security, privacy and local models come first.

NuOrb is **not** meant to replace full coding tools such as Claude Code or OpenCode, and it does not need a platform of many
agents working together. Coding in NuOrb is a controlled capability of your assistant, inside an isolated sandbox.

## What the words mean

| Word | Meaning |
|---|---|
| **Available** | Implemented, covered by automated tests and tried in practice with the new generation |
| **Experimental** | Implemented and tested automatically, but with clear limits or not tried in practice yet |
| **Planned** | Not there yet, see the [roadmap](#roadmap) |

What exactly was tried and with which results: [docs/quality.md](docs/quality.md).

## Features

| Area | Status | Notes |
|---|---|---|
| **Living Intelligence Orb** in the admin panel: button, docked, large | Available | Follows the audio that is really playing, the mouse and real states. WebGL, with 2D and CSS fallbacks |
| **Conversations** in the admin panel | Available | A conversation in the panel is gone after a reload |
| **General tasks** | Available | Run in the background without a project and without the sandbox |
| **Project tasks in the coding sandbox** | Available | Small real tasks were tried. Reliability with larger tasks is not known yet |
| **Cancelling tasks** | Available | Ends the running command too. Some processes cannot be recognized, see [known limits](#known-limits) |
| **Coding sandbox and network control** | Available | Own container, no root, no capabilities, no way into the home network, internet only through a proxy with a fixed list. Needs Docker 28 or newer |
| **Local models** (Ollama, llama.cpp, vLLM, LM Studio, OpenAI-compatible servers) | Available | Tried with the new generation: Ollama with a Qwen model. The others with earlier versions. At least 64k context |
| **Model routing** per role, brain modes, fallback chain | Available | Cloud targets only after your confirmation. Some roles are stored for later and not applied yet, the panel shows which |
| **External models** (Claude, OpenAI, OpenRouter, DeepSeek, Gemini, Mistral, own endpoints) | Experimental | With your own API key. A documented run with a real key exists for Claude only |
| **Speech recognition and output** on the server, English and German | Available | Recognition was checked on the server with the new generation. Recording in the voice UI was not tried again |
| **Voice input in the admin panel** | Experimental | In the Orb panel after a click, local speech recognition only, each recording is checked on the server and not kept. Tested with a real server and browser, not yet with a real microphone |
| **Admin panel with Standard and Expert mode** | Available | The mode changes only what is shown, never permissions |
| **Pairing of phones and browsers** | Available | One-time code with certificate fingerprint |
| **Android app** | Experimental | Not publicly released. Pairing, conversations and dictation. Task functions exist in a development version and were not tested on a phone |
| **Smart home** (Home Assistant, ioBroker) | Experimental | Off by default. Switching always asks first. Local models make more mistakes here |
| **Cryptographic origin check of the images** | Available | Done by the installer with a current GitHub CLI |
| **Installation with one command** | Available | New installation only, amd64, from GitHub Container Registry or Docker Hub. Tried on a PC: new installation from both and update from 0.7.8-dev.2 with all data. An earlier preview also ran in an existing Proxmox LXC |
| **Proxmox script and template** | Experimental | Published with v0.7.8. **Not yet tested on a real Proxmox host**, only with imitated Proxmox commands. A CT with an older NuOrb is not updated |
| **arm64** | Planned | The v0.7.8 images are for amd64 only |
| **Memory and conversation search** | Experimental | Search in past conversations works in the admin panel chat only and is not filtered by owner. It is blocked for paired devices and tasks |

## Known limits

- **Cancelling** cannot recognize every process of a task: for example processes that clear or overwrite their environment
  variables, processes protected by the kernel (such as `ssh-agent`), and processes detached by the `execute_code` tool. It is not a
  security boundary against malicious code. If NuOrb cannot prove that everything has ended, the task stays at "Cancelling". This
  needs Linux 5.1 or newer.
- **Coding:** the limit is the sandbox, not the project folder, so tasks can reach other projects in the same sandbox. There is no
  supported way yet to copy your own project into the sandbox or to take over its changes. A change list can be incomplete after
  shell commands. NuOrb does not check test results that the model names.
- In the extended tool mode, shell and file tools run in the NuOrb container. This mode does not separate paired devices from each
  other. It is off by default.
- After a restart of only the coding gateway, coding can stay blocked until the whole container restarts.
- **New installation only:** v0.7.8 does not update an older installation (up to v0.7.7). The installer stops there and changes
  nothing. Older panels still show v0.7.8 as an update, the button then fails without a change.
- **Going back** with `--rollback` is verified between published versions of the new generation (0.7.8-dev.3 and 0.7.8-dev.2).
  The automatic way back of the update helper in the panel is not verified.
- **Coding sandbox, residual risks** (only with `--coding`): the egress proxy has no network rules of its own (S5), the sandbox
  volume has no disk limit (S6), the way back `sync_back` can briefly use memory in the NuOrb container (S7). Assessment and
  reasons (German): [docker/sandbox/coding-sandbox.md](docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- **Extended tool mode** (off by default): plugins, MCP servers, hooks and skills are allowed there on purpose, also running code
  without a tool call. The confirmation card is not a security boundary there.
- If the installer refuses an image without valid provenance, it never starts it, but the settings already name the new version.
  Then run `--rollback`, as it says.
- NuOrb is a young project and largely written with AI assistance ([AI declaration](AI_DECLARATION.md)). Open security
  findings and how they are rated are in [docs/quality.md](docs/quality.md#gaps-and-known-errors).

## Roadmap

The order can change, and there are no dates.

| | Topic | What it means |
|---|---|---|
| 1 | **Secure voice input in the browser** | Experimental in v0.7.8. Open: trying it with real microphones |
| 2 | **Secure memory in the admin panel** | View and manage what the assistant remembers, with access by identity and permission. Your own past conversations stay searchable |
| 3 | **Official ChatGPT sign-in** | Only if OpenAI officially supports it for an app like NuOrb |
| 4 | **Android: task control** | Start, follow and approve tasks reliably from the phone |
| 5 | **Android: battery use** | Less battery use of the app |
| 6 | **Traceable results** | Complete, easy-to-read changes and test results with a clear source |
| 7 | **Your own projects** | Copy your own projects into the sandbox safely |
| 8 | **Controlled changes** | Take over changes from the sandbox only after you have reviewed and approved them |
| 9 | **Authorized remote Linux workers** | Run tasks only on Linux computers you approve, with fixed host keys, a separate user and few permissions |
| | **After v0.7.8** | arm64, Proxmox on a real host, network rules and a disk limit for the coding sandbox (S5, S6) |

## Versions

| Version | What it is |
|---|---|
| **[v0.7.8](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8)** | First stable release of the new generation. New installation only, amd64 only, Docker Hub and GitHub Container Registry |
| [0.7.8-dev.3](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3) | Last development preview, built from `f3b5fa3` |
| 0.7.8-dev.2 | Earlier preview with the Living Intelligence Orb, built from `ad4f916` |
| 0.7.8-dev.1 | Earlier preview without the new Orb, built from `7c3fb87` |
| v0.7.7 | Last release of the older generation. The image tag `latest` deliberately still points to it |

Older versions and their notes: [releases](https://github.com/Anarki-LNX/nuorb/releases). Every change is in the Git history.
