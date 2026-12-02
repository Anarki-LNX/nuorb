# NuOrb: Stand und Roadmap

[English](STATUS.md) · [README](README.md) · [Installationsanleitung](INSTALL.de.md)

**Entwicklungsversion 0.7.8-dev.2, Branch `work-next`, 2. Dezember 2026. Das ist kein Release.** Das neueste Release ist
v0.7.7. Die Einzeiler und die Images mit dem Tag `latest` installieren diese Version, ohne die unten mit **0.7.8** markierten Funktionen.

## Was die Wörter bedeuten

| Wort | Bedeutung |
|---|---|
| **Umgesetzt** | Der Code ist da und hat automatische Tests. Das allein belegt nicht, dass es im Alltag funktioniert |
| **Praktisch geprüft** | Zusätzlich wirklich benutzt, mit dem genannten Aufbau. Über andere Hardware oder Modelle sagt das nichts |
| **Geplant** | Noch nicht vorhanden, siehe Roadmap |

Praktische Prüfungen gab es bisher **nur auf amd64**, mit Docker 29 und einem lokalen Qwen-Modell über Ollama. Es gab zwei Arten von Systemen:
- **Wegwerfinstallationen** auf einem PC, mit dem aktuellen Installer eingerichtet und über die normale API der Verwaltung
  benutzt, ohne Browser.
- **Der Testserver des Maintainers:** eine frühere Entwicklungsversion von 0.7.8, von Hand in einem Debian-LXC eingerichtet. Die
  Verwaltung ist dieselbe, der neue Installer wurde dort aber **nicht** benutzt.

## Funktionen

