<p align="center">
  <img src="docs/media/orb-hero.png" width="760" alt="The NuOrb Living Intelligence Orb in the admin panel, speaking">
</p>

<h1 align="center">NuOrb</h1>

<p align="center"><strong>Your AI. Your Hardware. Your Rules.</strong></p>

<p align="center">A self-hosted, open-source personal AI assistant.<br>
Conversations, local voice, tasks and an optional isolated coding sandbox in one expressive experience.<br>
Use your own local models or deliberately connect a cloud provider. You decide where your data goes and what NuOrb may do.</p>

<p align="center">
  <a href="#install"><strong>Install</strong></a> ·
  <a href="#experience-the-next-generation"><strong>Watch the film</strong></a> ·
  <a href="#see-it-work"><strong>See it work</strong></a> ·
  <a href="#verified-in-v078"><strong>Verified</strong></a> ·
  <a href="README.de.md">Deutsch</a>
</p>

<p align="center">
  <a href="https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8"><img src="https://img.shields.io/badge/Release-v0.7.8_stable-ff9f43?style=flat-square&labelColor=0d1b24" alt="Release v0.7.8, stable"></a>
  <a href="docs/quality.md#automated-tests"><img src="https://img.shields.io/badge/Unit_tests-2%2C129_passed-22c6d8?style=flat-square&labelColor=0d1b24" alt="2,129 unit tests passed"></a>
  <a href="docs/quality.md#sandbox-and-security-run"><img src="https://img.shields.io/badge/Sandbox_%26_security-603%2F603-22c6d8?style=flat-square&labelColor=0d1b24" alt="603 of 603 sandbox and security checks passed"></a>
  <a href="docs/quality.md#published-images"><img src="https://img.shields.io/badge/Image_provenance-verified-22c6d8?style=flat-square&labelColor=0d1b24" alt="Image provenance verified"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-22c6d8?style=flat-square&labelColor=0d1b24" alt="MIT license"></a>
</p>

<p align="center"><em>Built with ambition. Tested with rigor.</em></p>

## Experience the Next Generation

<p align="center">
  <a href="https://youtu.be/Z_T-s6mDPzg"><img src="docs/media/film-thumbnail.webp" width="760" alt="Thumbnail of the NuOrb product film on YouTube"></a><br>
  <a href="https://youtu.be/Z_T-s6mDPzg"><strong>▶ Watch the NuOrb product film on YouTube</strong></a><br>
  <sub>The film shows the vision and the experience. The recordings below show what NuOrb really does.</sub>
</p>

## See it work

<p align="center">
  <a href="docs/media/orb-speaking-en.mp4"><img src="docs/media/orb-speaking.webp" width="720" alt="The Orb moving with the voice while NuOrb reads an answer aloud"></a><br>
  <a href="docs/media/orb-speaking-en.mp4"><strong>▶ 30-second screen recording with sound (English)</strong></a> ·
  <a href="docs/media/orb-speaking-de.mp4">German version</a><br>
  <sub>Real screen recordings of a 0.7.8 pre-release with a local language model, in real time. The Orb follows the voice that is really playing.</sub>
</p>

| | |
|---|---|
| <img src="docs/media/panel-large-en.png" alt="The large Orb view while NuOrb speaks an answer" width="420"> | <img src="docs/media/project-task-en.png" alt="A project task running in the coding sandbox, with the Orb docked" width="420"> |
| **Conversation.** Type or speak, and hear the answer from a voice that runs on your own server. | **Project task.** NuOrb works on a project in the isolated coding sandbox while the Orb stays docked. |
| <img src="docs/media/overview-en.png" alt="The overview of the admin panel with recent results" width="420"> | <img src="docs/media/mobile-en.png" alt="The large Orb view in a narrow browser window" width="200"> |
| **Overview.** Status, recent results and what comes next. | **Narrow window.** The panel in a phone sized browser window. |

## What NuOrb does

