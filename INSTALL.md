# Installing NuOrb

[Deutsch](INSTALL.de.md) · [README](README.md) · [User guide](docs/guide.md)

This guide installs the **Development Preview 0.7.8-dev.3**. It is a public test version for **amd64**, not a release: on GitHub
it is a pre-release, never "Latest". Which
ways were tried in practice: [docs/quality.md](docs/quality.md#practical-installations).

**Contents:** [1. Requirements](#1-requirements) · [2. Which way](#2-which-way) ·
[3. Check the origin of the images](#3-check-the-origin-of-the-images) · [4. Install the preview](#4-install-the-preview) ·
[5. Proxmox VE](#5-proxmox-ve) · [6. Build from source](#6-build-from-source) · [7. First setup](#7-first-setup) ·
[8. Network and firewall](#8-network-and-firewall) · [9. Updates](#9-updates) · [10. Backups](#10-backups) ·
[11. Uninstall](#11-uninstall) · [12. Troubleshooting](#12-troubleshooting)

## 1. Requirements

| | Needed |
|---|---|
| **Computer** | Linux on **amd64**: a home server, a PC, a VM or a Proxmox LXC. The preview images exist for amd64 only |
| **CPU and memory** | 4 cores, about **6 GB RAM**. NuOrb itself may use up to 4 GB, the coding sandbox up to 2 GB more |
| **Disk** | about **8 GB free**. A new installation with coding used about 6.4 GB (images 5.6 GB, data and speech models 0.8 GB) |
| **Docker** | Docker Engine **28 or newer** with Compose v2. Coding also needs seccomp, which Docker has on by default |
| **GitHub CLI** | `gh`, a current version, for the cryptographic origin check, see [section 3](#3-check-the-origin-of-the-images) |
| **Language model** | a server for language models in your network: [Ollama](https://ollama.com), llama.cpp, vLLM, LM Studio or another OpenAI-compatible server, with at least **64k context** and tool calling. A cloud model with your own API key is optional |
| **Internet** | once for the images (about 1.2 GB download for NuOrb) and the speech models (about 530 MB) |
| **Network** | your devices in the same home network as the server, or connected by a VPN. Never open the ports to the internet |

The installer checks Docker, Compose, your Docker permissions and the container network and prints the exact fix for your
distribution if something is missing.

## 2. Which way

| Way | Installs | Command |
|---|---|---|
| **[One command with Docker](#4-install-the-preview)** (recommended) | the preview, images from GitHub Container Registry or Docker Hub | one command on a Linux machine with Docker |
| **[Proxmox script](#proxmox-script)** | a new LXC with Docker and the preview inside | one command in the shell of the Proxmox host |
| **[In an existing LXC](#in-an-existing-lxc)** | the preview, inside a Debian LXC you create | the same command as with Docker, inside the LXC |
| **[Proxmox template](#proxmox-template)** | a ready-made LXC template that installs the preview at its first start | download on the Proxmox host |
| **[Build from source](#6-build-from-source)** | your own images from the branch `work-next` | checkout and `./install.sh --build` |

Which ways were tried in practice: [docs/quality.md](docs/quality.md#practical-installations).

**The address always contains the version** (`releases/download/v0.7.8-dev.3/…`). The one-line installer
`releases/latest/download/install.sh` and the image tag `latest` still install the older release **v0.7.7**, without the new
generation of NuOrb.

## 3. Check the origin of the images

Every published NuOrb image has a signed proof of origin from GitHub (build provenance). It says which workflow built the image
from which commit. With a current GitHub CLI, the installer checks this proof for each image **before it starts anything** and
pins the image to its digest. No GitHub account and no login are needed for this.

**Install the GitHub CLI** from its official source. Packages of some distributions are too old for this check.

Debian, Ubuntu (as root, the commands from [cli.github.com](https://github.com/cli/cli/blob/trunk/docs/install_linux.md)):

```bash
install -d -m 755 /etc/apt/keyrings
curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg
chmod 644 /etc/apt/keyrings/githubcli-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list
apt-get update && apt-get install -y gh
```

Fedora: `sudo dnf install gh` · Arch, CachyOS: `sudo pacman -S github-cli` · other systems: [cli.github.com](https://cli.github.com).

**Check that your gh is suitable.** This must print three lines:

```bash
gh attestation verify --help | grep -oE -- '--(source-ref|deny-self-hosted-runners|signer-workflow)' | sort -u
```

**During the installation** you see one line per image, for example:

```text
✓ Image sha256:… is attested by the NuOrb image workflow for v0.7.8-dev.3 (nuorb) (verified)
```

If the check is not possible (no suitable gh, GitHub not reachable), the installer warns. In a terminal it asks whether to
continue without the check, and the default answer is **no**. With `--yes` or without a terminal it stops and changes nothing.
If an image has **no valid** proof of origin, the installer never starts it. Please do not skip this check.

**Check an image yourself** (here `gh` needs a login with `gh auth login`):

```bash
gh attestation verify oci://ghcr.io/anarki-lnx/nuorb:0.7.8-dev.3 --repo Anarki-LNX/nuorb \
  --signer-workflow Anarki-LNX/nuorb/.github/workflows/docker.yml --source-ref refs/tags/v0.7.8-dev.3
```

The digests of the preview are listed in [docs/quality.md](docs/quality.md#published-images).

## 4. Install the preview

```bash
curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.3/install.sh | bash -s -- --coding
```

- The installer loads only files of **this** pre-release, checks them against its `SHA256SUMS` and their signed provenance, and
  installs the images `0.7.8-dev.3`. It checks every image before it starts it ([section 3](#3-check-the-origin-of-the-images))
  and pins it to its digest.
- `--coding` also installs the coding sandbox and its proxy. Leave it out if you do not want coding, see the
  [guide](docs/guide.md#coding-sandbox).
- By default the images come from GitHub Container Registry, with `--registry dockerhub` from Docker Hub.
- German: add `--lang de`.

The installer asks only what it cannot detect: language, the address of this server, and your language model server (it finds
Ollama and other servers on the same machine itself). It checks the firewall and shows the rules it needs, and it runs them only
if you say yes. At the end it shows **the address of the admin panel and the setup code**.

**Options:** `--dir DIR` (default `~/nuorb`), `--ports 8443,8444`, `--lang en|de`, `--ip 192.168.1.50`,
`--llm http://192.168.1.50:11434`, `--registry ghcr|dockerhub`, `--name NAME` and different ports for a second installation,
`--no-firewall`, `--yes` (no questions). All options: `bash install.sh --help`.

### Docker Hub or GitHub Container Registry

Both have the same images with the same digests: `ghcr.io/anarki-lnx/nuorb*` (default) and `anarkilnx/nuorb*`
(`--registry dockerhub`). An update keeps the registry you chose.

### From a checkout

If you prefer the installer and compose files from the source code: `git clone https://github.com/Anarki-LNX/nuorb.git nuorb-src`,
`cd nuorb-src`, `git checkout v0.7.8-dev.3`, then `./install.sh --source docker --image-version 0.7.8-dev.3 --coding`.

### What the installer sets up

| Container | Image | Purpose |
|---|---|---|
| `nuorb` | `nuorb` | assistant, voice UI (port 8443), admin panel (port 8444), speech recognition and output |
| `nuorb-sandbox` | `nuorb-sandbox` | with `--coding`: the isolated workspace of project tasks |
| `nuorb-egress` | `nuorb-egress` | with `--coding`: the proxy, the only way out of the sandbox |

All three images always have the same version. Before it says "ready", the installer checks that NuOrb stays healthy and that
the sandbox has no way into your network. If the isolation is not right, it stops the sandbox and **coding stays off**.

### Known limits of the preview

- amd64 only. The provenance check needs a current GitHub CLI, otherwise the installer asks (default no).
- Do not run the one-liner `releases/latest/…` over a preview, see [updates](#9-updates).
- If the installer refuses an image without valid provenance, it never starts it. Then run `--rollback`, as it says.
- More limits and what is not tested: [STATUS.md](STATUS.md#known-limits), [docs/quality.md](docs/quality.md#gaps-and-known-errors).

## 5. Proxmox VE

### Proxmox script

> **Not yet tested on a real Proxmox host.** Script and template of the preview are checked with imitated Proxmox commands, and the
> template was built and checked. If you use it now, you are testing it with us. The preview is tried in an
> [existing LXC](#in-an-existing-lxc) with the Docker command.

In the shell of the Proxmox **host** (as root):

```bash
bash -c "$(curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.3/nuorb-lxc.sh)" _ --coding
```

The script creates an **unprivileged** Debian 12 LXC (4 cores, 6 GB RAM, 24 GB disk, `nesting` and `keyctl`), installs Docker
and the GitHub CLI from their official sources, then the preview with the same installer as above. At the end it shows the
address of the admin panel and the setup code. All options and the template: [docs/proxmox.md](docs/proxmox.md).

### In an existing LXC

1. Create an **unprivileged** Debian 12 LXC with 4 cores, 6 GB RAM and 24 GB disk.
2. On the Proxmox host, allow Docker in it: `pct set <ID> -features nesting=1,keyctl=1`, then restart the LXC.
3. Inside the LXC, install Docker from [docs.docker.com](https://docs.docker.com/engine/install/debian/) and the GitHub CLI
   ([section 3](#3-check-the-origin-of-the-images)).
4. Run the command from [section 4](#4-install-the-preview) inside the LXC.

Do not make the LXC privileged and do not loosen its AppArmor profile to get Docker running.

### Proxmox template

The pre-release page has `nuorb-lxc-0.7.8-dev.3-amd64.tar.zst` with its checksum. An LXC made from this template installs exactly
the preview 0.7.8-dev.3 at its first start, not the newest release. The template is not yet tested on a real Proxmox host either. Steps: [docs/proxmox.md](docs/proxmox.md#3-way-b-download-the-template).

## 6. Build from source

```bash
git clone --branch work-next https://github.com/Anarki-LNX/nuorb.git nuorb-src
cd nuorb-src
./install.sh --build --coding
```

This builds all images from the current development branch and installs them as above. It needs about 10 minutes and about
10 GB more free disk. The images are called `localhost/nuorb…`, so nothing with that name is ever downloaded. `work-next` can
contain changes that are newer than the preview and less tested.

## 7. First setup

1. Open the address the installer showed, for example `https://192.168.1.50:8444`. The browser warns about the certificate:
   NuOrb creates its own. Continue, or import `https://<server>:8443/nuorb-ca.crt` as a trusted certificate.
2. Enter the **setup code** and choose a password.
3. Follow the setup: name, language, voice and **the language model**.

Everything after that, from models to tasks: [docs/guide.md](docs/guide.md).

Lost the setup code? It is only shown until a password is set:
`docker compose -f ~/nuorb/compose.yaml logs nuorb | grep -i "setup code"`.

## 8. Network and firewall

| Port | What | Who needs it |
|---|---|---|
| 8443 | voice UI and app interface | paired phones and browsers in your home network |
| 8444 | admin panel | your browser in the home network |

**Never forward these ports on your router.** When you are away, use a VPN into your home network (WireGuard, Tailscale).
By default both ports only answer requests from private networks.

**ufw** (Ubuntu, Debian, Arch, CachyOS):

```bash
sudo ufw default allow routed                                             # containers may reach the internet
sudo ufw allow from 192.168.1.0/24 to any port 8443,8444 proto tcp        # your home network only
sudo ufw reload
```

**firewalld** (Fedora, openSUSE):

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.1.0/24 port port=8443 protocol=tcp accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.1.0/24 port port=8444 protocol=tcp accept'
sudo firewall-cmd --reload
```

Replace `192.168.1.0/24` with your home network.

## 9. Updates

- **To a newer preview:** run its command, that is the address with the new version, for example
  `curl -fsSL https://github.com/Anarki-LNX/nuorb/releases/download/v0.7.8-dev.4/install.sh | bash`. Settings, data, paired
  devices, coding and the registry stay. Before every update the installer saves the settings and the data volumes to
  `~/nuorb/backups/` (the last five are kept) and writes each step to `~/nuorb/update.log`.
- **From v0.7.7 or from 0.7.8-dev.2:** the same, with the command from [section 4](#4-install-the-preview). `--coding` adds coding.
- **A preview never changes by itself:** the installer only takes the pre-release you name, and only if it is the same or newer.
  It goes to a release only with `--switch-to-release`.
- **Do not run the one-liner `releases/latest/…` over a preview.** It belongs to the older release v0.7.7, whose installer does
  not know pre-releases yet.
- **In a Proxmox LXC:** `update --release v0.7.8-dev.4` inside the container, or on the host the script of the new preview with
  `update`. An `update` without a version stays on the installed preview (Debian, Docker, options like `--coding`).
- **The admin panel** only looks for releases. A preview is updated with the install command, not from the panel.
- **Going back:** `bash install.sh --rollback` (the installer is not kept in the folder: run the same `curl` command with
  `bash -s -- --rollback`) restores the backup made before the last update: version, settings and data. Projects in the sandbox
  are never rolled back.

## 10. Backups

The installer makes a backup before every update. For a backup of your own, stop NuOrb first. These volumes belong together:

| Volume | Content |
|---|---|
| `nuorb_data` | conversations, memory, settings of the assistant |
| `nuorb_state` | admin access, paired devices, certificates, tool rules |
| `nuorb_coding`, `nuorb_sandbox_work` | with coding: coding data and your projects in the sandbox |
| `nuorb_models` | speech models, can be downloaded again |

```bash
cd ~/nuorb && docker compose stop
docker run --rm -v nuorb_data:/d -v "$PWD":/b debian tar czf /b/nuorb-data.tgz --numeric-owner -C /d .
docker run --rm -v nuorb_state:/s -v "$PWD":/b debian tar czf /b/nuorb-state.tgz --numeric-owner -C /s .
docker compose start
```

The backups contain secrets (keys, password hashes). Keep them as private as the server.

## 11. Uninstall

```bash
./install.sh --uninstall
```

It asks before it removes anything. Data is only deleted after you type `DELETE`, or with `--delete-data`.

## 12. Troubleshooting

| Problem | Cause and fix |
|---|---|
| `permission denied … docker.sock` | `sudo usermod -aG docker $USER`, then log out and in again. |
| The installer stops at the origin check | Install a current `gh` ([section 3](#3-check-the-origin-of-the-images)) and check that github.com is reachable. Then run the same command again. |
| *Coding stays OFF* | The installer names the reason. Usually Docker is older than 28. Update Docker and run the installer again. Do not loosen the protection. |
| Setup code not shown yet | NuOrb is still starting (1 to 2 minutes on the first start). `docker compose -f ~/nuorb/compose.yaml logs nuorb` shows the progress. |
| *NuOrb is NOT ready* | The installer names the reason. `cd ~/nuorb && docker compose logs --tail 80 nuorb` shows more. |
| Language model not reachable | The model server listens only on 127.0.0.1: for Ollama set `OLLAMA_HOST=0.0.0.0`. Open its port on that computer for your home network, and for Docker (`172.16.0.0/12`) if it runs on the same machine. Use the IP address, not a `.local` name. See the [guide](docs/guide.md#local-models). |
| *context window … below 64,000* | Raise the context of the model server to 65536 and restart it. |
| No internet in the container, speech models stuck | The firewall drops container traffic. ufw: `sudo ufw default allow routed && sudo ufw reload`. firewalld: `sudo firewall-cmd --permanent --zone=trusted --add-interface=docker0 && sudo firewall-cmd --reload`. |
| *Port 8443 is already in use* | Install with other ports: `--ports 9443,9444`. |
| Browser: *connection not private* | Expected with NuOrb's own certificate. Continue, or import `https://<server>:8443/nuorb-ca.crt`. |
| Phone cannot connect | Same network or VPN? Port 8443 open for your home network? The address in the app is `https://<server>:8443`. |
| Proxmox LXC: Docker does not start | On the host: `pct set <ID> -features nesting=1,keyctl=1`, then restart the LXC. |

More technical details about the container: [docker/README.md](docker/README.md) (German, with an English summary).
