# Qualität und Nachweise

[English](quality.md) · [README](../README.de.md) · [Stand](../STATUS.de.md)

Diese Seite nennt, was geprüft wurde, mit Version, Commit und Quelle, und was **nicht** geprüft wurde. Sie beschreibt die
**NuOrb v0.7.8**, gebaut aus Commit `5649b8e` (Tag `v0.7.8`).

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
| Unit-Tests und Tests mit nachgebildeten Diensten | [Lauf zu `5649b8e`](https://github.com/Anarki-LNX/nuorb/actions/runs/47103125033) | **2129 bestanden**, 22 übersprungen, 0 fehlgeschlagen |
| Dieselben Tests vor der Veröffentlichung | [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740), Tag `v0.7.8` | 2129 bestanden, 22 übersprungen, 0 fehlgeschlagen |
| Linter: ruff, mypy, shellcheck | beide Läufe | keine Befunde |
| Bekannte Schwachstellen in den Python-Paketen des Images (pip-audit) | beide Läufe | keine |
| End-to-End-Test des Docker-Images, Migrationstest | Veröffentlichungslauf | keine Fehler, aber **unvollständig**: Drei Abschnitte brauchen die Coding-Sandbox, die der CI-Runner nicht hat (5c, 5d, 13). Sie deckt der lokale Lauf unten ab |

Die Unit-Tests umfassen Tests des Installers (auch: ältere Installationen bleiben unverändert, nur amd64), des Aufgabensystems,
der Regeln der Coding-Sandbox, des Abbruchs, der Spracheingabe im Panel und des Orbs.

## Sandbox- und Sicherheitslauf

| Prüfung | Quelle | Ergebnis |
|---|---|---|
| Abschottung der Sandbox, Datei- und Werkzeugregeln, in einem eigenen lokalen Testaufbau mit Mock-Modell, Images lokal gebaut aus dem Release-Stand | Stand von v0.7.8 vor dem Tag | **603 bestanden** (166 Sandbox, 206 Dateiregeln, 231 Werkzeugregeln), 0 fehlgeschlagen, 0 übersprungen, dazu Neustart mit erhaltenem SSH-Zugang |
| Absichtlich in die Installation eingebaute Fehler | früherer Entwicklungsstand | 36 von 36 von den Tests gefunden. Das prüft die Tests, es sind nicht 36 weitere Produkttests |

Abschottung und Bereitschaft der Sandbox mit den veröffentlichten Images prüft der Installer bei jeder Installation, siehe
[Praktische Installationen](#praktische-installationen). Bekannte Restrisiken der Sandbox (S5 bis S7) und warum sie den Release
nicht sperren: [coding-sandbox.md, Abschnitt 14](../docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).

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

Die Images hat der [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/47106859740) aus dem Tag `v0.7.8` (Commit `5649b8e`) gebaut und veröffentlicht,
**nur für linux/amd64**. Der Image-Scan (Grype) lief mit unveränderten Regeln und ließ die Veröffentlichung zu.

| Image | Digest (gleich auf GitHub und Docker Hub) |
|---|---|
| `nuorb` | `sha256:e5d9f18c3e771996bf43d354e0e3b36cb2faa8b628774124728f6ac896000310` |
| `nuorb-sandbox` | `sha256:9b646a3c8bab3fa92fbafa29ed2ca04dfd5693217d7582d025ac6a551c8ae778` |
| `nuorb-egress` | `sha256:bdcf43b51120c84808122e2d171b72057cc36b15752f493827a2fc05aa03d8d6` |

**56 von 56 Prüfungen der Images** von außen, ohne Konto: ohne Anmeldung lesbar, Digest auf GitHub und Docker Hub gleich, einzige
Plattform linux/amd64, Labels nennen `0.7.8` und `5649b8e`, der **kryptografische Herkunftsnachweis** nennt `docker.yml`, das Tag
`v0.7.8`, den Commit und diesen Lauf. Ein falscher Workflow und ein falscher Commit werden abgelehnt.

**Release-Dateien:** Die 11 Dateien und das LXC-Template stimmen mit `SHA256SUMS` und dem Stand des Tags überein (bis auf die
eingetragene Version). Der Herkunftsnachweis ist an das Tag gebunden, mit einem anderen Tag wird er abgelehnt.

**Unverändert:** alle vorher vorhandenen Versions-Tags beider Registries, alle früheren Releases, Branches und Tags.
**`latest`** wurde danach ohne neuen Build auf genau diese drei Digests gesetzt, auf beiden Registries (vorher war `nuorb:latest`
0.7.7, `sha256:31750c0c…`), und von außen geprüft, auch die Herkunft.

## Praktische Installationen

Mit den Release-Dateien und Images von **v0.7.8**, echter Herkunftsprüfung:

| Installation | Was geprüft wurde | Ergebnis |
|---|---|---|
| **Neuinstallation aus der GitHub Container Registry** auf einem PC, Coding an | Herkunft von `SHA256SUMS` und aller drei Images kryptografisch geprüft, Digests gleich den veröffentlichten, Sandbox gesund und abgeschottet, Admin eingerichtet, Gerät gekoppelt, derselbe Befehl noch einmal, alle Daten danach erhalten | 9 von 9 |
| **Neuinstallation von Docker Hub** (`--registry dockerhub`) | dasselbe | 9 von 9 |
| **Proxmox-Skript** auf einem echten Proxmox-Host (Proxmox VE 9.2), neuer LXC, `--coding` | Version 0.7.8 mit dem veröffentlichten Digest, alle drei Container gesund | bestanden, vom Maintainer |
| **Proxmox-Template** auf demselben Host, neuer LXC | Prüfsumme des Templates, Erststart installiert genau v0.7.8, Herkunft des Images geprüft, NuOrb läuft, Einrichtungscode | bestanden, vom Maintainer |
| **Eine ältere Installation** (echtes v0.7.7 mit Admin, Gerät und Daten) mit dem Installer von v0.7.8: Update-Knopf, `update` im LXC, Einzeiler, neuer Ordner mit altem Namen, `--coding`, `--rollback`, `--uninstall --delete-data` | Abbruch auf allen Wegen, Ordner, alle Volumes und Container per Prüfsumme unverändert, Anmeldung, Gerät und Heim-CA danach in Ordnung | bestanden |

Die beiden Docker-Installationen liefen vor der Veröffentlichung: Die Release-Dateien kamen byte-gleich aus dem Entwurf über einen
lokalen Server, Images, Registries und Herkunftsprüfung waren echt.

Mit der Vorabversion **0.7.8-dev.3** (gleicher Produktcode, ohne die Prüfung auf ältere Installationen): Update von 0.7.8-dev.2 mit
allen Daten, Rückweg und erneutes Update (14 von 14), Proxmox-Skript auf einem echten Host mit Wiederaufnahme nach Unterbrechung.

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

- **Nur Neuinstallation:** v0.7.8 aktualisiert keine älteren Installationen. Ältere Panels zeigen v0.7.8 als Update an, der Knopf
  scheitert dann ohne Änderung. Das alte `update` in einem LXC aktualisiert vorher noch Debian und Docker.
- **Coding-Sandbox (S5 bis S7):** Egress-Proxy ohne eigene Netzregeln, keine Plattengrenze, kurzer Speicherdruck beim Rückweg
  `sync_back`. Einstufung als Nicht-Blocker mit Gründen: [coding-sandbox.md, Abschnitt 14](../docker/sandbox/coding-sandbox.md#14-restrisiken-in-v078).
- **Erweiterter Werkzeugmodus** (Vorgabe aus): Plugins, MCP-Server, Hooks und Ausführung ohne Werkzeugaufruf sind dort erlaubt.
- **Nicht getestet:** arm64 (es gibt keine Images), Coding nachträglich im Template-LXC (`update --coding`), die Spracheingabe mit
  einem echten Mikrofon, der automatische Rückweg der Update-Hilfe im Panel (der größere Rollback-Test ist nicht bestanden).
- In einem lokalen Migrationslauf scheiterte eine Prüfung einmal, weil ein Prozess des Benutzers `hermes` nicht lesbar war. Im
  End-to-End-Test scheiterte Abschnitt 6 der Dateiregeln einmal. Ein Unit-Test der Diff-Kürzung scheiterte einmal unter Last und
  bestand danach. Die Ursachen sind nicht belegt, die Prüfungen wurden nicht gelockert.
- End-to-End- und Migrationstests in der CI sind unvollständig (5c, 5d, 13), siehe oben.
- **Der Orb wurde nicht geprüft** auf echten Handys und Tablets (nur ihre Fenstergrößen), in Safari, mit schwächeren Grafikkarten,
  in langen Läufen, mit Bluetooth-Lautsprechern, mit Vorleseprogrammen, und sein Kontrast wurde nicht gemessen.
- Die Grenzen des Produkts selbst (zum Beispiel beim Abbruch und in der Coding-Sandbox) stehen in
  [STATUS.de.md](../STATUS.de.md#bekannte-grenzen).

Testergebnisse jedes Laufs: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
