# NuOrb Egress-Proxy für die Coding-Sandbox: Squid als reiner CONNECT-Proxy mit Allowlist.
# Squid ist GPL-2.0-or-later und läuft als eigener Container (eigenständiges Programm, nicht mit NuOrb verlinkt);
# siehe NOTICE.md und THIRD_PARTY_LICENSES.md.
# Alpine: kleinstes gepflegtes Squid-Paket. Digest (Index, amd64/arm64) gepinnt am 29.11.2026.
ARG BASE_IMAGE=alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
FROM ${BASE_IMAGE}
# Erst die Pakete des gepinnten Basis-Images aktualisieren: Sonst bleiben dessen inzwischen behobene Lücken im Image.
RUN apk upgrade --no-cache \
 && apk add --no-cache squid \
 && rm -f /etc/squid/squid.conf.default /etc/squid/*.default \
 && find / -xdev -type f -perm /6000 -exec chmod a-s {} +
COPY squid.conf /etc/squid/squid.conf
RUN chmod 0644 /etc/squid/squid.conf && id squid
# allowlist.txt kommt per Mount (compose.sandbox.yaml), damit sie ohne neuen Build änderbar ist. Fehlt sie, ist die
# ACL leer und „deny !allowlist“ lehnt alles ab (fail closed, Squid startet trotzdem).
LABEL org.opencontainers.image.title="NuOrb egress proxy" \
      org.opencontainers.image.source="https://github.com/Anarki-LNX/nuorb" \
      org.opencontainers.image.licenses="GPL-2.0-or-later"
USER squid
EXPOSE 3128
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["/bin/sh", "-c", "nc -z 127.0.0.1 3128"]
ENTRYPOINT ["/usr/sbin/squid", "-N", "-f", "/etc/squid/squid.conf"]