| | | |
|---|---|---|
| **Conversations** | Type or speak. Answers can be read aloud in English or German. | Available |
| **Tasks** | General tasks run in the background. Project tasks work in the coding sandbox. You always choose which one you start, and you can cancel it. | Available |
| **Coding sandbox** | Optional (`--coding`). Its own container without root and without Linux capabilities, read-only system, no way into your home network, internet only through a proxy with a fixed list. | Available |
| **Living Intelligence Orb** | Its own WebGL renderer. It follows the audio that is really playing, the mouse and the real state of the assistant, with 2D and CSS fallbacks. | Available |
| **Local voice** | Speech recognition with sherpa-onnx and NVIDIA Parakeet-TDT v3, speech output with Piper (voices Thorsten and Joe). Everything runs on your server. | Available |
| **Voice in the admin panel** | Speak to the Orb after a click, local recognition only, nothing is kept. Tested with a real server and browser, not yet with a real microphone. | Experimental |
| **Smart home** | Home Assistant or ioBroker. Off by default, switching always asks first. | Experimental |
| **Android app** | Pairing, conversations and dictation. Not publicly released yet. | Experimental |

Every label with its details: [STATUS.md](STATUS.md).

## Choose your model

NuOrb is not tied to one model or one server. Local models come first. Cloud models are optional.

