# NuOrb-Server – selbst gehosteter Sprachassistent als ein Container.
# Basis: offizielles Hermes-Agent-Image (s6-überwacht, Benutzer hermes, Daten unter /opt/data).
# Darauf: NuOrb-Oberfläche (:8443), Admin-Panel (:8444), STT-Router mit Parakeet (CPU) und Piper-TTS.
# Modelle und Stimmen werden beim ersten Start ins Volume /opt/models geladen, nicht ins Image gebacken.
# Basis-Images per Digest festgelegt (Tag zur Lesbarkeit, Digest zählt). Dependabot schlägt Updates vor.
ARG HERMES_IMAGE=nousresearch/hermes-agent:v0.23.4@sha256:ef0650d523ee1b5ab32c779acabc446d9936869a9932591553688a62bcf0c42f

FROM busybox:1.37@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec AS files
COPY src/ui/ /f/opt/nuorb/ui/
COPY src/admin/ /f/opt/nuorb/admin/
COPY src/stt/ /f/opt/nuorb/stt/
COPY src/smarthome/ /f/opt/nuorb/smarthome/
COPY app/ /f/opt/nuorb/app/
COPY rootfs/ /f/
COPY licenses/ /f/usr/share/doc/nuorb/
COPY patches/ /f/usr/share/doc/nuorb/patches/
# /opt/coding-pub: nur der öffentliche Sandbox-Schlüssel (Review G7). /opt/nuorb-sbx/work: Arbeitsordner der Sandbox
# (nur lesend, Review G5) unter einem festen Elternordner root:nuorb 0750 (unten), egal was coder in der Wurzel einstellt.
RUN mkdir -p /f/opt/nuorb/home/.config /f/opt/models /f/opt/nuorb-state /f/opt/coding /f/opt/coding-pub \
      /f/opt/nuorb-sbx/work \
 && mkdir -p /f/opt/nuorb/ui-home/.hermes/cache && ln -s /opt/models/voices /f/opt/nuorb/ui-home/.hermes/cache/piper-voices \
 && ln -s /opt/nuorb-state/policy /f/opt/nuorb-policy

FROM ${HERMES_IMAGE}

USER root
# Security updates of the Debian base packages (the image scan reports them as fixed upstream).
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
# Schmaler Patch an Hermes: ein Fehler der Hook-Verteilung blockiert den Werkzeugaufruf (statt ihn durchzulassen).
# Bricht den Build ab, wenn die Stelle im Hermes-Code nicht genau einmal gefunden wird. Siehe patches/.
COPY patches/hermes_hook_fail_closed.py /tmp/hermes_hook_fail_closed.py
RUN /opt/hermes/.venv/bin/python /tmp/hermes_hook_fail_closed.py /opt/hermes/agent/tool_executor.py \
 && /opt/hermes/.venv/bin/python -m py_compile /opt/hermes/agent/tool_executor.py \
 && rm /tmp/hermes_hook_fail_closed.py
# Zweiter schmaler Patch: Hermes löst @-Verweise (@file:, @folder:, @git:, @url: …) im Nutzertext nie auf. Das liefe ohne
# Werkzeugaufruf an NuOrbs Regeln vorbei. Gleicher Abbruch beim Bauen. Vorhandene und neue .pyc-Dateien kommen weg.
COPY patches/hermes_no_context_references.py /tmp/hermes_no_context_references.py
RUN /opt/hermes/.venv/bin/python /tmp/hermes_no_context_references.py /opt/hermes/agent/context_references.py \
 && /opt/hermes/.venv/bin/python -m py_compile /opt/hermes/agent/context_references.py \
 && rm -f /tmp/hermes_no_context_references.py /opt/hermes/agent/__pycache__/context_references.*.pyc
