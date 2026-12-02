# NuOrb architecture

[Deutsch](architecture.de.md) · [README](../README.md) · [Security](../SECURITY.md)

This page describes the **Development Preview 0.7.8-dev.2** with coding switched on. NuOrb follows one idea: **one dependable
agent** that you run on your own hardware, with rules that are enforced outside the language model.

## Overview

```mermaid
flowchart LR
  subgraph Clients["Your devices (home network or VPN)"]
    B["Browser: admin panel :8444"]
    V["Browser or Android app: voice UI :8443"]
  end

  subgraph Main["Container nuorb"]
    AD["Admin panel<br/>password, Orb, tasks"]
    UI["Voice UI and app API<br/>pairing only"]
    GW["Hermes Agent<br/>conversations and general tasks"]
    CG["Coding gateway<br/>project tasks, own user"]
    POL["Policy service<br/>rules for every tool call"]
    PX["LLM proxy<br/>for the coding gateway"]
    STT["Speech recognition<br/>Parakeet-TDT v3"]
    TTS["Speech output<br/>Piper"]
  end

  subgraph Coding["Coding (optional)"]
    SB["Container nuorb-sandbox<br/>no root, no capabilities"]
    EG["Container nuorb-egress<br/>proxy with a fixed list"]
  end

  LLM["Your language model server<br/>Ollama, llama.cpp, vLLM, LM Studio"]
  CLOUD["Cloud model, optional<br/>only after your confirmation"]
  NET["Internet"]

  B --> AD
  V --> UI
  AD --> GW
  AD --> CG
  UI --> GW
  UI --> STT
  UI --> TTS
  GW --> POL
  CG --> POL
  CG --> PX
  GW --> LLM
  PX --> LLM
  GW -.-> CLOUD
  CG -- "SSH, internal network only" --> SB
  SB -- "only way out" --> EG
  EG --> NET
```

## The parts

| Part | What it does |
|---|---|
| **Admin panel** (port 8444) | Setup, settings, the Living Intelligence Orb, conversations and tasks. Needs a password. Runs as its own user without Linux capabilities. |
| **Voice UI and app API** (port 8443) | For paired phones and browsers only. Without pairing it serves nothing but the pairing page. |
| **Hermes Agent** | The agent by Nous Research. It runs conversations and general tasks as the user `hermes`, without capabilities. NuOrb adds tools such as weather and smart home through MCP. |
| **Coding gateway** | A second agent instance only for project tasks, as its own user, with its own data. It reaches models only through NuOrb's LLM proxy and runs commands only in the sandbox. Without a working sandbox it does not start. |
| **Policy service** | Decides about every tool call of both agents. It runs as its own user, and the agents can only submit calls to it, never change its rules. If the rules cannot be checked, calls are blocked. |
| **Speech** | Recognition with NVIDIA Parakeet-TDT v3 (sherpa-onnx, CPU) and output with Piper, both inside the container. Audio does not leave your server. |
| **Sandbox** (`nuorb-sandbox`) | The workspace of project tasks: no root, no Linux capabilities, read-only system, no default route. It is only connected to an internal network. |
| **Egress proxy** (`nuorb-egress`) | The only way from the sandbox to the internet. It allows only the targets on a fixed list. |

## How a request flows

**A conversation:** you type in the large Orb view. The admin panel passes the text to Hermes. Hermes asks your language model and
may call tools, and each tool call goes to the policy service first. The answer comes back to the panel. If "read answers aloud" is
on, Piper creates the audio on your server, the browser plays it, and the Orb follows that audio.

**A project task:** it needs a project, otherwise it is rejected. The coding gateway takes it, asks the coding model through the
LLM proxy, and runs file and shell tools over SSH in the sandbox. If you stop it, NuOrb ends the running command as well and
reports "cancelled" only after it has checked that no process of this task is left.

## The Living Intelligence Orb

- Its own WebGL1 renderer in one file, without libraries, loaded from your server. Layers: a glass body with a light mist and core,
  veils, three-dimensional threads, sparks and a front glass with a light edge. All layers share one shape and the same impulses.
- **Speech:** the browser analyses the audio file that is really being played, in steps of 10 ms: loudness, low, middle and high
  tones and the start of syllables. The Orb reads this at the current playback position. The audio itself never passes through
  this code. If the analysis fails, the answer is still read aloud and the Orb stays calm.
- **Interaction:** the Orb follows the mouse with damped springs and returns softly. Clicks and keyboard keep working.
- **Fallbacks:** without WebGL it draws in 2D, without a canvas it shows a CSS version. With reduced motion it runs calmly and
  without impulses. It pauses when it is not visible.

## Data and volumes

| Volume | Content |
|---|---|
| `nuorb_data` | conversations, memory and settings of the assistant |
| `nuorb_state` | admin access, paired devices, certificates, tool rules |
| `nuorb_models` | speech models |
| `nuorb_coding`, `nuorb_sandbox_work` | coding data and the projects in the sandbox |

The system of each container is read-only. Containers only write to their volumes and to temporary memory.

## Security boundaries

- **Network:** both ports answer only private networks by default. Never open them to the internet.
- **Users:** the panel, Hermes, the coding gateway and the policy service run as separate users. NuOrb's own secrets belong only
  to the panel's user.
- **Tools:** shell, files, browser and subagents are off for conversations by default. After outside content was read, every
  action with an effect needs your approval.
- **Sandbox:** isolated as described above. Its limit is the sandbox, not a single project.
- **Origin:** every published image carries a signed proof of origin, and the installer checks it before it starts anything.

Hermes Agent is changed in a few small, documented places so that NuOrb's rules cannot be skipped: [NOTICE.md](../NOTICE.md).
Known limits: [docs/quality.md](quality.md#gaps-and-known-errors).
