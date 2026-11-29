// NuOrb (Docker): „Gerät koppeln“ – Einmal-Code + QR (nuorb://pair?…), Geräteliste mit Entkoppeln.
// Seit v0.7.5 ein Bereich im Admin-Panel: admin-extra.js lädt parts/koppeln.html in die Ansicht und ruft dann NuPages.koppeln() auf.
(window.NuPages = window.NuPages || {}).koppeln = function () {
  const $ = (id) => document.getElementById(id);
  const I = window.NuI18n;
  const EN = {
    back: "← Back to admin", title: "Pair device", lead: "Connect the {brand} app or a browser to this server. The code is valid for 10 minutes and only once.",
    new: "Create new pairing code", cap_app: "App: scan the QR code", code_lbl: "Code", manual: "Or enter manually in the app:",
    fp_lbl: "Certificate fingerprint (SHA-256 of the home CA)", browser: "Pair a browser instead of the app", h_dev: "Paired devices",
    th_name: "Name", th_kind: "Type", th_seen: "Last seen", th_coding: "Coding",
    coding_note: "Coding: this device may approve actions of coding tasks and start tasks in projects. Off by default. Without it the device only sees its own tasks.",
    off: "Pairing is not required (NUORB_REQUIRE_PAIRING=0): the UI is reachable from the whole home network without pairing.",
    h_sec: "Security", sec: "Do not expose ports 8443/8444 to the internet. When away: use a VPN (e.g. WireGuard or Tailscale) into your home network. Unpair a device here if you lose it.",
    alt_app: "QR code for the app", alt_browser: "QR code for the browser",
  };
  const DE = {
    back: "← Zur Verwaltung", title: "Gerät koppeln", lead: "Verbinde die {brand}-App oder einen Browser mit diesem Server. Der Code gilt 10 Minuten und nur einmal.",
    new: "Neuen Kopplungscode erzeugen", cap_app: "App: QR-Code scannen", code_lbl: "Code", manual: "Oder in der App von Hand eingeben:",
    fp_lbl: "Zertifikats-Fingerabdruck (SHA-256 der Heim-CA)", browser: "Browser statt App koppeln", h_dev: "Gekoppelte Geräte",
    th_name: "Name", th_kind: "Art", th_seen: "Zuletzt", th_coding: "Coding",
    coding_note: "Coding: Das Gerät darf Aktionen von Coding-Aufgaben freigeben und Aufgaben in Projekten starten. Standard aus. Ohne das Recht sieht das Gerät nur seine eigenen Aufgaben.",
    off: "Kopplungspflicht ist aus (NUORB_REQUIRE_PAIRING=0): Die Oberfläche ist im ganzen Heimnetz ohne Kopplung erreichbar.",
    h_sec: "Sicherheit", sec: "Öffne die Ports 8443/8444 nicht ins Internet. Für unterwegs: VPN (z. B. WireGuard oder Tailscale) ins Heimnetz. Ein Gerät, das du verlierst, hier entkoppeln.",
    alt_app: "QR-Code für die App", alt_browser: "QR-Code für den Browser",
  };
  const M = {
    de: { left: (s) => `noch ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} min gültig`, expired: "abgelaufen", revoke: "Entkoppeln",
          sure: "Gerät wirklich entkoppeln?",
          sureCoding: (n) => `„${n}“ das Recht „Coding“ geben? Das Gerät darf dann Aktionen von Coding-Aufgaben freigeben (zum Beispiel Befehle in der Sandbox) und Aufgaben in Projekten starten.`, none: "Noch keine Geräte gekoppelt.", noFp: "eigenes Zertifikat, kein Fingerabdruck nötig",
          cert: (h, n) => `Achtung: Das Zertifikat gilt nicht für „${h}“ (nur ${n}). Trage die Adresse in NUORB_HOSTS in der .env ein und starte den Container neu.` },
    en: { left: (s) => `valid for ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} min`, expired: "expired", revoke: "Unpair",
          sure: "Really unpair this device?",
          sureCoding: (n) => `Give “${n}” the “Coding” right? The device may then approve actions of coding tasks (for example commands in the sandbox) and start tasks in projects.`, none: "No devices paired yet.", noFp: "own certificate, no fingerprint needed",
          cert: (h, n) => `Warning: the certificate does not cover “${h}” (only ${n}). Add the address to NUORB_HOSTS in .env and restart the container.` },
  };
  let m = M.en, timer = null;
  const api = I.api;

  async function devices() {
    const d = await api("/api/pairing/devices");
    $("pairingOff").hidden = d.pairing_required;
    const tb = $("devs"); tb.replaceChildren();
    if (!d.devices.length) { const tr = tb.insertRow(); const td = tr.insertCell(); td.colSpan = 5; td.className = "muted"; td.textContent = m.none; }
    for (const x of d.devices) {
      const tr = tb.insertRow();
      tr.insertCell().textContent = x.name; tr.insertCell().textContent = x.platform;
      tr.insertCell().textContent = (x.last_seen || "").replace("T", " ").slice(0, 16) + (x.ip ? " · " + x.ip : "");
      // Recht „coding“ (Standard aus): Einschalten nur nach Rückfrage, Ausschalten sofort
      const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = x.coding === true;
      cb.setAttribute("aria-label", "Coding · " + x.name);
      cb.addEventListener("change", async () => {
        const on = cb.checked;
        if (on && !confirm(m.sureCoding(x.name))) { cb.checked = false; return; }
        try { await api("/api/pairing/coding", { id: x.id, coding: on, confirm: on }); } catch (e) { cb.checked = !on; }
        devices();
      });
      tr.insertCell().append(cb);
      const b = document.createElement("button"); b.className = "btn"; b.textContent = m.revoke;
      b.addEventListener("click", async () => { if (confirm(m.sure)) { await api("/api/pairing/revoke", { id: x.id }); devices(); } });
      tr.insertCell().append(b);
    }
  }

  $("new").addEventListener("click", async () => {
    const d = await api("/api/pairing/new", {});
    $("out").hidden = false;
    $("qr").src = d.qr; $("qrb").src = d.qr_browser;
    $("code").textContent = d.code; $("url").textContent = d.url; $("burl").textContent = d.browser_url;
    $("fp").textContent = d.fingerprint ? d.fingerprint.match(/.{2}/g).join(":") : m.noFp;
    const host = new URL(d.url).hostname;
    $("certWarn").hidden = d.host_in_cert; $("certWarn").textContent = d.host_in_cert ? "" : m.cert(host, (d.cert_names || []).join(", "));
    clearInterval(timer);
    timer = setInterval(() => {
      if (!document.getElementById("qr")) { clearInterval(timer); return; }   // Bereich verlassen
      const s = Math.max(0, Math.round(d.expires - Date.now() / 1000));
      $("left").textContent = s ? m.left(s) : m.expired;
      if (!s) { clearInterval(timer); $("qr").style.opacity = ".15"; }
      if (s % 5 === 0) devices();
    }, 1000);
  });

  api("/api/setup").then((s) => {
    I.init(s, { en: EN, de: DE }, "title");
    m = M[I.lang];
    devices();
  }).catch(() => {});
};