# Dritter schmaler Patch: Der Schlüssel von NuOrbs Karten steht auch im Ereignis approval.request auf /v1/runs. Daran ordnet
# NuOrb eine Freigabe in Aufgaben genau einem Aufruf zu. Gleicher Abbruch beim Bauen.
COPY patches/hermes_approval_pattern_key.py /tmp/hermes_approval_pattern_key.py
RUN /opt/hermes/.venv/bin/python /tmp/hermes_approval_pattern_key.py /opt/hermes/gateway/session_pending_controls.py \
 && /opt/hermes/.venv/bin/python -m py_compile /opt/hermes/gateway/session_pending_controls.py \
 && rm -f /tmp/hermes_approval_pattern_key.py /opt/hermes/gateway/__pycache__/session_pending_controls.*.pyc
COPY requirements.txt /opt/nuorb/requirements.txt
# Eigenes venv mit Debians Python 3.13 (Hermes nutzt sein eigenes 3.14-venv, das bleibt unberührt).
# requirements.txt ist aus requirements.in erzeugt und enthält jedes Paket mit Hash: pip bricht ab, wenn eine Datei abweicht.
# v0.7.4: eigener Benutzer für Admin-Panel und Oberfläche, getrennt von hermes (Werkzeuge des Sprachmodells).
# Ab v0.7.8 nicht mehr in der Gruppe hermes (Dateien von Hermes nur über den Hermes-Dateidienst, app/nuorb_hfs.py),
# dazu der Benutzer nuorbpol für den Policy-Dienst (eigene Gruppe, keine Fähigkeiten, nicht in der Gruppe hermes).
RUN groupadd --system --gid 10010 nuorb \
 && useradd --system --uid 10010 --gid nuorb --home-dir /opt/nuorb/home --no-create-home \
      --shell /usr/sbin/nologin nuorb \
 && groupadd --system --gid 10011 nuorbpol \
 && useradd --system --uid 10011 --gid nuorbpol --home-dir /nonexistent --no-create-home \
      --shell /usr/sbin/nologin nuorbpol \
 && groupadd --system --gid 10020 hermescode \
 && useradd --system --uid 10020 --gid hermescode --home-dir /opt/coding/home --no-create-home \
      --shell /usr/sbin/nologin hermescode
# PK2: hermescode = Coding-Gateway (nur mit dem Sandbox-Overlay aktiv, app/nuorb_coding.py). Eigene Gruppe, nicht in
# hermes oder nuorb; HERMES_HOME /opt/coding/home im Volume des Overlays (Einhängepunkt /opt/coding, root 0755).
RUN /usr/bin/python3 -m venv /opt/nuorb/venv \
 && /opt/nuorb/venv/bin/pip install --no-cache-dir --disable-pip-version-check --require-hashes --no-deps -r /opt/nuorb/requirements.txt \
 && find /opt/nuorb/venv -name '__pycache__' -prune -exec rm -rf {} + \
 && rm -rf /root/.cache

# Bereinigte Quellen (docker/tools/prepare-src.py) + Docker-Hülle + s6-Dienste: in einer Zwischenstufe
# zusammenstellen und mit EINEM COPY übernehmen (wenige Schichten, wichtig bei Storage-Treibern wie vfs)
COPY --from=files /f/ /
RUN ln -sfn /opt/data /opt/nuorb/home/.hermes \
 && ln -sfn /opt/nuorb-state/nuorb/config /opt/nuorb/home/.config/nuorb \
 && chown hermes:hermes /opt/models \
 && chown root:nuorb /opt/nuorb-sbx && chmod 0750 /opt/nuorb-sbx \
 && /opt/nuorb/venv/bin/python -m compileall -q /opt/nuorb/app /opt/nuorb/ui /opt/nuorb/admin /opt/nuorb/stt /opt/nuorb/smarthome \
 && /opt/nuorb/venv/bin/python -I /opt/nuorb/app/license_inventory.py /usr/share/doc/nuorb
