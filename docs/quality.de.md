# Qualität und Nachweise

[English](quality.md) · [README](../README.de.md) · [Stand](../STATUS.de.md)

Diese Seite nennt, was geprüft wurde, mit Version, Commit und Quelle, und was **nicht** geprüft wurde. Sie beschreibt die
**Development Preview 0.7.8-dev.2**, gebaut aus Commit `ad4f916`.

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
| Unit-Tests und Tests mit nachgebildeten Diensten | [Referenzlauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46734845505), Commit `ad4f916` | **2111 bestanden**, 17 übersprungen, 0 fehlgeschlagen |
| Dieselben Tests vor der Veröffentlichung der Preview | [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621), Commit `ad4f916` | 2111 bestanden, 17 übersprungen, 0 fehlgeschlagen |
| Linter: ruff, mypy, shellcheck | beide Läufe | keine Befunde |
| Bekannte Schwachstellen in den Python-Paketen des Images (pip-audit) | beide Läufe | keine |
| End-to-End-Test des Docker-Images, Migrationstest von v0.7.7 | beide Läufe | keine Fehler, aber **unvollständig**: Drei Abschnitte brauchen die Coding-Sandbox, die der CI-Runner nicht hat (5c, 5d, 13). Sie deckt der lokale Lauf unten ab |

Die Unit-Tests umfassen Tests des Installers, des Aufgabensystems, der Regeln der Coding-Sandbox, des Abbruchs und des neuen Orbs.

## Sandbox- und Sicherheitslauf

| Prüfung | Quelle | Ergebnis |
|---|---|---|
| Abschottung der Sandbox, Datei- und Werkzeugregeln, in einem eigenen lokalen Testaufbau mit Mock-Modell | Entwicklungsstand `25fee00` | **601 bestanden** (164 Sandbox, 206 Dateiregeln, 231 Werkzeugregeln), 0 fehlgeschlagen, 0 übersprungen |
| Dieselben Sandbox-Prüfungen auf einem mit `install.sh` installierten System | früherer Entwicklungsstand | 156 bestanden, 0 fehlgeschlagen, 1 übersprungen (vom Lauf oben abgedeckt). Eine Wiederholung, keine zusätzlichen Prüfungen |
| Absichtlich in die Installation eingebaute Fehler | früherer Entwicklungsstand | 36 von 36 von den Tests gefunden. Das prüft die Tests, es sind nicht 36 weitere Produkttests |

Zwischen `25fee00` und der Preview haben sich das Admin-Panel (der neue Orb), Tests und die Basispakete des Egress-Images geändert.
Der Code von Sandbox, Policy und Abbruch nicht. Der volle Lauf mit 601 Prüfungen wurde mit den veröffentlichten Preview-Images
**nicht** wiederholt.

## Aufgaben abbrechen

Entwicklungsstand `25fee00`, echter Hermes und echte Prozesse, Mock-Modell:

| Prüfung | Ergebnis |
|---|---|
| Abbruch im NuOrb-Container, in der Sandbox und bei angehaltener Sandbox | 72, 18 und 9 Prüfungen bestanden, 0 fehlgeschlagen |
| Prozesse, die einen weiteren starten und enden, je Container 170 Läufe | der alte Code meldete das Ende in 81 Läufen zu früh, der neue in 0 |
| Absichtlich in den Abbruch-Code eingebaute Fehler | 23 von 23 von den Tests gefunden |

## Veröffentlichte Images

Die Preview-Images hat der [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621) aus Commit `ad4f916`
gebaut und veröffentlicht, **nur für linux/amd64**. Der Image-Scan (Grype) lief mit unveränderten Regeln und ließ die
Veröffentlichung zu.

| Image | Digest (gleich auf GitHub und Docker Hub) |
|---|---|
| `nuorb` | `sha256:a3243403e1e67d72a757cd226bd58e10d9754b6ad480d7bb211cd31aafc72ea6` |
| `nuorb-sandbox` | `sha256:0c2a1e40a3dc2962a293d53489e339e15268f54072eab7a167dfd70dad0aae73` |
| `nuorb-egress` | `sha256:fdd0891fa3812495c013e754f93f3bb9c9428b0ebf2695eff55732f917c63cdf` |

**64 von 64 Prüfungen** von außen, ohne Konto, nach der Veröffentlichung:

- jedes Image ist ohne Anmeldung lesbar, sein Digest ist auf GitHub und Docker Hub gleich, und seine einzige Plattform ist linux/amd64;
- die Labels nennen Version `0.7.8-dev.2` und Commit `ad4f916`;
- der **kryptografische Herkunftsnachweis** ist gültig. Sein Zertifikat nennt den Workflow `docker.yml`, den Branch `work-next`, den
  Commit und diesen Lauf. Ein falscher Workflow und ein falscher Commit werden abgelehnt;
- die frühere Preview `0.7.8-dev.1`, das Release `0.7.7`, das Tag `latest`, alle Branches, Tags und Releases sind unverändert.

## Praktische Installationen

