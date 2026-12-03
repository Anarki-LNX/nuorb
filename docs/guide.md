# NuOrb user guide

[Deutsch](guide.de.md) · [README](../README.md) · [Install](../INSTALL.md)

This guide starts where the installation ends: the admin panel is open and you have the setup code. It describes the
**Development Preview 0.7.8-dev.3**. What is tried in practice and what is still experimental: [STATUS.md](../STATUS.md).

**Contents:** [First setup](#first-setup) · [The admin panel](#the-admin-panel) · [Local models](#local-models) ·
[External models](#external-models) · [Model routing](#model-routing) · [Voice](#voice) · [Conversations and tasks](#conversations-and-tasks) ·
[Coding sandbox](#coding-sandbox) · [Pairing devices and the Android app](#pairing-devices-and-the-android-app) ·
[Smart home](#smart-home) · [Safety in everyday use](#safety-in-everyday-use)

## First setup

1. Open `https://<server>:8444`, accept NuOrb's own certificate and enter the **setup code**.
2. Choose a password for the admin panel. It is stored as a hash (scrypt), and NuOrb cannot show it to you later.
3. Choose the language (English or German), the name of the assistant and a voice.
4. Choose the **language model**: your local server, a cloud provider, or both. NuOrb tests the connection and tells you if the
   context is too small or tool calling is missing.

On the first conversation the assistant introduces itself and asks for your name. You can rename it at any time, also just by
saying so ("From now on you are Max").

## The admin panel

- **Standard mode** shows what you need every day. **Expert mode** shows all technical settings. The mode only changes what you
  see. It never changes permissions, approvals or security rules, and important errors and warnings appear in both modes.
- **The Orb** comes in three sizes: a button, docked next to the page, or large. The large view is the place for conversations
  and tasks.
- The Orb shows real states only: listening, thinking, speaking, working, waiting for your approval, error or offline. While
  NuOrb reads an answer aloud, the Orb follows the audio that is really playing.

In the Orb panel of the admin panel you can speak after a click on the microphone (experimental). The microphone never turns on
by itself, recognition runs only locally on your server, and the recording is not kept. The browser asks for permission the first
time. Tried with a browser and a real server, not yet with a real microphone.

## Local models

NuOrb works with Ollama and with every server that speaks the OpenAI chat API: llama.cpp, vLLM, LM Studio, LocalAI. Every server
needs **tool calling**, at least **64k context (65536)**, and it must listen on the network.

**Ollama** on the computer that runs it:

```bash
sudo systemctl edit ollama
```

```ini
[Service]
Environment="OLLAMA_HOST=0.0.0.0"
Environment="OLLAMA_CONTEXT_LENGTH=65536"
```

```bash
sudo systemctl restart ollama
sudo ufw allow from 192.168.1.0/24 to any port 11434 proto tcp          # your home network only
```

If Ollama runs on the same machine as NuOrb, also allow Docker: `sudo ufw allow from 172.16.0.0/12 to any port 11434 proto tcp`.
In the setup, enter the **IP address**, for example `http://192.168.1.50:11434`, even on the same machine. Names like `pc.local`
often do not resolve inside the container. Models with good tool use work best, for example Qwen, Gemma or Llama 3.x with 8B or more.

**llama.cpp** (port 8080):

```bash
llama-server -m Qwen3-8B-Q4_K_M.gguf --alias qwen3-8b --host 0.0.0.0 --port 8080 -c 65536 -ngl 99 --jinja
```

**vLLM** (port 8000), the tool parser depends on the model family (Qwen: `hermes`, Llama 3.1+: `llama3_json`, Mistral: `mistral`):

```bash
vllm serve Qwen/Qwen3-8B --host 0.0.0.0 --port 8000 --max-model-len 65536 --enable-auto-tool-choice --tool-call-parser hermes
```

**LM Studio** (port 1234): start the server in the developer tab, switch on *Serve on Local Network*, and load the model with a
context length of at least 65536 **before** NuOrb asks.

In the setup, choose "OpenAI-compatible" for these servers and enter the address with the port, without `/v1`, and the API key
if the server needs one. Ollama, llama.cpp, vLLM (CPU image) and LM Studio were tested with earlier versions of NuOrb. The preview
was tried in practice with Ollama and a local Qwen model.

## External models

Cloud models are **optional**. You add them with your own API key under **Providers & routing**: Claude (Anthropic), OpenAI,
OpenRouter, DeepSeek, Gemini, Mistral or your own endpoint. The provider charges you directly, and conversation text then goes to
that provider. Audio always stays on your server.

- A key is entered in the admin panel and is never shown again. Do not put keys into a conversation.
- An OpenAI API key is billed by usage. A ChatGPT subscription does not apply. An official ChatGPT sign-in is on the
  [roadmap](../STATUS.md#roadmap), only if OpenAI supports it for an app like NuOrb.
- With Claude there is a documented run with a real key. For the other providers there is none yet.

## Model routing

There are two places that decide which model answers:

- **Model & fallback** sets the brain mode for conversations: *Local* (only your own server, nothing leaves your network),
  *Automatic* (your own server, and a cloud model only when it does not answer) or *Remote* (only a cloud model).
- **Providers & routing** sets a model per role: general assistance, coding, architecture, test generation, documentation,
  subagents, summaries and background tasks, plus a fallback chain. The panel shows for each role whether it is applied today or
  only stored for later.

**Cloud targets need your confirmation.** NuOrb only saves a routing with a cloud target after you tick that conversation texts go
to these providers. There is no automatic switch to a cloud model. The coding model is chosen under **Settings** and is used only
for project tasks.

## Voice

- **Speech recognition** runs on your server's CPU (NVIDIA Parakeet-TDT v3 with sherpa-onnx), in English and German.
- **Speech output** uses Piper with the voices Joe (English) and Thorsten (German), both CC0.
- The speech models (about 530 MB) are downloaded once after the installation. The setup shows the progress.
- **Read answers aloud** is a switch in the large Orb view. Answers are spoken by your server and played in the browser.
- **Speaking to NuOrb** works in the voice UI (`https://<server>:8443`) and in the app. In the admin panel after a click on the microphone in the Orb panel (experimental).
  With the preview, speech recognition was checked on the server, but recording in the voice UI was not tried again.

## Conversations and tasks

In the large Orb view you choose one of three kinds of input. You always choose, NuOrb never switches on its own.

| Kind | What happens |
|---|---|
| **Conversation** | A direct answer. No task is created. |
| **General task** | Runs in the background without a project and without the sandbox, for example research or a summary. |
| **Project task** | Works on a project in the coding sandbox. It needs a project. Without a valid project it is rejected and never runs somewhere else. |

Tasks appear in the task list with their state. You can **stop** a running task: NuOrb also ends the command that is running and
only reports "cancelled" once it has checked that no process of this task is left. If it cannot prove that, the task stays at
"Cancelling" instead of pretending.

**Approvals:** before an action with an effect, for example sending something or switching a device, NuOrb shows a card and
waits for you. "Allow once" applies to exactly the call that is shown. After the assistant has read outside content (a web page,
a search result, a file), every action with an effect needs an approval for the rest of the conversation.

## Coding sandbox

Coding is optional and is set up with `--coding` during the installation.

- **What it is:** its own container without root, without Linux capabilities and with a read-only system. It has **no way into
  your home network**. It reaches the internet only through a proxy with a fixed list (by default Python packages).
- **Before the first project task:** confirm the address of the model under **AI access**, choose the **coding model** under
  **Settings**, and create a sandbox project under **Projects**.
- **What a project task can do:** read and write files and run commands inside its project in the sandbox.
- **Limits today:** there is no supported way yet to copy your own project into the sandbox or to take over its changes
  automatically. Tasks can reach other projects in the same sandbox. Details: [STATUS.md](../STATUS.md).
- **Allowed internet targets:** `sandbox/egress/allowlist.txt` in the installation folder. An update keeps your changed list.

If the installer cannot set up the sandbox securely, coding stays off. Project tasks then wait with a reason, and they never fall
back to running without the sandbox.

## Pairing devices and the Android app

Phones and browsers connect to port 8443 and need a **pairing**:

1. In the admin panel: **Pair device** → create a new pairing code.
2. **Browser:** open `https://<server>:8443` and enter the code.
3. **Android app:** "Add server" → scan the QR code. Without a camera, enter the address and the code by hand. The app then
   shows the fingerprint of the certificate, which must match the one in the admin panel.

A code is valid for 10 minutes and only once. Paired devices are listed in the admin panel and can be removed there.

**The Android app is not publicly released yet.** It supports pairing, conversations and dictation. Task functions exist in a
development version, but they have not been tested on a phone yet. Lower battery use and reliable task control are on the
[roadmap](../STATUS.md#roadmap).

## Smart home

NuOrb can read and switch lights, sockets, switches, scenes and sensors from **Home Assistant** or **ioBroker**. It is **off** by
default.

1. Open **Smart home** in the admin panel.
2. Enter the address and the access: for Home Assistant a long-lived access token from your profile, for ioBroker the adapter
   `rest-api` with user and password or a token.
3. **Test the connection**, then switch it on.

Reading works without a question, **switching always shows an approval card**. The container must reach Home Assistant (port 8123)
or ioBroker (port 8093) in your network. With a local model, switch off the tool search under **Model & fallback**. Local models
make more mistakes here than large cloud models: in earlier tests a local model answered about 10 of 16 smart home questions
correctly.

## Safety in everyday use

- **Never open ports 8443 and 8444 to the internet.** Use a VPN when you are away.
- Shell, files, browser and subagents are **off** for the assistant by default. Switching them on under **Tools** shows a
  warning: a web page can contain hidden instructions.
- NuOrb sends nothing about you anywhere. Outside connections are only the ones you choose (a cloud model, web search, weather),
  the one-time model downloads and, while the admin panel is open, a check for new releases at most every 6 hours, which you can
  switch off.
- More: [SECURITY.md](../SECURITY.md) and [architecture](architecture.md).