| | Providers | Tried in practice |
|---|---|---|
| **Local model servers** | [Ollama](https://ollama.com), llama.cpp, vLLM, LM Studio, LocalAI and other servers with the OpenAI chat API | Ollama with a local Qwen model: with v0.7.8. llama.cpp, vLLM and LM Studio: with earlier versions. LocalAI: recognised, not tried separately |
| **Cloud models** (optional) | Anthropic Claude, OpenAI API, OpenRouter, DeepSeek, Google Gemini, Mistral, your own compatible endpoint | Claude: a documented run with a real key. The others: experimental |

- **What a model needs:** tool calling and at least 64k context (set the server to 65,536).
- **Cloud only on purpose:** with your own API key, billed by the provider, used only after you confirm it. NuOrb never switches to the cloud by itself. A ChatGPT subscription is not API credit, and there is no ChatGPT sign-in.
- **Routing:** local, automatic or remote, a model per role and a fallback chain. The panel shows which roles are active and which are only stored for later.

Setup for each server: [docs/guide.md](docs/guide.md#local-models).

## Security and control

- **You approve actions.** Actions with an effect show a confirmation card first. The admin panel has a password, devices pair with a one-time code and the certificate fingerprint.
- **Separate rights.** The parts of NuOrb run as separate users, and a separate policy service decides about tools. The extended tool mode is off by default; when it is on, the confirmation card is not a security boundary.
- **Isolated coding.** The sandbox container has no network path except its proxy. The proxy itself filters with Squid only, see [the residual risks](docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- **Verified images.** The installer checks the cryptographic origin of every image before it starts it and pins its digest.
- **No telemetry.** NuOrb sends no usage data. It goes online for downloads, for the release check and for services you connect yourself.

Security model and reporting: [SECURITY.md](SECURITY.md). Never open the ports to the internet, use a VPN when away.

## Install

Linux on **amd64**, Docker 28 or newer, 4 cores, about 6 GB RAM and 8 GB of free disk, and a model server (see above).
v0.7.8 is a **new installation only**: older installations (up to v0.7.7) are not updated.

| Way | Command |
|---|---|
| **Docker**, images from GitHub Container Registry | `curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/install.sh \| bash -s -- --coding` |
| **Docker**, images from Docker Hub | the same, with `--registry dockerhub` added |
| **Proxmox VE**, the script creates a new LXC | `bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/nuorb-lxc.sh)" _ --coding` |
| **Proxmox VE**, ready-made LXC template | `nuorb-lxc-0.7.8-amd64.tar.zst` from the [release](https://github.com/Anarki-LNX/nuorb/releases/tag/v0.7.8), installs v0.7.8 at its first start, without coding |

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8/install.sh | bash -s -- --coding
```

Without coding: leave out `--coding`. In German: add `--lang de`. The installer checks every file and, with a current
[GitHub CLI](INSTALL.md#3-check-the-origin-of-the-images), the origin of every image. At the end it shows the address of the
admin panel and a setup code. All four ways were tried with v0.7.8. Everything else: [INSTALL.md](INSTALL.md).

## Verified in v0.7.8

Each number belongs to its own kind of check. Please do not add them up.

| Check | Result | Source |
|---|---|---|
| Unit tests and tests with imitated services | **2,129 passed**, 22 skipped, 0 failed | [run](https://github.com/Anarki-LNX/nuorb/actions/runs/47103125033), [publication run](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740) |
| Sandbox and security checks, local test setup with the release state | **603 of 603** (166 sandbox, 206 file rules, 231 tool rules) | [quality report](docs/quality.md#sandbox-and-security-run) |
| Published images checked from outside | **56 of 56**: same digests on GHCR and Docker Hub, linux/amd64, provenance | [quality report](docs/quality.md#published-images) |
| New installation from GHCR and from Docker Hub, with coding | **9 of 9** each | [quality report](docs/quality.md#practical-installations) |
| Proxmox VE 9.2, real host: script with coding and LXC template | both installed and ready | [quality report](docs/quality.md#practical-installations) |
| An older installation (v0.7.7) with the new installer, on 7 ways | stays unchanged | [quality report](docs/quality.md#practical-installations) |

Not covered: arm64, a real microphone, real phones and tablets for the Orb. The end-to-end test in CI leaves out three sections
that need the coding sandbox; the local run above covers them. All details and known errors: [docs/quality.md](docs/quality.md).

## Known limits

- New installation only, amd64 only. arm64 is planned.
- Coding sandbox: the proxy has no network rules of its own, the sandbox has no disk limit, and the way back of files can briefly
  use memory in the NuOrb container (S5 to S7). Why these do not block the release: [coding-sandbox.md](docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- Projects in the sandbox are not separated from each other yet, and there is no supported way to bring your own project in or to
  take its changes over. Test results that the model reports are not checked by NuOrb.
- Cancelling cannot recognise every process of a task. The Android app is not public.

All limits: [STATUS.md](STATUS.md#known-limits). What comes next: [roadmap](STATUS.md#roadmap).

## Documentation

| | |
|---|---|
| [INSTALL.md](INSTALL.md) | Requirements, all install ways, origin check, updates, backups, troubleshooting |
| [docs/guide.md](docs/guide.md) | First setup, models and routing, voice, tasks, coding, Android pairing, smart home |
| [docs/architecture.md](docs/architecture.md) | How the parts fit together |
| [docs/quality.md](docs/quality.md) | Test results with versions, commits, digests and limits |
| [STATUS.md](STATUS.md) | What is available, what is experimental, what is planned |
| [docs/proxmox.md](docs/proxmox.md) | Proxmox VE: script and template |
| [SECURITY.md](SECURITY.md) | Security model and how to report a problem |

## Open source

NuOrb's own code is [MIT](LICENSE) © 2026 Anarki-LNX. NuOrb builds on [Hermes Agent](https://github.com/NousResearch/hermes-agent)
by Nous Research. Speech output uses [Piper](https://github.com/OHF-Voice/piper1-gpl) (GPL-3.0) with the voices Thorsten and Joe
(both CC0), speech recognition uses [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) with NVIDIA Parakeet-TDT v3 (CC-BY-4.0).
All components and their licenses: [NOTICE.md](NOTICE.md), [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and
[SOURCES.md](SOURCES.md).

NuOrb is largely written with AI assistance, see the [AI declaration](AI_DECLARATION.md). Contributions:
[CONTRIBUTING.md](CONTRIBUTING.md). Claude, Gemini, Qwen, Llama and other names are trademarks of their respective owners.