# Lizenzen: /usr/share/doc/nuorb/ (THIRD_PARTY_LICENSES.md, LICENSE-NuOrb.txt, Python-Paketliste + Lizenzdateien);
# Debian-Pakete: /usr/share/doc/<paket>/copyright, Lizenztexte: /usr/share/common-licenses/
LABEL org.opencontainers.image.licenses="MIT AND GPL-3.0-or-later AND LGPL-2.1-or-later AND LGPL-3.0-only" \
      org.opencontainers.image.source="https://github.com/Anarki-LNX/nuorb" \
      org.opencontainers.image.title="NuOrb" \
      org.nuorb.hermes.modified="agent/tool_executor.py _pre_tool_block: an error in the pre_tool_call hook dispatch blocks the tool call (patch /usr/share/doc/nuorb/patches/hermes_hook_fail_closed.py); agent/context_references.py preprocess_context_references_async: @-references in user text are never expanded, the text stays unchanged (patch /usr/share/doc/nuorb/patches/hermes_no_context_references.py); gateway/session_pending_controls.py PendingControls.register: an approval prompt also carries its pattern_key if it is the key of a NuOrb card (patch /usr/share/doc/nuorb/patches/hermes_approval_pattern_key.py); added plugin /opt/hermes/plugins/nuorb_guard; replaced /etc/cont-init.d/015-supervise-perms (skips the nuorb-* services)"

EXPOSE 8443 8444
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 CMD ["/opt/nuorb/bin/healthcheck"]

# Hermes-Gateway (Agent + API auf 127.0.0.1:8642) als Hauptprozess; die NuOrb-Dienste laufen daneben unter s6.
# Version für die Anzeige im Admin („NuOrb Server v…“); im Release setzt der GitHub-Workflow den Tag ein
# Keine Telemetrie: onnxruntime (pip, ab 1.32) sendet sonst Nutzungsdaten an Microsoft (1DS, OneCollector).
# Nur die Umgebungsvariable wirkt (disable_telemetry_events() allein nicht, gemessen); ENV gilt für jeden Prozess.
ENV ORT_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_TELEMETRY=1 DO_NOT_TRACK=1
# Ab v0.7.8 (Review Runde 2, A1-8): keine Nutzer-Site-Packages für irgendein Python im Container. Die venvs von Hermes
# (/opt/hermes/.venv, pm-runtime: include-system-site-packages = false) und NuOrb (python3 -m venv) schalten sie schon
# ab; ein Basis-Interpreter (/usr/bin/python3, /usr/local/bin/python3) mit HOME=/opt/data läse sonst .pth-Dateien aus
# /opt/data/.local/lib (gehört hermes) bei jedem Start.
ENV PYTHONNOUSERSITE=1
# Werkzeug-Policy (ab v0.7.8): Dienst nuorb-policyd (Benutzer nuorbpol). Regeln, Modus und Zustand liegen im Volume
# /opt/nuorb-state (/opt/nuorb-policy ist im Image ein Link auf /opt/nuorb-state/policy, gehört root, nur lesbar).
# Für alle Prozesse gesetzt, auch für Hermes und seinen Hook.
ENV NUORB_POLICY_SOCKET=/run/nuorb-policy/policy.sock \
    NUORB_POLICY_RULES=/opt/nuorb-policy/rules.json \
    NUORB_POLICY_STATE=/opt/nuorb-policy/state
ARG NUORB_BUILD=dev
ENV NUORB_BUILD=${NUORB_BUILD}
# Vor dem Start des Gateways: config.yaml lesbar, NuOrbs Policy-Hooks drin (sonst kein Start, siehe app/hermes_guard.py)
# Ab v0.7.8 (Review Runde 2, A1-8) ohne /opt/data/.local/bin: der Ordner gehört hermes (pip --user, uv tool), ein
# Programm dort überschattete sonst git, ssh, ffmpeg, sleep … für das Gateway. Hermes sucht dort nur mit festem Pfad
# (claude- und Auth-CLIs), nicht über den PATH. /etc/profile.d/hermes.sh (Login-Shells) hängt ihn nur hinten an.
ENV PATH=/opt/nuorb/guard:/opt/hermes/bin:/opt/hermes/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
CMD ["gateway", "run"]
