<p align="center">
  <img src="docs/media/orb-hero.png" width="760" alt="The NuOrb Living Intelligence Orb in the admin panel, speaking">
</p>

<h1 align="center">NuOrb</h1>

<p align="center"><strong>Your AI. Your Hardware. Your Rules.</strong><br>
A personal open-source AI assistant that you host yourself.</p>

<p align="center"><strong><em>Built with ambition. Tested with rigor.</em></strong></p>

<p align="center"><a href="https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3"><img src="https://img.shields.io/badge/New-v0.7.8--dev.3_Development_Preview-ff9f43?style=for-the-badge&labelColor=0d1b24" alt="New: v0.7.8-dev.3 Development Preview"></a></p>

<p align="center">
  <a href="docs/quality.md#automated-tests"><img src="https://img.shields.io/badge/Unit_Tests-2%2C125_passed-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="2,125 unit tests passed"></a>
  <a href="docs/quality.md#sandbox-and-security-run"><img src="https://img.shields.io/badge/Sandbox_%26_Security-603_checks_passed-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="603 sandbox and security checks passed"></a>
  <a href="docs/quality.md#published-images"><img src="https://img.shields.io/badge/Image_Verification-56%2F56_checks-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="56 of 56 image verification checks"></a>
  <a href="INSTALL.md#3-check-the-origin-of-the-images"><img src="https://img.shields.io/badge/Image_Provenance-verified-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="Verified image provenance"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-22c6d8?style=for-the-badge&labelColor=0d1b24" alt="MIT license"></a>
</p>

<p align="center"><sub>Development Preview 0.7.8-dev.3, commit <code>f3b5fa3</code>. Sources, test runs and known limits: <a href="docs/quality.md">quality report</a>.</sub></p>

<p align="center">
  <a href="INSTALL.md">Install</a> ·
  <a href="docs/guide.md">User guide</a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/quality.md">Quality</a> ·
  <a href="STATUS.md">Status and roadmap</a> ·
  <a href="README.de.md">Deutsch</a>
</p>

