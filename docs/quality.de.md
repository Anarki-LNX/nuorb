# Qualität und Nachweise

[English](quality.md) · [README](../README.de.md) · [Stand](../STATUS.de.md)

Diese Seite nennt, was geprüft wurde, mit Version, Commit und Quelle, und was **nicht** geprüft wurde. Sie beschreibt die
**Development Preview 0.7.8-dev.3**, gebaut aus Commit `f3b5fa3` (Tag `v0.7.8-dev.3`).

**So liest du sie:** Die Zeilen sind verschiedene Arten von Prüfungen. Bitte die Zahlen nicht addieren. Ein wiederholter Lauf
derselben Prüfungen zählt einmal. Praktische Tests liefen auf amd64 mit Docker 29 und einem lokalen Qwen-Modell über Ollama auf
einem PC (AMD RX 7800 XT, Linux). Bestandene Prüfungen heißen nicht, dass jeder Test jederzeit besteht: siehe
[Lücken und bekannte Fehler](#lücken-und-bekannte-fehler).

**Inhalt:** [Automatisierte Tests](#automatisierte-tests) · [Sandbox- und Sicherheitslauf](#sandbox--und-sicherheitslauf) ·
[Aufgaben abbrechen](#aufgaben-abbrechen) · [Veröffentlichte Images](#veröffentlichte-images) ·
[Praktische Installationen](#praktische-installationen) · [Browser und Orb](#browser-und-orb) · [Android](#android) ·
[Lücken und bekannte Fehler](#lücken-und-bekannte-fehler)

## Automatisierte Tests

| Prüfung | Quelle | Ergebnis |
|---|---|---|
| Unit-Tests und Tests mit nachgebildeten Diensten | [Lauf zu `f3b5fa3`](https://github.com/Anarki-LNX/nuorb/actions/runs/47065619241) | **2125 bestanden**, 22 übersprungen, 0 fehlgeschlagen |
| Dieselben Tests vor der Veröffentlichung der Preview | [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441), Tag `v0.7.8-dev.3` | 2125 bestanden, 22 übersprungen, 0 fehlgeschlagen |
| Linter: ruff, mypy, shellcheck | beide Läufe | keine Befunde |
| Bekannte Schwachstellen in den Python-Paketen des Images (pip-audit) | beide Läufe | keine |
| End-to-End-Test des Docker-Images, Migrationstest von v0.7.7 | Veröffentlichungslauf | keine Fehler, aber **unvollständig**: Drei Abschnitte brauchen die Coding-Sandbox, die der CI-Runner nicht hat (5c, 5d, 13). Sie deckt der lokale Lauf unten ab |

Die Unit-Tests umfassen Tests des Installers (auch Updates zwischen Vorabversionen und den Rückweg), des Aufgabensystems, der
Regeln der Coding-Sandbox, des Abbruchs, der Spracheingabe im Panel und des Orbs.

## Sandbox- und Sicherheitslauf

| Prüfung | Quelle | Ergebnis |
|---|---|---|
| Abschottung der Sandbox, Datei- und Werkzeugregeln, in einem eigenen lokalen Testaufbau mit Mock-Modell, Images lokal gebaut aus demselben Produktcode wie `f3b5fa3` | Stand der Preview vor dem Tag | **603 bestanden** (166 Sandbox, 206 Dateiregeln, 231 Werkzeugregeln), 0 fehlgeschlagen, 0 übersprungen, dazu Neustart mit erhaltenem SSH-Zugang |
| Derselbe Lauf mit einem früheren Stand | `25fee00` | 601 bestanden, 0 fehlgeschlagen, 0 übersprungen |
| Absichtlich in die Installation eingebaute Fehler | früherer Entwicklungsstand | 36 von 36 von den Tests gefunden. Das prüft die Tests, es sind nicht 36 weitere Produkttests |

Der Lauf mit 603 Prüfungen nutzte lokal gebaute Images, nicht die veröffentlichten. Abschottung und Bereitschaft der Sandbox mit
den veröffentlichten Images prüft der Installer bei jeder Installation, siehe [Praktische Installationen](#praktische-installationen).

## Aufgaben abbrechen

Entwicklungsstand `25fee00`, echter Hermes und echte Prozesse, Mock-Modell:

| Prüfung | Ergebnis |
|---|---|
| Abbruch im NuOrb-Container, in der Sandbox und bei angehaltener Sandbox | 72, 18 und 9 Prüfungen bestanden, 0 fehlgeschlagen |
| Prozesse, die einen weiteren starten und enden, je Container 170 Läufe | der alte Code meldete das Ende in 81 Läufen zu früh, der neue in 0 |
| Absichtlich in den Abbruch-Code eingebaute Fehler | 23 von 23 von den Tests gefunden |

Für 0.7.8-dev.3 wurde der sporadisch scheiternde Test `test_abgekoppelter_prozess_im_container` untersucht. Ursache war ein
Wettlauf in der Vorbedingung des Tests (eine Zwischenstufe beim Abspalten des Prozesses), kein Fehler im Abbruch:

| Prüfung | Ergebnis |
|---|---|
| Testdatei im NuOrb-Image, vorher 6 von 30 Läufen gescheitert | nach der Korrektur des Tests 40 von 40 |
| Prozesssuche des Abbruchs während 6000 Übergaben an abgekoppelte Prozesse | nie fälschlich „beendet“ gemeldet |
| Abbruch mit echtem Qwen-Modell und echter Sandbox: Vordergrund, `setsid`, `nohup`, Enkelprozess, fremder Prozess | 12 von 12, belegt mit den Prozesslisten |

## Veröffentlichte Images

Die Preview-Images hat der [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47067968441) aus dem Tag `v0.7.8-dev.3` (Commit `f3b5fa3`) gebaut und
veröffentlicht, **nur für linux/amd64**. Der Image-Scan (Grype) lief mit unveränderten Regeln und ließ die Veröffentlichung zu.

| Image | Digest (gleich auf GitHub und Docker Hub) |
|---|---|
| `nuorb` | `sha256:d6652e1cfacbecdd96636b06df098675ae8f0bcb81ca905e9252332e03fe5174` |
| `nuorb-sandbox` | `sha256:e1630e29c6668d65e5528f66f2e79cfa35c7efc4df0611ca792f22c31083aceb` |
| `nuorb-egress` | `sha256:0335714e1a6300c23b2ec71b5bd88a6f9681eabde43fe22e0b8b07e5eb6a0c37` |

**56 von 56 Prüfungen der Images** von außen, ohne Konto:

- jedes Image ist ohne Anmeldung lesbar, sein Digest ist auf GitHub und Docker Hub gleich, und seine einzige Plattform ist linux/amd64;
- die Labels nennen Version `0.7.8-dev.3` und Commit `f3b5fa3`;
- der **kryptografische Herkunftsnachweis** ist gültig. Sein Zertifikat nennt den Workflow `docker.yml`, das Tag `v0.7.8-dev.3`, den
  Commit und diesen Lauf. Ein falscher Workflow und ein falscher Commit werden abgelehnt.

**Release-Dateien:** Die 11 Dateien und das LXC-Template stimmen mit `SHA256SUMS` überein und mit dem Stand des Tags (bis auf die
eingetragene Version). Der Herkunftsnachweis von `SHA256SUMS`, `install.sh` und `nuorb-lxc.sh` ist an das Tag gebunden, mit dem Tag
`v0.7.7` wird er abgelehnt.

**Unverändert:** alle 30 vorher vorhandenen Image-Tags beider Registries (auch `latest` und `0.7.7`, `0.7.8-dev.1`, `0.7.8-dev.2`), alle
Branches und Tags außer `work-next` und dem neuen Tag, das Release v0.7.7. Es bleibt „Latest“, `releases/latest/download/install.sh`
installiert weiter v0.7.7.

## Praktische Installationen

Mit dem **veröffentlichten Einzeiler**, echten Images und echter Herkunftsprüfung, auf einem PC, Coding an:

| Installation | Was geprüft wurde | Ergebnis |
|---|---|---|
| **Neuinstallation aus der GitHub Container Registry** | Herkunft von `SHA256SUMS` und aller drei Images kryptografisch geprüft, Digests gleich den veröffentlichten, Sandbox gesund und abgeschottet, Admin eingerichtet, Gerät gekoppelt, derselbe Befehl noch einmal, alle Daten danach erhalten | 9 von 9 |
| **Neuinstallation von Docker Hub** (`--registry dockerhub`) | dasselbe | 9 von 9 |
| **Update von 0.7.8-dev.2 auf 0.7.8-dev.3** mit demselben Befehl, ohne weitere Option | Datenerhalt (Anmeldung mit altem Passwort, Gerät mit altem Token, Heim-CA, Daten und Zustand), Coding und Registry-Wahl bleiben, Sicherung vorher, `--rollback` zurück auf 0.7.8-dev.2 mit altem Digest und alten Daten, erneutes Update | 14 von 14 |

In einem **lokalen Nachbau des Releases** (eigene Registry und eigener Release-Server, Images lokal aus denselben Quellen, Herkunftsnachweise
nachgebildet, nicht signiert):

| Installation | Ergebnis |
|---|---|
| Update von **v0.7.7** (echtes Release von GitHub) auf 0.7.8-dev.3 mit `--coding`, `--rollback` auf v0.7.7, erneutes Update | Anmeldung, Gerät, Token, Heim-CA und Daten erhalten, Coding an |
| Gegenproben: ältere Vorabversion, v0.7.7 über der Preview, manipulierte Datei, Image ohne Herkunftsnachweis | alle abgelehnt, ein Image ohne Nachweis startet nie |
| Stabiler Einzeiler von v0.7.7 über der Preview | startet NuOrb ohne Zustands-Volume (Anmeldung, Geräte und Heim-CA fehlen). `--rollback` mit dem Befehl der Preview holt alles zurück. Dieser Fehler im Rückweg wurde dabei gefunden und vor dem Tag behoben |

Frühere Preview: `0.7.8-dev.2` lief als Neuinstallation in einem **bestehenden Proxmox-LXC** (Debian 12, unprivilegiert, `nesting`
und `keyctl`) und wird dort genutzt. **Proxmox-Skript und -Template wurden noch nicht auf einem echten Proxmox-Host getestet**, nur
mit nachgebildeten Proxmox-Befehlen (73 von 73). Das Template wurde gebaut und geprüft: Es enthält das Tag der Preview und installiert
beim ersten Start genau diese.

## Browser und Orb

Auf einem PC (AMD RX 7800 XT, Linux), kurze Läufe. Die Prüfungen mit Beispieldaten nutzten einen lokalen Vorschauserver mit den
echten Dateien des Panels.

| Prüfung | Ergebnis |
|---|---|
| Echte Wiedergabe in Chromium mit drei Piper-Aufnahmen | die Bewegung passte zur Lautstärke der Datei (Korrelation 0,88 bis 0,92), mit 30 ms Verzögerung. Um eine Sekunde verschoben höchstens 0,24 |
| Maus, echte Klicks, Pfeiltasten, Stopp, Ausklingen, 25-mal öffnen und schließen | 18 von 18. Nichts hat sich verschoben, keine Listener oder Seitenelemente blieben zurück |
| Bildrate bei 1440 x 900 (Ruhe, Nachdenken, Arbeiten) | Chromium 60 Bilder pro Sekunde. Firefox 161 etwa 60 (nur in Ruhe) |
| Ohne Grafikkarte (Software-Rendering) | etwa 31 Bilder pro Sekunde in der niedrigsten Stufe. Reduzierte Bewegung: 12 |
| 14 Fenstergrößen von 320 x 568 bis 3440 x 1440 | der Orb war nie abgeschnitten |
| Echter Server mit den Images von `0.7.8-dev.2` | 9 von 9. Mit `0.7.8-dev.3` nicht wiederholt, der Orb selbst (`orb-living.js`) ist unverändert |
| Spracheingabe im Panel (neu in 0.7.8-dev.3), echter Server und Chromium mit nachgebildetem Mikrofon | Server 11 von 11, Browser 21 von 21. **Kein echtes Mikrofon getestet** |

## Android

Die Android-App ist nicht öffentlich erschienen, ihr Quellcode liegt nicht in diesem Repository. Eine Entwicklungsversion hat
Aufgabenfunktionen mit **169 eigenen automatisierten Tests**. Sie wurden **nicht** auf einem Handy getestet und noch nicht
unabhängig geprüft.

## Lücken und bekannte Fehler

- **Proxmox:** Skript und Template der Preview sind **nicht auf einem echten Proxmox-Host getestet**.
- **Nicht getestet:** arm64, das Update von v0.7.7 mit veröffentlichten Images (nur im lokalen Nachbau), die Spracheingabe mit
  einem echten Mikrofon, der Lauf mit 603 Prüfungen mit den veröffentlichten Images.
- **Zurückgehen:** zwischen den veröffentlichten Previews belegt, auf v0.7.7 nur im lokalen Nachbau. Der automatische Rückweg der
  Update-Hilfe im Panel ist nicht geprüft, der größere Rollback-Test ist nicht bestanden.
- **Stabiler Einzeiler über einer Preview:** siehe oben. v0.7.7 lässt sich nicht mehr ändern, darum warnen die Anleitungen davor.
- Lehnt der Installer ein Image ohne gültigen Herkunftsnachweis ab, startet er es nie, die Einstellungen nennen aber schon die neue
  Version, bis `--rollback` läuft.
- In einem lokalen Migrationslauf scheiterte eine Prüfung einmal, weil ein Prozess des Benutzers `hermes` nicht lesbar war. Im
  End-to-End-Test scheiterte Abschnitt 6 der Dateiregeln einmal. Beide Ursachen sind nicht belegt. Die Prüfungen wurden nicht
  gelockert, diese Fehler können also wiederkommen.
- End-to-End- und Migrationstests in der CI sind unvollständig (5c, 5d, 13), siehe oben.
- **Der Orb wurde nicht geprüft** auf echten Handys und Tablets (nur ihre Fenstergrößen), in Safari, mit schwächeren Grafikkarten,
  in langen Läufen, mit Bluetooth-Lautsprechern, mit Vorleseprogrammen, und sein Kontrast wurde nicht gemessen.
- Die Grenzen des Produkts selbst (zum Beispiel beim Abbruch und in der Coding-Sandbox) stehen in
  [STATUS.de.md](../STATUS.de.md#bekannte-grenzen). Vor einem Release von 0.7.8 müssen die offenen Sicherheitspunkte noch geschlossen werden.

Testergebnisse jedes Laufs: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
