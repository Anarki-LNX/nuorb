// NuOrb (Docker): Verwaltungsseite „KI-Zugänge“ (LLM-Proxy nuorb-llmproxy). API /api/llm-clients*.
// Ausgabe nur über textContent, Ereignisse nur über addEventListener (CSP ohne Inline). Das Token zeigt die Seite genau
// einmal nach dem Anlegen (oder gar nicht bei Übergabe an das Coding-Gateway); danach kennt NuOrb nur den Hash.
(window.NuPages = window.NuPages || {})["ki-zugaenge"] = function () {
  const $ = (id) => document.getElementById(id);
  const I = window.NuI18n;
  const EN = {
    h_clients: "Access tokens", intro: "Coding runtime and background services reach the configured models only through the NuOrb proxy. The provider keys stay on this server; each service gets its own token with roles and a daily budget.",
    th_name: "Name", th_roles: "Roles", th_cloud: "Cloud", th_budget: "Daily budget", th_created: "Created",
    h_token: "New token (shown only once)", token_once: "Copy the token now. NuOrb stores only a fingerprint of it and cannot show it again.",
    done: "Done, hide", h_new: "New access", f_name: "Name", f_roles: "Roles (model per role under “Providers & routing”)",
    f_tokens: "Tokens per day (0 = no limit)", f_requests: "Requests per day (0 = no limit)", f_cloud: "May use cloud models",
    cloud_note: "Without this, the proxy only forwards to the local brain and endpoints in your home network. Requests marked as confidential always stay local.",
    f_handoff: "Hand over to the coding gateway (file, token not shown)", create: "Create access",
    h_usage: "Usage (last 7 days)", th_day: "Day", th_client: "Access", th_role: "Role", th_requests: "Requests", th_tokens: "Tokens",
    th_targets: "Targets", th_notes: "Notes",
    usage_note: "Tokens as reported by the provider; if a provider sends no count, NuOrb estimates (bytes / 4) and marks it. No conversation content is logged.",
  };
  const DE = {
    h_clients: "Zugänge", intro: "Coding-Runtime und Hintergrunddienste erreichen die eingerichteten Modelle nur über den NuOrb-Proxy. Die Schlüssel der Anbieter bleiben auf diesem Server; jeder Dienst bekommt ein eigenes Token mit Rollen und Tagesbudget.",
    th_name: "Name", th_roles: "Rollen", th_cloud: "Cloud", th_budget: "Tagesbudget", th_created: "Angelegt",
    h_token: "Neues Token (nur einmal sichtbar)", token_once: "Kopiere das Token jetzt. NuOrb speichert nur einen Fingerabdruck davon und kann es nicht noch einmal zeigen.",
    done: "Erledigt, ausblenden", h_new: "Neuer Zugang", f_name: "Name", f_roles: "Rollen (Modell je Rolle unter „Anbieter & Routing“)",
    f_tokens: "Token pro Tag (0 = ohne Grenze)", f_requests: "Anfragen pro Tag (0 = ohne Grenze)", f_cloud: "Darf Cloud-Modelle nutzen",
    cloud_note: "Ohne diese Freigabe leitet der Proxy nur an das lokale Gehirn und an Endpunkte im Heimnetz weiter. Als vertraulich markierte Anfragen bleiben immer lokal.",
    f_handoff: "An das Coding-Gateway übergeben (Datei, Token wird nicht angezeigt)", create: "Zugang anlegen",
    h_usage: "Verbrauch (letzte 7 Tage)", th_day: "Tag", th_client: "Zugang", th_role: "Rolle", th_requests: "Anfragen", th_tokens: "Token",
    th_targets: "Ziele", th_notes: "Hinweise",
    usage_note: "Token so, wie der Anbieter sie meldet; meldet er keine, schätzt NuOrb (Bytes / 4) und kennzeichnet das. Gesprächsinhalte werden nicht protokolliert.",
  };
  const M = {
    de: { yes: "ja", no: "nein", none: "Noch keine Zugänge. Ohne Zugang nimmt der Proxy keine Anfrage an.", noUsage: "Noch kein Verbrauch.",
          unlimited: "ohne Grenze", tok: "Token", req: "Anfragen", revoke: "Widerrufen", busy: "Einen Moment …", created: "Angelegt.",
          sureRevoke: (n) => `Zugang „${n}“ widerrufen? Dienste mit diesem Token werden sofort abgewiesen.`,
          sureCloud: "Dieser Zugang darf dann Gesprächs- und Projekttexte an Cloud-Anbieter schicken (nach den Regeln unter „Anbieter & Routing“). Wirklich erlauben?",
          handed: (p) => `Token abgelegt: ${p} (lesbar nur für das Coding-Gateway)`, est: (n) => `${n} geschätzt`, err: (n) => `${n} Fehler`,
          info: (p) => `Proxy: http://127.0.0.1:${p}/v1 (nur im Container erreichbar, genau ein Prozess). Modelle heißen nuorb/<rolle>.`,
          noHandoff: "Übergabe an das Coding-Gateway ist erst möglich, wenn es eingerichtet ist." },
    en: { yes: "yes", no: "no", none: "No access yet. Without access the proxy accepts no request.", noUsage: "No usage yet.",
          unlimited: "no limit", tok: "tokens", req: "requests", revoke: "Revoke", busy: "One moment …", created: "Created.",
          sureRevoke: (n) => `Revoke access “${n}”? Services with this token are rejected immediately.`,
          sureCloud: "This access may then send conversation and project texts to cloud providers (by the rules under “Providers & routing”). Really allow?",
          handed: (p) => `Token stored: ${p} (readable only by the coding gateway)`, est: (n) => `${n} estimated`, err: (n) => `${n} errors`,
          info: (p) => `Proxy: http://127.0.0.1:${p}/v1 (reachable only inside the container, exactly one process). Models are named nuorb/<role>.`,
          noHandoff: "Handing over to the coding gateway is possible once it is set up." },
  };
  let m = M.en, data = { clients: [], usage: { rows: [] }, roles: {} };
  const err = (e) => I.tr(String((e && e.message) || e));
  const names = {};
  const roleLabel = (r) => (I.lang === "de" ? data.roles[r] : I.tr(data.roles[r])) || r;
  const fmtBudget = (b) => {
    const parts = [];
    if (b.tokens_day) parts.push(`${b.tokens_day} ${m.tok}`);
    if (b.requests_day) parts.push(`${b.requests_day} ${m.req}`);
    return parts.length ? parts.join(", ") : m.unlimited;
  };

  function show() {
    const tb = $("clientBody"); tb.replaceChildren();
    if (!data.clients.length) { const td = tb.insertRow().insertCell(); td.colSpan = 6; td.className = "muted"; td.textContent = m.none; }
    for (const c of data.clients) {
      names[c.id] = c.name;
      const tr = tb.insertRow();
      tr.insertCell().textContent = c.name;
      tr.insertCell().textContent = c.roles.map(roleLabel).join(", ");
      tr.insertCell().textContent = c.allow_cloud ? m.yes : m.no;
      tr.insertCell().textContent = fmtBudget(c.budget || {});
      tr.insertCell().textContent = c.created ? new Date(c.created * 1000).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB") : "";
      const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = m.revoke;
      b.addEventListener("click", async () => {
        if (!confirm(m.sureRevoke(c.name))) return;
        try { await I.api(`/api/llm-clients/${encodeURIComponent(c.id)}/revoke`, { confirm: true }); await load(); }
        catch (e) { $("listMsg").hidden = false; $("listMsg").textContent = err(e); }
      });
      tr.insertCell().append(b);
    }
    const ub = $("usageBody"); ub.replaceChildren();
    const rows = (data.usage && data.usage.rows) || [];
    if (!rows.length) { const td = ub.insertRow().insertCell(); td.colSpan = 7; td.className = "muted"; td.textContent = m.noUsage; }
    for (const r of rows) {
      const tr = ub.insertRow();
      tr.insertCell().textContent = r.day;
      tr.insertCell().textContent = names[r.client] || r.client;
      tr.insertCell().textContent = roleLabel(r.role);
      tr.insertCell().textContent = String(r.requests);
      tr.insertCell().textContent = String(r.tokens);
      tr.insertCell().textContent = (r.targets || []).join(", ");
      tr.insertCell().textContent = [r.estimated ? m.est(r.estimated) : "", r.errors ? m.err(r.errors) : ""].filter(Boolean).join(", ");
    }
    $("proxyInfo").textContent = m.info(data.port);
    $("cHandoff").disabled = !data.handoff_available;
    if (!data.handoff_available) { $("cHandoff").checked = false; $("cHandoffRow").title = m.noHandoff; }
  }

  function roleChoices() {
    const box = $("cRoles"); box.replaceChildren();
    for (const r of Object.keys(data.roles)) {
      const l = document.createElement("label"); l.className = "check";
      const i = document.createElement("input"); i.type = "checkbox"; i.value = r; i.checked = r === "coding";
      const s = document.createElement("span"); s.textContent = " " + roleLabel(r);
      l.append(i, s); box.append(l);
    }
  }

  const num = (id) => { const v = $(id).value.trim(); return /^\d+$/.test(v) ? Number(v) : NaN; };
  $("cCreate").addEventListener("click", async () => {
    const allow = $("cCloud").checked;
    if (allow && !confirm(m.sureCloud)) return;
    const body = { name: $("cName").value.trim(), roles: [...document.querySelectorAll("#cRoles input:checked")].map((i) => i.value),
                   allow_cloud: allow, confirm_cloud: allow, tokens_day: num("cTokens"), requests_day: num("cRequests"),
                   handoff: $("cHandoff").checked };
    $("cCreate").disabled = true; $("cMsg").textContent = m.busy;
    try {
      const r = await I.api("/api/llm-clients/create", body);
      $("cMsg").textContent = m.created;
      $("tokenBox").hidden = false;
      $("tokenText").textContent = r.token || "";
      $("tokenText").hidden = !r.token;
      $("tokenHandoff").hidden = !r.handoff; $("tokenHandoff").textContent = r.handoff ? m.handed(r.handoff) : "";
      $("cName").value = ""; $("cCloud").checked = false;
      await load();
    } catch (e) { $("cMsg").textContent = err(e); }
    $("cCreate").disabled = false;
  });
  $("tokenHide").addEventListener("click", () => { $("tokenText").textContent = ""; $("tokenBox").hidden = true; });

  async function load() { data = await I.api("/api/llm-clients"); show(); }

  I.api("/api/llm-clients").then((d) => {
    I.init(d, { en: EN, de: DE }, "h_clients");
    m = M[I.lang] || M.en;
    data = d;
    roleChoices(); show();
  }).catch((e) => { $("listMsg").hidden = false; $("listMsg").textContent = err(e); });
};