> **New: [Development Preview v0.7.8-dev.3](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8-dev.3)**, installs with one command, with voice input in the admin panel.
> Public test version for amd64, a pre-release on GitHub, not a release. It is the version shown here and the one the install
> commands below use. The stable release stays v0.7.7, older releases stay available on the
> [release page](https://github.com/Anarki-LNX/nuorb/releases).

## A new approach to personal intelligence

NuOrb brings conversational AI, voice interaction, intelligent task execution and isolated coding capabilities together in one
self-hosted, open-source platform.

At its heart is the **Living Intelligence Orb**: an expressive, interactive interface that responds to speech playback, user
interaction and the assistant's activity.

Designed around local intelligence, privacy and user control, NuOrb gives you the freedom to choose your own hardware, your own
language models and how your AI operates.

More than a chatbot. More than a voice assistant. Your personal AI, on your terms.

<p align="center">
  <a href="docs/media/orb-speaking-en.mp4"><img src="docs/media/orb-speaking.webp" width="720" alt="The Orb while NuOrb reads an answer aloud"></a><br>
  <sub>The Orb follows the voice that is really playing. <a href="docs/media/orb-speaking-en.mp4">Watch the 30-second recording with sound</a>,
  made on a real installation of the preview with a local language model, in real time.</sub>
</p>

| | |
|---|---|
| <img src="docs/media/panel-large-en.png" alt="The large Orb view while NuOrb speaks an answer" width="420"> | <img src="docs/media/project-task-en.png" alt="A project task running in the coding sandbox, with the Orb docked" width="420"> |
| **Conversation** with an answer read aloud | **Project task** in the isolated coding sandbox |
| <img src="docs/media/overview-en.png" alt="The overview of the admin panel with recent results" width="420"> | <img src="docs/media/mobile-en.png" alt="The large Orb view on a phone" width="200"> |
| **Overview** with recent results | **On a phone** |

## What NuOrb does

| | |
|---|---|
| **Conversations** | Talk or type. Answers can be read aloud by a voice that runs on your server. |
| **Tasks** | General tasks run in the background. Project tasks work on a project in an isolated sandbox. You always choose which one you start. |
| **Coding sandbox** | Optional. Its own container without root and without Linux capabilities, no way into your home network, internet only through a proxy with a fixed list. |
| **Local first** | Use Ollama, llama.cpp, vLLM, LM Studio or another OpenAI-compatible server. Cloud models are optional, with your own key, and are only used after you allow them. |
| **Voice** | Speech recognition and speech output on your own server, in English and German. |
| **The Orb** | Its own WebGL renderer without libraries. It follows the audio that is really playing, the mouse and the state of the assistant. |
| **Control** | Confirmation cards before actions with an effect, a password for the admin panel, pairing for devices, no telemetry. |
| **Smart home** | Optional connection to Home Assistant or ioBroker. Switching always asks first. |

Which of these are tried in practice, which are experimental and which are planned: [STATUS.md](STATUS.md).

## Install the preview

You need a Linux machine (amd64) with Docker 28 or newer, about 8 GB of free disk and a language model server such as
[Ollama](https://ollama.com). For the full list and all other ways, see [INSTALL.md](INSTALL.md).

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.3/install.sh | bash -s -- --coding
```

The address names the version: the command installs the preview `0.7.8-dev.3` and never the older `latest`. It checks every
file and, with a current [GitHub CLI](INSTALL.md#3-check-the-origin-of-the-images), the cryptographic origin of every image.
At the end it shows the address of the admin panel and a setup code. On Proxmox VE one command on the host creates a complete
LXC: [INSTALL.md](INSTALL.md#proxmox-script).

## Proven, with sources

The preview images were built and published by [this run](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441) from the tag `v0.7.8-dev.3` (commit `f3b5fa3`).
The installer checked their origin cryptographically on every installation below.

| Check | Result |
|---|---|
| Automated tests ([run](https://github.com/Anarki-LNX/nuorb/actions/runs/47065619241), `f3b5fa3`) | 2,125 passed |
| Sandbox and security checks (local test setup, the same product code) | 603 passed |
| Published images checked from outside (digests, platform, origin) | 56 of 56 checks |
| New installation with the one-liner, from GitHub Container Registry and from Docker Hub | 9 of 9 each |
| Update from 0.7.8-dev.2 with all data, going back and updating again | 14 of 14 |
| Proxmox script and template | **not yet tested on a real Proxmox host** |

What these numbers include, what they do not include, and the known errors: [docs/quality.md](docs/quality.md).

## Documentation

| | |
|---|---|
| [INSTALL.md](INSTALL.md) | Requirements, all install ways, origin check, updates, backups, troubleshooting |
| [docs/guide.md](docs/guide.md) | First setup, models and routing, voice, tasks, coding, Android pairing, smart home |
| [docs/architecture.md](docs/architecture.md) | How the parts fit together |
| [SECURITY.md](SECURITY.md) | Security model and how to report a problem |
| [docs/quality.md](docs/quality.md) | Test results with versions, commits and limits |
| [STATUS.md](STATUS.md) | What is there, what is experimental, what is planned |
| [docs/proxmox.md](docs/proxmox.md) | Proxmox VE |

## Open source

NuOrb's own code is [MIT](LICENSE) © 2026 Anarki-LNX. NuOrb builds on [Hermes Agent](https://github.com/NousResearch/hermes-agent)
by Nous Research. Speech output uses [Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0) with the voices Thorsten and Joe
(both CC0), speech recognition uses [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) with NVIDIA Parakeet-TDT v3 (CC-BY-4.0).
All components and their licenses: [NOTICE.md](NOTICE.md), [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and
[SOURCES.md](SOURCES.md).

NuOrb is largely written with AI assistance, see the [AI declaration](AI_DECLARATION.md). Contributions:
[CONTRIBUTING.md](CONTRIBUTING.md). Claude, Gemma, Qwen and other names are trademarks of their respective owners.