| Bereich | Stand | Praktisch geprüft | Nicht geprüft oder Grenzen |
|---|---|---|---|
| **Lokale KI** (Ollama, llama.cpp, vLLM, LM Studio, andere OpenAI-kompatible Server) | Umgesetzt | 0.7.8 mit Ollama und einem Qwen-Modell, auf beiden Systemen | Die anderen Server wurden nur mit früheren Versionen geprüft, siehe [INSTALL.de.md](INSTALL.de.md#4-gehirn). Nötig sind mindestens 64k Kontext |
| **Externe Modelle** (Claude, OpenAI, OpenRouter, DeepSeek, Gemini, Mistral, eigene Endpunkte) | Umgesetzt, optional, mit eigenem API-Schlüssel | Nicht mit 0.7.8 | Für andere Anbieter als Claude ist kein Lauf mit einem echten Schlüssel dokumentiert. Kosten berechnet der Anbieter. Für Coding wird ein Cloud-Modell nur genutzt, wenn du es erlaubst |
| **Verwaltung mit Standard- und Expertenmodus (0.7.8)** | Umgesetzt. Der Modus ändert nur die Anzeige, nie die Rechte | Vom Maintainer im Browser auf dem Testserver, ohne eigenes Ergebnis für jeden Schritt. Außerdem in einem echten Browser mit Beispieldaten | Auf den neuen Installationen nicht im Browser bedient |
| **Orb in drei Größen (0.7.8)**: Knopf, angedockt, groß | Umgesetzt. **Neuer Orb** in den Testimages `0.7.8-dev.2`, siehe [unten](#neuer-orb) | Nur die Version davor, vom Maintainer auf dem Testserver. Der neue Orb: siehe [unten](#neuer-orb) | Der Maintainer hat das neue Aussehen abgenommen. Der Kontrast wurde nicht gemessen |
| **Gespräche** | Umgesetzt, es entsteht keine Aufgabe | Der Start auf den neuen Installationen. War auch Teil des Browsertests des Maintainers | Ein Gespräch im Panel ist nach dem Neuladen weg |
| **Allgemeine Aufgaben (0.7.8)** | Umgesetzt, ohne Projekt und ohne Sandbox | Auf beiden Systemen | |
| **Projektaufgaben (Coding, 0.7.8)** | Umgesetzt. Sie brauchen ein Sandbox-Projekt, sonst werden sie abgelehnt. Coding ist optional (`--coding`) | Kleine Aufgaben auf beiden Systemen: eine Datei lesen oder schreiben | Wie zuverlässig größere Aufgaben laufen, ist nicht bekannt. **Noch gibt es keinen unterstützten Weg**, ein eigenes Projekt in die Sandbox zu kopieren oder Änderungen daraus zu übernehmen. Nach Shell-Befehlen kann die Liste der Änderungen unvollständig sein. Testergebnisse, die das Modell nennt, prüft NuOrb nicht |
| **Coding-Sandbox und Netzkontrolle (0.7.8)** | Umgesetzt: eigener Container ohne root und ohne Linux-Fähigkeiten, kein Weg ins Heimnetz, nach außen nur über einen Proxy mit fester Liste | Auf beiden Systemen, dazu der Sicherheitslauf unten | Die Grenze ist die Sandbox, nicht der Projektordner: Aufgaben erreichen auch andere Projekte in derselben Sandbox. Braucht Docker 28 oder neuer |
| **Aufgaben abbrechen (0.7.8)** | Umgesetzt: Auch der laufende Befehl endet. Eine Aufgabe gilt erst nach einer Prüfung als abgebrochen, die neue Prozesse dieser Aufgabe ausschließen kann | Mit `sleep 120` auf beiden Systemen, der Prozess war danach weg. Das war vor der letzten Korrektur | Manche Prozesse sind nicht erkennbar (siehe [Bekannte Grenzen](#bekannte-grenzen)). Im erweiterten Werkzeugmodus können Unteragenten weiterlaufen. Startet nur das Coding-Gateway neu, kann Coding gesperrt sein, bis der ganze Container neu startet |
| **Sprache** (Erkennen und Vorlesen, auf dem Server) | Umgesetzt, Deutsch und Englisch | 0.7.8: Auf einer neuen Installation wurde ein deutscher Satz vorgelesen und wieder erkannt | Aufnahme im Browser und Sprachoberfläche wurden mit 0.7.8 nicht erneut geprüft. **In der Verwaltung ist das Mikrofon ausgeschaltet** |
| **Android-App** (eigenständig, ihr Quellcode ist nicht in diesem Repository) | Umgesetzt: Koppeln, Gespräche, Diktat. Eine Entwicklungsversion kann auch Aufgaben | Aufgabenfunktionen: **nein** | Noch nicht öffentlich erschienen. Die Aufgabenfunktionen haben 169 eigene automatische Tests, aber keinen Test auf einem Handy und kein unabhängiges Review. Geräte mit Coding-Recht können noch keine allgemeinen Aufgaben starten. Beim Abbrechen zeigt die App vielleicht kurz „Pausiert“ |

## Installationswege

| Weg | Stand | Praktisch geprüft |
|---|---|---|
| **Docker mit fertigen Images** (`install.sh`) | v0.7.7 ist freigegeben. Für 0.7.8 gibt es **nur Testimages** `0.7.8-dev.1` und `0.7.8-dev.2` (mit dem neuen Orb) für **amd64**: `nuorb`, `nuorb-sandbox` und `nuorb-egress` auf GitHub und Docker Hub, mit Herkunftsnachweis. `latest` ist weiter v0.7.7. Kein Release | `0.7.8-dev.1` und `0.7.8-dev.2` von **Docker Hub** jeweils neu installiert, mit Coding und **eingeschalteter** Herkunftsprüfung. Siehe [dev.2](#testimages-078-dev2) und [dev.1](#testimages-078-dev1). **Nicht geprüft:** die Installation von GitHub, im LXC und das Update von v0.7.7 mit diesen Images. Updates von 0.7.8 liefen nur aus einer **lokalen** Registry, mit nachgebautem Release-Server und nur dafür abgeschalteter Herkunftsprüfung |
| **Docker, aus dem Quellcode gebaut** (`install.sh --build`) | Umgesetzt (0.7.8) | Neuinstallation, Neustart, neue Container, Update und ein Rollback von Hand |
| **Docker Compose von Hand** | Umgesetzt, ohne Coding | Mit 0.7.8 nicht als Neuinstallation |
| **Proxmox-LXC** (Skript und Template, amd64) | Umgesetzt, für 0.7.8 angepasst | **Nein.** Die Skripte von 0.7.8 liefen nur mit nachgebauten Proxmox-Befehlen. Das Template wurde nicht gebaut |

- **arm64:** Die Basis-Images gibt es, und v0.7.7 ist für arm64 veröffentlicht. Die Images von 0.7.8 wurden auf arm64 **weder gebaut
  noch gestartet**.
- **Zurück zur vorigen Version (`--rollback`):** hat einmal von Hand zwischen zwei Builds aus dem Quellcode funktioniert, nach einem
  fehlgeschlagenen Update. **Nicht belegt:** der automatische Rückweg der Update-Hilfe, der Weg zurück auf v0.7.7 und zwischen
  veröffentlichten Images. Projekte werden nie zurückgesetzt.
- **Alle Daten mit Coding löschen:** nur mit nachgebautem Docker getestet.
- **Ein Neustart des ganzen Rechners** wurde mit Coding nicht geprüft.

## Testergebnisse

Die Tabelle zeigt verschiedene Arten von Prüfungen. **Bitte zähle die Zahlen nicht zusammen.** Mehrere Läufe derselben Prüfungen zählen einmal.

| Art der Prüfung | Ergebnis (lokal, amd64, 1. Dezember 2026) |
|---|---|
| **Automatische Tests** (Unit-Tests und Tests mit nachgebauten Diensten) | 2106 gelaufen, davon 15 übersprungen, 0 fehlgeschlagen (Python 3.11). Darin sind die Tests des Installers und 16 neue Tests zum Abbruch enthalten. Später kamen weitere Tests dazu: einer für die Veröffentlichung von Entwicklungsimages, vier für den Migrationstest und sechs für den Ende-zu-Ende-Test. Voller lokaler Lauf mit allen und dem neuen Orb: 2112 bestanden, 15 übersprungen, **1 fehlgeschlagen** (`test_hup`). Er wurde mit `nohup` gestartet. Dadurch ignorieren Programme das Signal HUP, und genau dieses Signal prüft der Test. Mit `nohup` schlug er wieder fehl, ohne hat er bestanden. Der volle Lauf wurde nicht wiederholt. Die aktuellen Zahlen stehen auf der Actions-Seite |
| **Absichtlich eingebaute Fehler beim Abbruch** | Diese Tests fanden 23 von 23 Fehlern, die in den Code für den Abbruch eingebaut wurden. Das prüft die Tests selbst und zählt nicht als 23 weitere Produkttests |
| **Aufgaben abbrechen** (echtes Hermes und echte Prozesse, Mock-Modell) | 72 Prüfungen im NuOrb-Container bestanden, 18 in der Sandbox und 9 in einem eigenen Lauf mit angehaltener Sandbox, 0 Fehler. Einige Prüfungen der Einrichtung kommen in beiden Sandbox-Läufen vor |
| **Abbruch unter Last** (der Code für den Abbruch selbst in beiden Containern, je 170 Durchgänge) | Prozesse, die einen weiteren starten und dann enden, entweder einmal (85 Durchgänge) oder immer wieder (85 Durchgänge). Der alte Code meldete das Ende in 81 Durchgängen zu früh, der neue in 0. Die Testprogramme wurden nicht von einer Aufgabe gestartet |
| **Absichtlich eingebaute Fehler** | Diese Tests fanden 36 von 36 Fehlern, die in den Installationsweg eingebaut wurden. Das prüft die Tests selbst und zählt nicht als 36 weitere Produkttests |
| **Sicherheitslauf der Sandbox** in einem eigenen Testaufbau (Mock-Modell) | 601 Prüfungen bestanden (164 Sandbox, 206 Dateien, 231 Werkzeugregeln), 0 Fehler, 0 ausgelassen. Mit der Korrektur des Abbruchs wiederholt, mit demselben Ergebnis |
| **Dieselben Sandbox-Prüfungen** auf einem mit `install.sh` eingerichteten System | 156 bestanden, 0 Fehler, 1 ausgelassen (im Lauf darüber enthalten). Eine Wiederholung auf einem anderen System, keine zusätzlichen Prüfungen |
| **Neuinstallation mit echter Nutzung** (lokales Qwen-Modell) | Dieselben 14 Prüfungen auf zwei neuen Installationen (aus dem Quellcode und wie ein Release), alle bestanden |
| **Neustart, neue Container, Updates, Rollback** | Jeweils dieselben 6 Prüfungen. Mit dem endgültigen Code alle bestanden. Neustart und neue Container wurden mit einem etwas früheren Build geprüft, vor der letzten Korrektur der Dateirechte |
| **Proxmox-Skripte** (nachgebautes Proxmox) | 73 bestanden |
| **Linter** (ruff, mypy, shellcheck) | Keine Befunde |

Ein Update-Test schlug zuerst fehl, weil sich einige Dateien im Image nicht ausführen ließen. Der Image-Build setzt und prüft
diese Rechte jetzt selbst, und das wiederholte Update hat bestanden. Die Testergebnisse des öffentlichen Repositorys stehen auf der
[Actions-Seite](https://github.com/Anarki-LNX/nuorb/actions?query=branch%3Awork-next). Ein Push auf `work-next` startet die
automatischen Tests, die Linter und eine Prüfung der Python-Pakete auf bekannte Sicherheitslücken. Der Ende-zu-Ende-Test mit
Docker und der Migrationstest laufen dabei **nicht**. Beide laufen, wenn sie von Hand gestartet werden, und für ein Release. Der
Ende-zu-Ende-Test läuft auch bei Pull Requests, der Migrationstest auch auf `main`.

Die übrigen Zeilen (Neuinstallation, Neustart, Updates, Rollback, Proxmox) stammen aus der Zeit vor der Korrektur des
Abbruchs. Sie wurden damit nicht wiederholt.

**Fehlgeschlagener CI-Lauf und Korrektur:** Im [CI-Lauf zu Commit `70ccc3b`](https://github.com/Anarki-LNX/nuorb/actions/runs/46631500453)
ist ein Test fehlgeschlagen (2072 bestanden, 1 fehlgeschlagen, 17 übersprungen). Nach dem Abbruch einer Aufgabe lief noch einer
ihrer Prozesse.

- **Nachgewiesen:** Die alte Prüfung konnte einen Prozess übersehen. Startete ein Prozess während der Prüfung einen weiteren und
  endete dann, konnte NuOrb das Ende zu früh melden. Das betraf den NuOrb-Container und die Coding-Sandbox. Ein neuer Test zeigt
  das mit dem alten Code jedes Mal und besteht mit dem neuen.
- **Wahrscheinlich, aber nicht bewiesen:** Das war auch der Grund für den Fehler in der CI. Es passt dazu, aber das CI-Log zeigt
  den genauen Ablauf nicht.

**Fehlgeschlagener Migrationstest und Korrektur:** Im [ersten vollständigen, von Hand gestarteten Lauf (Commit `e8398ab`)](https://github.com/Anarki-LNX/nuorb/actions/runs/46688330735)
ist der Test für das Update von v0.7.7 auf 0.7.8 fehlgeschlagen. Alle anderen Jobs haben bestanden. Der Ende-zu-Ende-Test hat drei
Abschnitte ausgelassen, die die Coding-Sandbox brauchen (5c, 5d und 13). Schlägt der Migrationstest in einem von Hand
gestarteten Lauf fehl, werden keine Entwicklungsimages veröffentlicht.

- **Ursache:** In einer lokalen Wiederholung mit leerem Modellordner schlugen zwei Sicherheitsprüfungen fehl, weil die
  Spracherkennung noch nicht lief. Ihr Modell wurde noch heruntergeladen. Das CI-Log nennt die beiden Prüfungen nicht. Dass es
  dieselben waren, ist deshalb sehr wahrscheinlich, aber nicht bewiesen.
- **Korrektur im Test:** Er wartet jetzt bis zu 10 Minuten, bis die Spracherkennung antwortet. Tut sie das nicht, schlägt der Test
  fehl. Das Log nennt jetzt jede fehlgeschlagene Prüfung. Die Sicherheitsprüfungen und NuOrb selbst sind unverändert.
- **Zwei lokale Läufe mit der endgültigen Korrektur:** Einer hatte keine Fehler, war aber unvollständig (ohne 5c, 5d und 13).
  **Der andere ist fehlgeschlagen**, an einer anderen Prüfung: Ein Prozess des Benutzers `hermes` war nicht lesbar. Die beiden
  ursprünglichen Prüfungen haben in beiden Läufen bestanden, ebenso die Prüfungen zum Update, zum Weg zurück auf v0.7.7 und zum
  erneuten Update.
- **Noch offen:** Die Ursache des zweiten Fehlers ist nicht bewiesen. Vielleicht war es ein Prozess, der gerade endete. Ein
  Messskript, das dabei mitlief, startete solche Prozesse. Auch NuOrb selbst könnte das tun. Die Prüfung ist
  genauso streng wie vorher. Der Fehler kann also wieder auftreten, und der Test würde dann fehlschlagen.
- Der größere Rollback-Test gehört nicht zu den automatischen Tests und hat weiterhin nicht bestanden.

**Zweiter vollständiger Lauf und Korrekturen:** Im [zweiten vollständigen Lauf (Commit `451df89`)](https://github.com/Anarki-LNX/nuorb/actions/runs/46704879333)
hatte der Migrationstest keine Fehler, war aber unvollständig (ohne 5c, 5d und 13). Zwei andere Jobs sind fehlgeschlagen:

- **Unit-Tests:** Ein Test nutzte nur einen Teil des Migrationsskripts. Dort fehlte die neue Wartefunktion. Jetzt gehört sie dazu,
  und der Test prüft weiterhin dieselben acht Fälle.
- **Ende-zu-Ende-Test:** „Gehirn nutzt die neue Adresse“ ist fehlgeschlagen, die Wetter- und Sicherheitsprüfungen danach liefen
  nicht. Sehr wahrscheinlich endeten alle drei Versuche, während Hermes noch neu startete. Die HTTP-Codes stehen nicht im Log,
  deshalb ist das nicht bewiesen. Der Test wartet jetzt bis zu 90 Sekunden, aber nur nach HTTP 502 oder 503. Seine eigene Frage
  muss an der neuen Adresse ankommen, und eine leere Antwort ist weiterhin ein Fehler. NuOrb selbst ist unverändert.

**Dritter vollständiger Lauf:** Der [vollständige Lauf zu Commit `5c8fbc9`](https://github.com/Anarki-LNX/nuorb/actions/runs/46712485786) ist grün: 2100 Unit-Tests bestanden,
17 übersprungen, 0 fehlgeschlagen, dazu alle anderen Jobs. Ende-zu-Ende- und Migrationstest hatten keine Fehler, waren aber
unvollständig (ohne 5c, 5d und 13).

## Testimages 0.7.8-dev.2

Die zweite Testversion enthält den [neuen Orb](#neuer-orb). Sie ist aus Commit `ad4f916` gebaut, nachdem der Maintainer das neue
Aussehen abgenommen hat. Wie `0.7.8-dev.1` gibt es sie **nur für amd64**, sie ist kein Release, und `latest` zeigt weiter auf v0.7.7.

- **Build:** Im [Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46795985621) haben alle Jobs bestanden. 2111 Unit-Tests haben bestanden, 17 wurden
  übersprungen. Die End-to-End- und Migrationstests hatten keine Fehler, 5c, 5d und 13 fehlen aber wieder. Der Image-Scan lief
  mit unveränderten Regeln.
- **Ohne Anmeldung geprüft:** Jedes Image ist auf GitHub und Docker Hub gleich, nur für amd64 und hat die richtige Version und den
  richtigen Commit. Der Herkunftsnachweis nennt diesen Lauf. Ein falscher Workflow und ein falscher Commit wurden abgelehnt.
  `0.7.8-dev.1`, `latest`, `0.7.7`, Tags und Releases sind unverändert.
- **Neuinstallation von Docker Hub** (PC, lokales Qwen-Modell, Herkunftsprüfung an): Der Installer hat die Herkunft aller drei
  Images geprüft. Bestanden haben 8 Prüfungen der Einrichtung und 6 mit Aufgaben (eine echte Aufgabe in der Sandbox und ein
  Abbruch während der Ausführung). In Chromium gegen diese Installation haben 9 von 9 Prüfungen des neuen Orbs bestanden, mit
  echter Piper-Stimme und ohne Verstoß gegen die Content Security Policy. Das ist **nicht** der volle Sicherheitslauf mit 601
  Prüfungen, und Neustart und Abschottung wurden mit diesen Images nicht erneut geprüft.

| Image | Digest |
|---|---|
| `nuorb` | `sha256:a3243403e1e67d72a757cd226bd58e10d9754b6ad480d7bb211cd31aafc72ea6` |
| `nuorb-sandbox` | `sha256:0c2a1e40a3dc2962a293d53489e339e15268f54072eab7a167dfd70dad0aae73` |
| `nuorb-egress` | `sha256:fdd0891fa3812495c013e754f93f3bb9c9428b0ebf2695eff55732f917c63cdf` |

## Testimages 0.7.8-dev.1

- **Erster Versuch:** Der [erste Veröffentlichungslauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46718391171) hat angehalten und **nichts veröffentlicht**. Der Image-Scan
  hatte in `nuorb-egress` eine kritische Lücke gefunden, für die es schon eine Korrektur gab (`zlib`, CVE-2026-4738). Das fest
  gewählte Basis-Image war einige Tage alt, und der Build hat dessen Pakete nicht aktualisiert. Jetzt tut er das (Commit
  `7c3fb87`). Die Regeln des Scans sind unverändert.
- **Zweiter Versuch:** Im [zweiten Lauf](https://github.com/Anarki-LNX/nuorb/actions/runs/46723318883) zu Commit `7c3fb87` haben alle Jobs bestanden, danach wurden die drei Images
  veröffentlicht. Wieder haben 2100 Unit-Tests bestanden, 17 wurden übersprungen. 5c, 5d und 13 fehlen auch hier.
- **Ohne Anmeldung geprüft:** Jedes Image ist auf GitHub und Docker Hub gleich, nur für amd64 und hat die richtige Version und den
  richtigen Commit. Der Herkunftsnachweis nennt diesen Lauf. Ein falscher Workflow und ein falscher Commit wurden abgelehnt.
  `latest`, `0.7.7`, Tags und Releases sind unverändert. Zu allen drei Images gibt es eine Inhaltsliste (SBOM) als Datei des Laufs.
- **Neuinstallation von Docker Hub** (PC, lokales Qwen-Modell): Der Installer hat die Herkunft aller drei Images geprüft.
  Bestanden haben 8 Prüfungen der Einrichtung, 6 mit Aufgaben (eine echte Aufgabe in der Sandbox und ein Abbruch während der
  Ausführung), 6 nach einem Neustart und 23 zur Abschottung der Sandbox. Das ist **nicht** der volle Sicherheitslauf mit 601
  Prüfungen. Der lief vorher mit lokal gebauten Images.

| Image | Digest |
|---|---|
| `nuorb` | `sha256:8f3aba29d9a6fa416de5bb76d20ca27304cde61b936e56c5d8740dc00f832eba` |
| `nuorb-sandbox` | `sha256:70c8f9f6400280f6506fb718bdd93b594010dbb7ed9ce4e8be2111124551c6dc` |
| `nuorb-egress` | `sha256:106118290d316ea7dadef3cdb9e9bc1c287ac8bc8c88ecf6ac658f9b00f19e76` |

## Neuer Orb

Die Verwaltung (Übersicht, angedockt und groß) hat einen neuen Orb, und die große Ansicht ist neu geordnet. Er ist in den
[Testimages `0.7.8-dev.2`](#testimages-078-dev2) enthalten, nicht in `0.7.8-dev.1`. Ein [Build aus dem Quellcode](INSTALL.de.md#6-aus-dem-quellcode-bauen-oder-von-hand-installieren) geht auch.
Der Orb der Sprachoberfläche, der App und des Geräts ist unverändert.

- **Darstellung:** eigener WebGL-Code ohne Bibliotheken, geladen vom eigenen Server. Eine Glaskugel mit Lichtnebel, Schleiern,
  Fäden, Funken und Lichtkante, die sich gemeinsam bewegen. Ohne WebGL gibt es eine einfachere 2D-Version, danach den Orb aus CSS.
- **Sprechen:** NuOrb wertet im Browser genau die Tondatei aus, die gerade läuft. Tiefen, Mitten, Höhen, Pausen und Silbenanfänge
  bewegen verschiedene Teile. Eine ausgedachte Sprechbewegung gibt es nicht. Klappt die Auswertung nicht, wird trotzdem
  vorgelesen, und der Orb bleibt ruhig. Wie laut das Gerät eingestellt ist, weiß der Browser nicht.
- **Zustände:** „Arbeitet“ erscheint nur, wenn die Aufgabenliste eine laufende Aufgabe meldet. Eine neue Freigabe im Gespräch
  rückt sofort ins Bild.
- **Die drei Eingabearten** sind jetzt eine kompakte Auswahl im Eingabefeld. Die Regeln sind gleich: keine Projektaufgabe ohne
  gültiges Projekt, nie ein stiller Wechsel zur allgemeinen Aufgabe. Das Mikrofon bleibt aus.

Ausprobiert auf einem PC (AMD RX 7800 XT, Linux, kurze Läufe). Für die Prüfungen mit Beispieldaten lief ein lokaler Vorschauserver:

| Prüfung | Ergebnis |
|---|---|
| Echte Wiedergabe in Chromium mit drei Piper-Aufnahmen | Die Bewegung passte zur Lautstärke der Datei (Korrelation 0,88 bis 0,92), mit 30 ms Verzögerung. Um eine Sekunde verschoben waren es höchstens 0,24 |
| Maus, echte Klicks, Pfeiltasten, Stopp, Ausklingen, 25-mal öffnen und schließen | 18 von 18 Prüfungen bestanden (mit den drei Aufnahmen und der Bildrate). Nichts hat sich verschoben, keine Listener oder Seitenelemente blieben zurück |
| Bildrate in Chromium bei 1440 x 900 (Ruhe, Nachdenken, Arbeiten) | 60 Bilder pro Sekunde. Firefox 161: ebenfalls etwa 60 (nur in Ruhe) |
| Ohne Grafikkarte (Software) | Etwa 31 Bilder pro Sekunde in der niedrigsten Stufe. Reduzierte Bewegung: 12. Nach dem Verlust des Grafikkontexts zeichnet er weiter |
| 14 Fenstergrößen von 320 x 568 bis 3440 x 1440 | Der Orb war nie abgeschnitten. Auf sehr kleinen Handys scrollt die Seite als Ganzes |
| **Echter Server:** Wegwerf-Installation von `0.7.8-dev.1` mit den neuen Dateien, Chromium, echte Piper-Stimme und lokales Qwen-Modell | 9 von 9 Prüfungen bestanden, auch die Content Security Policy |
| **Veröffentlichte Images:** Neuinstallation von `0.7.8-dev.2` von Docker Hub, dieselben Prüfungen | 9 von 9 Prüfungen bestanden |

**Nicht geprüft:** echte Handys und Tablets (nur deren Fenstergrößen), Safari, schwächere Grafikkarten, stundenlange Läufe, die
Verzögerung von Bluetooth-Lautsprechern, Vorleseprogramme und die Lautsprecher selbst: Die Wiedergabe lief ohne Tonausgabe.

## Bekannte Grenzen

- Der Abbruch erkennt nicht jeden Prozess einer Aufgabe, zum Beispiel nicht Prozesse, die ihre Umgebungsvariablen leeren oder
  überschreiben, vom Kernel geschützte Prozesse (etwa `ssh-agent`) und Prozesse, die das Werkzeug `execute_code` abkoppelt. Er ist
  keine Sicherheitsgrenze gegen bösartigen Code. Kann NuOrb nicht beweisen, dass alles beendet ist, bleibt die Aufgabe bei „Wird
  abgebrochen“. Das kann passieren, solange andere Programme im selben Container ohne Pause neue Prozesse starten oder die
  Sandbox nicht erreichbar ist. Ein bestätigter Abbruch braucht Linux 5.1 oder neuer.
- NuOrb ist ein junges Projekt und größtenteils mit KI geschrieben ([KI-Erklärung, englisch](AI_DECLARATION.md)). Bevor 0.7.8
  erscheint, muss der Maintainer noch die offenen Sicherheitspunkte durchgehen.
- Im erweiterten Werkzeugmodus laufen Shell- und Dateiwerkzeuge im NuOrb-Container. Dieser Modus trennt gekoppelte Geräte nicht
  voneinander. Er ist standardmäßig aus.
- Die Suche in früheren Gesprächen geht nur im Chat der Verwaltung. Sie filtert dort nicht nach Besitzer und umfasst
  deshalb auch Gespräche von Geräten. Für gekoppelte Geräte und Aufgaben ist sie gesperrt, bis sie filtern kann.
- Die Zusammenarbeit mehrerer Agenten ist derzeit kein Ziel. NuOrb setzt auf **einen verlässlichen Agenten**.

## Roadmap

Die Reihenfolge kann sich ändern, und es gibt keine Termine. Sicherheit, Privatsphäre und lokale Modelle gehen vor.

1. **Vor einem Release von 0.7.8:** Testimages im LXC installieren, offene Sicherheitspunkte, Updates und Rückweg
   (die Testimages sind veröffentlicht, siehe oben)
2. **Neuer Orb** und eine einfachere Gesprächsoberfläche: umgesetzt (siehe oben). Als Nächstes sieht der Maintainer ihn sich an,
   danach folgen neue Testimages
3. **Sichere Sprachsteuerung im Browser.** Bis dahin bleibt das Mikrofon in der Verwaltung aus
4. **Anmeldung mit ChatGPT (Sign in with ChatGPT)**, nur wenn OpenAI das für eine App wie NuOrb offiziell unterstützt
5. **Android:** Aufgaben verlässlich steuern und weniger Akku verbrauchen
6. **Bessere Berichte:** vollständige, gut lesbare Änderungen und Testergebnisse mit klarer Herkunft
7. **An eigenen Projekten arbeiten:** sie sicher in die Sandbox kopieren und Änderungen erst nach deiner Freigabe übernehmen
8. **Freigegebene Linux-Rechner:** Aufgaben nur auf Rechnern ausführen, die du erlaubst, mit festen Hostschlüsseln, eigenem
   Benutzer und wenigen Rechten

Frühere Pläne für die Zusammenarbeit vieler Agenten gehören **nicht** zu dieser Roadmap.