| Installation | Was geprüft wurde | Ergebnis |
|---|---|---|
| **Neuinstallation der Preview** von Docker Hub auf einem PC, Coding an, Herkunftsprüfung an, lokales Qwen-Modell | Herkunft aller drei Images, Einrichtung, ein Gespräch, eine allgemeine Aufgabe, eine Projektaufgabe in der Sandbox, eine Projektaufgabe ohne Projekt und mit unbekanntem Projekt (beide abgelehnt), Abbruch während der Ausführung | Einrichtung 8 von 8, Aufgaben 6 von 6 |
| Dieselbe Installation in Chromium | der neue Orb mit echter Auslieferung, Content Security Policy, echter Piper-Stimme und dem lokalen Modell | 9 von 9 |
| **Neuinstallation der Preview in einem bestehenden Proxmox-LXC** (Debian 12, unprivilegiert, `nesting` und `keyctl`), GitHub-CLI aus der offiziellen Quelle | Installer, Herkunft aller drei Images, Gesundheit und Abschottung der Sandbox, Admin-Panel und Sprachoberfläche mit geprüftem Zertifikat erreichbar, die Orb-Datei ist gleich der aus `ad4f916` | installiert und in Betrieb, vom Maintainer genutzt |
| Neuinstallation der früheren Preview `0.7.8-dev.1` (ohne den neuen Orb) von Docker Hub auf einem PC | Einrichtung, Aufgaben, Neustart, Abschottung der Sandbox | 8, 6, 6 und 23 Prüfungen bestanden |

Die Installation im LXC zeigt, dass die Preview in einem bestehenden LXC läuft. Sie prüft **nicht** das Proxmox-Skript oder das
Template, die mit der neuen Generation nicht auf einem echten Proxmox-Host erprobt wurden.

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
| Echter Server mit den veröffentlichten Preview-Images | 9 von 9, siehe oben |

## Android

Die Android-App ist nicht öffentlich erschienen, ihr Quellcode liegt nicht in diesem Repository. Eine Entwicklungsversion hat
Aufgabenfunktionen mit **169 eigenen automatisierten Tests**. Sie wurden **nicht** auf einem Handy getestet und noch nicht
unabhängig geprüft.

## Lücken und bekannte Fehler

**Ein Unit-Test, der in der CI scheitert: `test_abgekoppelter_prozess_im_container`.** Er startet einen abgekoppelten Prozess und
erwartet, ihn innerhalb von 10 Sekunden zu finden. Im [Lauf zu Commit `e91a3a7`](https://github.com/Anarki-LNX/nuorb/actions/runs/46800023750),
einer reinen Doku-Änderung, scheiterte er in **beiden Versuchen** (2110 bestanden, 1 fehlgeschlagen). Derselbe Test bestand in beiden
Läufen zu `ad4f916` und lokal 10 von 10 Mal. Er bestand auch in den späteren Läufen zu `e4c270c` und `8bc57a9`, einer davon auf
demselben älteren Runner-Image wie die gescheiterten Versuche. Das Runner-Image erklärt ihn also nicht. Die Ursache ist **nicht
belegt**. Der Fehler wird gesondert untersucht, und diese erfolgreichen Läufe gelten nicht als Behebung.

**Weitere bekannte Fehler und Lücken:**

- In einem lokalen Migrationslauf scheiterte eine Prüfung einmal, weil ein Prozess des Benutzers `hermes` nicht lesbar war. Im
  End-to-End-Test scheiterte Abschnitt 6 der Dateiregeln einmal. Beide Ursachen sind nicht belegt. Die Prüfungen wurden nicht
  gelockert, diese Fehler können also wiederkommen.
- End-to-End- und Migrationstests in der CI sind unvollständig (5c, 5d, 13), siehe oben.
- **Nicht getestet:** arm64, eine Installation aus der GitHub Container Registry, ein Update von v0.7.7 auf die Preview mit
  veröffentlichten Images, Proxmox-Skript und -Template auf einem echten Host, der Lauf mit 601 Prüfungen mit den veröffentlichten
  Images, Neustart- und Abschottungsprüfungen mit den `0.7.8-dev.2`-Images (mit `0.7.8-dev.1` bestanden).
- **Zurückgehen:** einmal von Hand zwischen zwei Builds aus dem Quellcode gelungen. Der automatische Rückweg der Update-Hilfe und
  das Zurückgehen zwischen veröffentlichten Images sind nicht geprüft. Der größere Rollback-Test ist nicht bestanden.
- **Der Orb wurde nicht geprüft** auf echten Handys und Tablets (nur ihre Fenstergrößen), in Safari, mit schwächeren Grafikkarten,
  in langen Läufen, mit Bluetooth-Lautsprechern, mit Vorleseprogrammen, und sein Kontrast wurde nicht gemessen.
- Die Grenzen des Produkts selbst (zum Beispiel beim Abbruch und in der Coding-Sandbox) stehen in
  [STATUS.de.md](../STATUS.de.md#bekannte-grenzen). Vor einem Release von 0.7.8 müssen die offenen Sicherheitspunkte noch geschlossen werden.

Testergebnisse jedes Laufs: [Actions](https://github.com/Anarki-LNX/nuorb/actions).
