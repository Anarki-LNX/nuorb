# NuOrb installieren

[English](INSTALL.md) · [README](README.de.md) · [Anleitung](docs/guide.de.md)

Diese Anleitung installiert die **Development Preview 0.7.8-dev.2**. Sie ist eine öffentliche Testversion für **amd64**, kein
Release. Welche Wege praktisch erprobt sind: [docs/quality.de.md](docs/quality.de.md#praktische-installationen).

**Inhalt:** [1. Voraussetzungen](#1-voraussetzungen) · [2. Welcher Weg](#2-welcher-weg) ·
[3. Herkunft der Images prüfen](#3-herkunft-der-images-prüfen) · [4. Preview installieren](#4-preview-installieren) ·
[5. Proxmox VE](#5-proxmox-ve) · [6. Aus dem Quellcode bauen](#6-aus-dem-quellcode-bauen) · [7. Ersteinrichtung](#7-ersteinrichtung) ·
[8. Netz und Firewall](#8-netz-und-firewall) · [9. Updates](#9-updates) · [10. Datensicherung](#10-datensicherung) ·
[11. Deinstallieren](#11-deinstallieren) · [12. Fehlerbehebung](#12-fehlerbehebung)

## 1. Voraussetzungen

| | Benötigt |
|---|---|
| **Rechner** | Linux auf **amd64**: Heimserver, PC, VM oder Proxmox-LXC. Die Preview-Images gibt es nur für amd64 |
| **CPU und Speicher** | 4 Kerne, etwa **6 GB RAM**. NuOrb selbst darf bis zu 4 GB nutzen, die Coding-Sandbox bis zu 2 GB mehr |
| **Platte** | etwa **8 GB frei**. Eine Neuinstallation mit Coding belegte etwa 6,4 GB (Images 5,6 GB, Daten und Sprachmodelle 0,8 GB) |
| **Docker** | Docker Engine **28 oder neuer** mit Compose v2. Coding braucht außerdem seccomp, das bei Docker standardmäßig an ist |
| **GitHub-CLI** | `gh` in einer aktuellen Version, für die kryptografische Herkunftsprüfung, siehe [Abschnitt 3](#3-herkunft-der-images-prüfen) |
| **Sprachmodell** | ein Server für Sprachmodelle in deinem Netz: [Ollama](https://ollama.com), llama.cpp, vLLM, LM Studio oder ein anderer OpenAI-kompatibler Server, mit mindestens **64k Kontext** und Tool-Calling. Ein Cloud-Modell mit eigenem API-Schlüssel ist optional |
| **Internet** | einmalig für die Images (etwa 1,2 GB Download für NuOrb) und die Sprachmodelle (etwa 530 MB) |
| **Netz** | deine Geräte im selben Heimnetz wie der Server oder per VPN verbunden. Die Ports nie ins Internet freigeben |

Der Installer prüft Docker, Compose, deine Docker-Rechte und das Container-Netz und nennt den passenden Befehl für deine
Distribution, wenn etwas fehlt.

## 2. Welcher Weg

| Weg | Installiert | Praktisch erprobt |
|---|---|---|
| **[Preview von Docker Hub](#4-preview-installieren)** (empfohlen) | `anarkilnx/nuorb*:0.7.8-dev.2` | Ja: Neuinstallationen auf einem PC und in einem bestehenden Proxmox-LXC |
| **[Preview aus der GitHub Container Registry](#aus-der-github-container-registry)** | `ghcr.io/anarki-lnx/nuorb*:0.7.8-dev.2`, dieselben Images mit denselben Digests | Die Images wurden geprüft, eine Installation von dort nicht eigens |
| **[In einem bestehenden Proxmox-LXC](#in-einem-bestehenden-lxc)** | die Preview, in einem Debian-LXC, das du selbst anlegst | Ja |
| **[Aus dem Quellcode bauen](#6-aus-dem-quellcode-bauen)** | eigene Images aus dem Branch `work-next` | Ja, mit einem früheren Entwicklungsstand |
| **[Proxmox-Skript und -Template](#5-proxmox-ve)** | das ältere Release **v0.7.7**, nicht die Preview | Nicht mit der Preview |

Der Einzeiler `releases/latest/download/install.sh` und das Image-Tag `latest` installieren das ältere Release v0.7.7. Die neue
Generation von NuOrb ist darin nicht enthalten. Für die Preview die Befehle unten verwenden.

## 3. Herkunft der Images prüfen

Jedes veröffentlichte NuOrb-Image hat einen signierten Herkunftsnachweis von GitHub (Build Provenance). Er nennt den Workflow, der
das Image gebaut hat, und den Commit. Mit einer aktuellen GitHub-CLI prüft der Installer diesen Nachweis für jedes Image,
**bevor er etwas startet**, und legt das Image auf seinen Digest fest. Ein GitHub-Konto oder eine Anmeldung braucht es dafür nicht.

**Die GitHub-CLI installieren**, aus der offiziellen Quelle. Die Pakete mancher Distributionen sind für diese Prüfung zu alt.

Debian, Ubuntu (als root, die Befehle von [cli.github.com](https://github.com/cli/cli/blob/trunk/docs/install_linux.md)):

```bash
install -d -m 755 /etc/apt/keyrings
curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg -o /etc/apt/keyrings/githubcli-archive-keyring.gpg
chmod 644 /etc/apt/keyrings/githubcli-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list
apt-get update && apt-get install -y gh
```

Fedora: `sudo dnf install gh` · Arch, CachyOS: `sudo pacman -S github-cli` · andere Systeme: [cli.github.com](https://cli.github.com).

**Prüfen, ob dein gh geeignet ist.** Das muss drei Zeilen ausgeben:

```bash
gh attestation verify --help | grep -oE -- '--(source-ref|deny-self-hosted-runners|signer-workflow)' | sort -u
```

**Bei der Installation** erscheint je Image eine Zeile, zum Beispiel:

```text
✓ Image sha256:a3243403… ist vom NuOrb-Image-Workflow für 0.7.8-dev.2 (nuorb) attestiert (geprüft)
```

Ist die Prüfung nicht möglich (kein geeignetes gh, GitHub nicht erreichbar), warnt der Installer. Im Terminal fragt er, ob er
ohne Prüfung weitermachen soll, die Vorgabe ist **Nein**. Mit `--yes` oder ohne Terminal bricht er ab und ändert nichts. Hat ein
Image **keinen gültigen** Herkunftsnachweis, startet der Installer es nie. Bitte diese Prüfung nicht überspringen.

**Ein Image selbst prüfen** (dafür braucht `gh` eine Anmeldung mit `gh auth login`):

```bash
gh attestation verify oci://docker.io/anarkilnx/nuorb:0.7.8-dev.2 --repo Anarki-LNX/nuorb \
  --signer-workflow Anarki-LNX/nuorb/.github/workflows/docker.yml
```

Die Digests der Preview stehen in [docs/quality.de.md](docs/quality.de.md#veröffentlichte-images).

## 4. Preview installieren

```bash
git clone https://github.com/Anarki-LNX/nuorb.git nuorb-src
cd nuorb-src
git checkout ad4f916
./install.sh --source docker --image-version 0.7.8-dev.2 --registry dockerhub --coding --lang de
```

- `git checkout ad4f916` nimmt Installer und Compose-Dateien genau des Commits, aus dem die Preview-Images gebaut wurden.
  Neuere Commits auf `work-next` sind in diesen Images nicht enthalten.
- `--source docker` nimmt die Compose-Dateien aus diesem Checkout, `--image-version` wählt die Preview-Images.
- `--coding` installiert auch die Coding-Sandbox und ihren Proxy. Ohne Coding einfach weglassen, siehe die
  [Anleitung](docs/guide.de.md#coding-sandbox).

Der Installer fragt nur, was er nicht selbst erkennt: Sprache, die Adresse dieses Servers und deinen Server für Sprachmodelle
(Ollama und andere Server auf demselben Rechner findet er selbst). Er prüft die Firewall, zeigt die nötigen Regeln und führt sie
nur nach deinem Ja aus. Am Ende zeigt er **die Adresse des Admin-Panels und den Einrichtungscode**.

**Optionen:** `--dir ORDNER` (Vorgabe `~/nuorb`), `--ports 8443,8444`, `--lang de|en`, `--ip 192.168.1.50`,
`--llm http://192.168.1.50:11434`, `--name NAME` und andere Ports für eine zweite Installation, `--no-firewall`, `--yes` (keine
Fragen). Alle Optionen: `./install.sh --help`.

### Aus der GitHub Container Registry

`--registry dockerhub` durch `--registry ghcr` ersetzen. Die Images dort haben dieselben Digests wie auf Docker Hub.

### Was der Installer einrichtet

| Container | Image | Zweck |
|---|---|---|
| `nuorb` | `nuorb` | Assistent, Sprachoberfläche (Port 8443), Admin-Panel (Port 8444), Spracherkennung und Sprachausgabe |
| `nuorb-sandbox` | `nuorb-sandbox` | mit `--coding`: der abgeschottete Arbeitsplatz der Projektaufgaben |
| `nuorb-egress` | `nuorb-egress` | mit `--coding`: der Proxy, der einzige Weg aus der Sandbox hinaus |

Alle drei Images haben immer dieselbe Version. Bevor er „bereit“ meldet, prüft der Installer, dass NuOrb stabil läuft und die
Sandbox keinen Weg in dein Netz hat. Stimmt die Abschottung nicht, stoppt er die Sandbox, und **Coding bleibt aus**.

## 5. Proxmox VE

### In einem bestehenden LXC

So wurde die Preview auf Proxmox erprobt: ein Debian-12-LXC, das du selbst anlegst, mit Docker darin.

1. Ein **unprivilegiertes** Debian-12-LXC mit 4 Kernen, 6 GB RAM und 24 GB Platte anlegen.
2. Auf dem Proxmox-Host Docker darin erlauben: `pct set <ID> -features nesting=1,keyctl=1`, danach das LXC neu starten.
3. Im LXC Docker nach [docs.docker.com](https://docs.docker.com/engine/install/debian/) installieren, dazu `git` und die
   GitHub-CLI ([Abschnitt 3](#3-herkunft-der-images-prüfen)).
4. Die Befehle aus [Abschnitt 4](#4-preview-installieren) im LXC ausführen.

Das LXC nicht privilegiert machen und sein AppArmor-Profil nicht lockern, um Docker zum Laufen zu bringen.

### Proxmox-Skript und -Template

Das Skript `nuorb-lxc.sh` und das fertige Template auf der Release-Seite legen ein komplettes LXC an, installieren aber das
**ältere Release v0.7.7**. Fassungen von beiden für die neue Generation gibt es im Quellcode, sie wurden aber nicht auf einem
echten Proxmox-Host erprobt. Details: [docs/proxmox.de.md](docs/proxmox.de.md).

## 6. Aus dem Quellcode bauen

```bash
git clone --branch work-next https://github.com/Anarki-LNX/nuorb.git nuorb-src
cd nuorb-src
./install.sh --build --coding --lang de
```

Das baut alle Images aus dem aktuellen Entwicklungsbranch und installiert sie wie oben. Es braucht etwa 10 Minuten und zusätzlich
etwa 10 GB freie Platte. Die Images heißen `localhost/nuorb…`, darum wird unter diesem Namen nie etwas heruntergeladen. `work-next`
kann Änderungen enthalten, die neuer als die Preview und weniger geprüft sind.

## 7. Ersteinrichtung

1. Die Adresse öffnen, die der Installer gezeigt hat, zum Beispiel `https://192.168.1.50:8444`. Der Browser warnt wegen des
   Zertifikats: NuOrb erstellt ein eigenes. Fortfahren, oder `https://<server>:8443/nuorb-ca.crt` als vertrauenswürdig importieren.
2. Den **Einrichtungscode** eingeben und ein Passwort wählen.
3. Der Einrichtung folgen: Name, Sprache, Stimme und **das Sprachmodell**.

Alles Weitere, von Modellen bis zu Aufgaben: [docs/guide.de.md](docs/guide.de.md).

Einrichtungscode verloren? Er wird nur angezeigt, bis ein Passwort gesetzt ist:
`docker compose -f ~/nuorb/compose.yaml logs nuorb | grep -i "einrichtungscode\|setup code"`.

## 8. Netz und Firewall

| Port | Was | Wer braucht ihn |
|---|---|---|
| 8443 | Sprachoberfläche und App-Schnittstelle | gekoppelte Handys und Browser im Heimnetz |
| 8444 | Admin-Panel | dein Browser im Heimnetz |

**Diese Ports nie im Router freigeben.** Unterwegs ein VPN ins Heimnetz nutzen (WireGuard, Tailscale). Standardmäßig
beantworten beide Ports nur Anfragen aus privaten Netzen.

**ufw** (Ubuntu, Debian, Arch, CachyOS):

```bash
sudo ufw default allow routed                                             # Container dürfen ins Internet
sudo ufw allow from 192.168.1.0/24 to any port 8443,8444 proto tcp        # nur dein Heimnetz
sudo ufw reload
```

**firewalld** (Fedora, openSUSE):

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.1.0/24 port port=8443 protocol=tcp accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=192.168.1.0/24 port port=8444 protocol=tcp accept'
sudo firewall-cmd --reload
```

`192.168.1.0/24` durch dein Heimnetz ersetzen.

## 9. Updates

- **Denselben Installationsbefehl noch einmal ausführen**, aus demselben Checkout. Einstellungen, Daten, gekoppelte Geräte und
  Coding bleiben. Vor jedem Update sichert der Installer Einstellungen und Daten-Volumes nach `~/nuorb/backups/` (die letzten
  fünf bleiben) und schreibt jeden Schritt nach `~/nuorb/update.log`.
- **Eine neuere Preview:** `git fetch`, den dafür genannten Commit auschecken und dessen `--image-version` verwenden.
- **Das Admin-Panel** sucht nur nach Releases. Eine Preview-Installation wird mit dem Installationsbefehl aktualisiert, nicht im Panel.
- **Zurück:** `./install.sh --rollback` stellt die Sicherung vor dem letzten Update wieder her. Projekte in der Sandbox werden nie
  zurückgesetzt. Das Zurückgehen wurde von Hand zwischen zwei Builds aus dem Quellcode erprobt. Der automatische Rückweg der
  Update-Hilfe und das Zurückgehen zwischen veröffentlichten Images sind nicht geprüft, siehe
  [docs/quality.de.md](docs/quality.de.md#lücken-und-bekannte-fehler).

## 10. Datensicherung

Vor jedem Update sichert der Installer selbst. Für eine eigene Sicherung NuOrb vorher stoppen. Diese Volumes gehören zusammen:

| Volume | Inhalt |
|---|---|
| `nuorb_data` | Gespräche, Gedächtnis, Einstellungen des Assistenten |
| `nuorb_state` | Admin-Zugang, gekoppelte Geräte, Zertifikate, Werkzeug-Regeln |
| `nuorb_coding`, `nuorb_sandbox_work` | mit Coding: Coding-Daten und deine Projekte in der Sandbox |
| `nuorb_models` | Sprachmodelle, lassen sich neu laden |

```bash
cd ~/nuorb && docker compose stop
docker run --rm -v nuorb_data:/d -v "$PWD":/b debian tar czf /b/nuorb-data.tgz --numeric-owner -C /d .
docker run --rm -v nuorb_state:/s -v "$PWD":/b debian tar czf /b/nuorb-state.tgz --numeric-owner -C /s .
docker compose start
```

Die Sicherungen enthalten Geheimnisse (Schlüssel, Passwort-Hashes). Sie so privat halten wie den Server.

## 11. Deinstallieren

```bash
./install.sh --uninstall
```

Er fragt, bevor er etwas entfernt. Daten werden erst gelöscht, wenn du `DELETE` eintippst, oder mit `--delete-data`.

## 12. Fehlerbehebung

| Problem | Ursache und Lösung |
|---|---|
| `permission denied … docker.sock` | `sudo usermod -aG docker $USER`, danach ab- und wieder anmelden. |
| Der Installer bricht bei der Herkunftsprüfung ab | Ein aktuelles `gh` installieren ([Abschnitt 3](#3-herkunft-der-images-prüfen)) und prüfen, ob github.com erreichbar ist. Dann denselben Befehl noch einmal. |
| *Coding bleibt AUS* | Der Installer nennt den Grund. Meist ist Docker älter als 28. Docker aktualisieren und den Installer noch einmal ausführen. Den Schutz nicht lockern. |
| Einrichtungscode noch nicht zu sehen | NuOrb startet noch (beim ersten Start 1 bis 2 Minuten). `docker compose -f ~/nuorb/compose.yaml logs nuorb` zeigt den Fortschritt. |
| *NuOrb ist NICHT bereit* | Der Installer nennt den Grund. `cd ~/nuorb && docker compose logs --tail 80 nuorb` zeigt mehr. |
| Sprachmodell nicht erreichbar | Der Modellserver lauscht nur auf 127.0.0.1: bei Ollama `OLLAMA_HOST=0.0.0.0` setzen. Seinen Port auf diesem Rechner für das Heimnetz öffnen, und für Docker (`172.16.0.0/12`), wenn er auf demselben Rechner läuft. Die IP-Adresse verwenden, keinen `.local`-Namen. Siehe die [Anleitung](docs/guide.de.md#lokale-modelle). |
| *Kontextfenster … unter 64.000* | Den Kontext des Modellservers auf 65536 erhöhen und ihn neu starten. |
| Kein Internet im Container, Sprachmodelle hängen | Die Firewall verwirft Container-Verkehr. ufw: `sudo ufw default allow routed && sudo ufw reload`. firewalld: `sudo firewall-cmd --permanent --zone=trusted --add-interface=docker0 && sudo firewall-cmd --reload`. |
| *Port 8443 ist schon belegt* | Mit anderen Ports installieren: `--ports 9443,9444`. |
| Browser: *Verbindung nicht privat* | Mit NuOrbs eigenem Zertifikat erwartet. Fortfahren, oder `https://<server>:8443/nuorb-ca.crt` importieren. |
| Handy verbindet sich nicht | Selbes Netz oder VPN? Port 8443 fürs Heimnetz offen? Die Adresse in der App ist `https://<server>:8443`. |
| Proxmox-LXC: Docker startet nicht | Auf dem Host: `pct set <ID> -features nesting=1,keyctl=1`, danach das LXC neu starten. |

Mehr technische Details zum Container: [docker/README.md](docker/README.md).
