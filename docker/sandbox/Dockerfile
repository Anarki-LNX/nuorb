# NuOrb Coding-Sandbox. Nebencontainer für die Coding-Werkzeuge von Hermes
# (terminal.backend: ssh). Läuft komplett als unprivilegierter Benutzer coder, ohne Capabilities, ohne Passwort.
# Erreichbar ist nur sshd, und nur über einen Unix-Socket im Volume nuorb_sandbox_sock (kein TCP-Port nach außen).
# Gebaut wird es zusammen mit NuOrb in derselben Version: install.sh --build --coding oder der Release-Workflow.
#
# Basis: dieselbe Debian-Version wie das Hermes-Image (glibc, manylinux-Wheels laufen). Digest wie in Hermes v0.23.4.
ARG BASE_IMAGE=debian:trixie-20261020@sha256:4c25275446ca371766b8b093c696782eabce06263fccacb8d5d813b3dc44b308
FROM ${BASE_IMAGE}

ARG SANDBOX_UID=10100
ARG SANDBOX_GID=10100
ENV DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8

# Werkzeuge für Coding (git, Python mit venv, curl) plus sshd und socat für den Socket. Bewusst ohne sudo,
# ohne Compiler-Toolchain (kann später als eigene Variante kommen), ohne docker-cli.
RUN apt-get -o Acquire::Retries=3 update \
 && apt-get -o Acquire::Retries=3 install -y --no-install-recommends \
      openssh-server socat bash ca-certificates curl git python3 python3-venv python3-pip \
      procps tar xz-utils less \
 && rm -rf /var/lib/apt/lists/* \
 # Host-Schlüssel aus dem Paket weg: die Sandbox erzeugt bei jedem Start einen eigenen (tmpfs, siehe entrypoint.sh)
 && rm -f /etc/ssh/ssh_host_* \
 && groupadd --gid "${SANDBOX_GID}" coder \
 && groupadd --gid 10010 nuorbread \
 && useradd --uid "${SANDBOX_UID}" --gid coder --groups nuorbread --home-dir /home/coder --no-create-home --shell /bin/bash coder \
 # Kein Passwort und nicht „gesperrt“ (ein ! im Passwortfeld lässt sshd ohne PAM auch Schlüssel ablehnen)
 && usermod -p '*' coder \
 # Keine setuid/setgid-Programme (zusätzlich zu no-new-privileges)
 && find / -xdev -type f -perm /6000 -exec chmod a-s {} + \
 && mkdir -p /workspace /opt/nuorb-sandbox/sock /etc/nuorb-sandbox /home/coder \
 && chown coder:coder /workspace /opt/nuorb-sandbox/sock /home/coder \
 && chmod 0755 /opt/nuorb-sandbox/sock && chmod 0700 /home/coder

COPY sshd_config /etc/ssh/sshd_config.nuorb
# Git für fremde Repos: keine Hooks aus dem Repo, keine file://-Remotes ohne ausdrücklichen Wunsch (Threat Model 5.3 A4)
COPY gitconfig /etc/gitconfig
COPY entrypoint.sh /usr/local/bin/nuorb-sandbox-entrypoint
RUN chmod 0644 /etc/ssh/sshd_config.nuorb /etc/gitconfig && chmod 0755 /usr/local/bin/nuorb-sandbox-entrypoint

LABEL org.opencontainers.image.title="NuOrb coding sandbox" \
      org.opencontainers.image.source="https://github.com/Anarki-LNX/nuorb"
USER ${SANDBOX_UID}:${SANDBOX_GID}
WORKDIR /workspace
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["/bin/sh", "-c", "test -S /opt/nuorb-sandbox/sock/ssh.sock"]
ENTRYPOINT ["/usr/local/bin/nuorb-sandbox-entrypoint"]
