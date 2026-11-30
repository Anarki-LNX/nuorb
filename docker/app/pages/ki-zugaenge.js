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
    cloud_note: "Without this, the proxy only forwards to the local brain and endpoints in your home network. The role needs cloud permission as well (above). Requests marked as confidential always stay local.",
    f_handoff: "Hand over to the coding gateway (file, token not shown)", create: "Create access",
    h_targets: "Target addresses", targets_intro: "The proxy sends only to targets you have confirmed here, with the key that was set at that time. If an address or key changes, it stops until you confirm again. Confirm only what you entered yourself.",
    targets_limits: "Limits: NuOrb recognizes Ollama cloud models only by their name. Do not copy them under another name. Without https it cannot verify a service on another computer, and an address of the Docker host counts as another computer.",
    gate_open: "Revoke all access and allow sending", lock_repair: "Fix lock file permissions",
    reset: "Set damaged file aside", h_rules: "Cloud per role", save_rules: "Save roles", th_sensitive: "Always confidential",
    rules_intro: "Without permission here, a role never uses the cloud, even if a cloud model is assigned to it. “Always confidential” keeps every request of the role local, whatever the service sends.",
    f_sensitive: "Always confidential (never cloud, whatever the service sends)",
    th_target: "Target", th_addr: "Configured address", th_confirmed: "Confirmed address", th_state: "Status",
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
    cloud_note: "Ohne diese Freigabe leitet der Proxy nur an das lokale Gehirn und an Endpunkte im Heimnetz weiter. Auch die Rolle braucht die Cloud-Freigabe (oben). Als vertraulich markierte Anfragen bleiben immer lokal.",
    f_handoff: "An das Coding-Gateway übergeben (Datei, Token wird nicht angezeigt)", create: "Zugang anlegen",
    h_targets: "Zieladressen", targets_intro: "Der Proxy sendet nur an Ziele, die du hier bestätigt hast, und nur mit dem Schlüssel von damals. Ändert sich Adresse oder Schlüssel, sendet er nichts mehr, bis du neu bestätigst. Bestätige nur, was du selbst eingetragen hast.",
    targets_limits: "Grenzen: Cloud-Modelle von Ollama erkennt NuOrb nur am Namen. Kopiere sie nicht unter einem anderen Namen. Einen Dienst auf einem anderen Rechner kann NuOrb ohne https nicht prüfen, und eine Adresse des Docker-Hosts zählt als anderer Rechner.",
    gate_open: "Alle Zugänge widerrufen und Senden erlauben", lock_repair: "Rechte der Sperrdatei korrigieren",
    reset: "Beschädigte Datei beiseitelegen", h_rules: "Cloud je Rolle", save_rules: "Rollen speichern", th_sensitive: "Immer vertraulich",
    rules_intro: "Ohne Freigabe hier nutzt eine Rolle nie die Cloud, auch wenn ihr ein Cloud-Modell zugewiesen ist. „Immer vertraulich“ hält jede Anfrage der Rolle lokal, egal was der Dienst sendet.",
    f_sensitive: "Immer vertraulich (nie Cloud, egal was der Dienst sendet)",
    th_target: "Ziel", th_addr: "Eingestellte Adresse", th_confirmed: "Bestätigte Adresse", th_state: "Status",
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
          noHandoff: "Übergabe an das Coding-Gateway ist erst möglich, wenn es eingerichtet ist.",
          noTargets: "Noch keine Ziele eingerichtet.", confirm: "Bestätigen", remove: "Bestätigung entfernen",
          state: { ok: "bestätigt", missing: "nicht bestätigt, gesperrt", changed: "Adresse geändert, gesperrt", key_changed: "Schlüssel geändert, gesperrt", unreadable: "Schlüssel oder config.yaml nicht lesbar oder ungültig", ambiguous: "Eintrag nicht eindeutig (config.yaml: „<<“ oder Platzhalterwert?), gesperrt", invalid: "keine gültige Adresse", gone: "nicht mehr eingerichtet" },
          cloudTag: "Cloud", sureTarget: (id, u, t) => `${u}\n\nSchlüssel: ${!t.key_set ? "keiner eingetragen" : t.key_hint ? "endet auf " + t.key_hint : "eingetragen (zu kurz zum Anzeigen)"}\n\nVergleiche das Ende mit dem Schlüssel beim Anbieter. Diese Adresse für das Ziel „${id}“ bestätigen? Anfragen und der jetzt eingetragene Schlüssel gehen dann dorthin. Bestätige nur, wenn du beides selbst eingetragen hast.`,
          sureTargetCloud: (id, u) => `${u}\n\nDiese Adresse liegt nicht im Heimnetz. Das Ziel „${id}“ ausdrücklich als Cloud-Ziel bestätigen? Texte gehen nur dorthin, wenn Zugang und Rolle die Cloud erlauben.`,
          sureReset: "Beschädigte Dateien beiseitelegen? Sie werden nicht gelöscht. Betroffene Ziele musst du danach neu bestätigen, bis dahin sendet der Proxy dorthin nichts. Ist das Routing betroffen, hat danach keine Rolle mehr Cloud, und eigene Ziele, Preise und Grenzen fehlen.",
          sureRules: (r) => `Diese Änderungen lockern den Schutz:\n\n${r}\n\nTexte dürfen danach an bestätigte Cloud-Ziele gehen, wenn auch der Zugang es erlaubt. Wirklich speichern?`,
          loosen: { allow_cloud: "Cloud wird erlaubt", sensitive: "„Immer vertraulich“ fällt weg" }, noChange: "Nichts geändert.",
          gateStop: "Die Sendesperre ist gesetzt oder ihre Datei fehlt. Der Proxy sendet nichts. Meist ist ein Widerruf gescheitert. Behebe zuerst die Ursache, zum Beispiel eine volle Platte.",
          sureGate: "Alle Zugänge widerrufen und danach das Senden wieder erlauben? Alle bisherigen Tokens werden ungültig, auch das des Coding-Gateways. Lege die nötigen Zugänge danach neu an.",
          lockStop: (p) => `Der Proxy sendet nichts, denn die Sperrdatei ist nicht sicher: ${p}`,
          sureLock: "Rechte der Sperrdatei auf 0600 setzen? Die Datei bleibt dieselbe, nichts wird gelöscht. Danach kann der Proxy wieder senden.",
          saved: "Gespeichert.", sens: "immer vertraulich",
          sureTargetRemove: (t) => `Bestätigung für „${t}“ entfernen? Der Proxy sendet dann nichts mehr an dieses Ziel.` },
    en: { yes: "yes", no: "no", none: "No access yet. Without access the proxy accepts no request.", noUsage: "No usage yet.",
          unlimited: "no limit", tok: "tokens", req: "requests", revoke: "Revoke", busy: "One moment …", created: "Created.",
          sureRevoke: (n) => `Revoke access “${n}”? Services with this token are rejected immediately.`,
          sureCloud: "This access may then send conversation and project texts to cloud providers (by the rules under “Providers & routing”). Really allow?",
          handed: (p) => `Token stored: ${p} (readable only by the coding gateway)`, est: (n) => `${n} estimated`, err: (n) => `${n} errors`,
          info: (p) => `Proxy: http://127.0.0.1:${p}/v1 (reachable only inside the container, exactly one process). Models are named nuorb/<role>.`,
          noHandoff: "Handing over to the coding gateway is possible once it is set up.",
          noTargets: "No targets set up yet.", confirm: "Confirm", remove: "Remove confirmation",
          state: { ok: "confirmed", missing: "not confirmed, blocked", changed: "address changed, blocked", key_changed: "key changed, blocked", unreadable: "key or config.yaml not readable or invalid", ambiguous: "entry is ambiguous (config.yaml: “<<” or placeholder value?), blocked", invalid: "no valid address", gone: "no longer set up" },
          cloudTag: "cloud", sureTarget: (id, u, t) => `${u}\n\nKey: ${!t.key_set ? "none set" : t.key_hint ? "ends with " + t.key_hint : "set (too short to show)"}\n\nCompare the ending with the key at your provider. Confirm this address for the target “${id}”? Requests and the key that is set now will then go there. Confirm only if you entered both yourself.`,
          sureTargetCloud: (id, u) => `${u}\n\nThis address is not in your home network. Explicitly confirm the target “${id}” as a cloud target? Texts only go there if both the access and the role allow cloud.`,
          sureReset: "Set damaged files aside? They are not deleted. Afterwards you have to confirm the affected targets again. Until then the proxy sends nothing to them. If routing is affected, no role has cloud access afterwards, and custom targets, prices and limits are missing.",
          sureRules: (r) => `These changes loosen protection:\n\n${r}\n\nTexts may then go to confirmed cloud targets if the access token also allows it. Really save?`,
          loosen: { allow_cloud: "cloud will be allowed", sensitive: "“Always confidential” will be removed" }, noChange: "Nothing changed.",
          gateStop: "The send lock is set or its file is missing. The proxy sends nothing. Usually revoking an access failed. Fix the cause first, for example a full disk.",
          sureGate: "Revoke all access and then allow sending again? All existing tokens become invalid, including the one of the coding gateway. Create the access you need again afterwards.",
          lockStop: (p) => `The proxy sends nothing because the lock file is not safe: ${p}`,
          sureLock: "Set the permissions of the lock file to 0600? The file stays the same and nothing is deleted. The proxy can send again afterwards.",
          saved: "Saved.", sens: "always confidential",
          sureTargetRemove: (t) => `Remove the confirmation for “${t}”? The proxy will then send nothing to this target.` },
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

  function showLock(d) {
    $("lockMsg").hidden = !d.lock.problem;
    $("lockMsg").textContent = d.lock.problem ? m.lockStop(I.tr(d.lock.problem)) : "";
    $("lockFix").hidden = !(d.lock.problem && d.lock.fixable);
    $("gateMsg").hidden = $("gateFix").hidden = d.gate.open;
    $("gateMsg").textContent = d.gate.open ? "" : m.gateStop;
  }
  $("gateOpen").addEventListener("click", async () => {
    if (!confirm(m.sureGate)) return;
    try { await I.api("/api/llm-clients/gate-open", { confirm: true }); await load(); }
    catch (e) { $("gateMsg").hidden = false; $("gateMsg").textContent = err(e); }
  });
  $("lockRepair").addEventListener("click", async () => {
    if (!confirm(m.sureLock)) return;
    try { await I.api("/api/llm-clients/lock-repair", { confirm: true }); await load(); }
    catch (e) { $("lockMsg").hidden = false; $("lockMsg").textContent = err(e); }
  });

  function show() {
    showLock(data);
    const tb = $("clientBody"); tb.replaceChildren();
    if (!data.clients.length) { const td = tb.insertRow().insertCell(); td.colSpan = 6; td.className = "muted"; td.textContent = m.none; }
    for (const c of data.clients) {
      names[c.id] = c.name;
      const tr = tb.insertRow();
      tr.insertCell().textContent = c.name;
      tr.insertCell().textContent = c.roles.map(roleLabel).join(", ");
      tr.insertCell().textContent = (c.allow_cloud ? m.yes : m.no) + (c.sensitive ? ", " + m.sens : "");
      tr.insertCell().textContent = fmtBudget(c.budget || {});
      tr.insertCell().textContent = c.created ? new Date(c.created * 1000).toLocaleString(I.lang === "de" ? "de-DE" : "en-GB") : "";
      const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = m.revoke;
      b.addEventListener("click", async () => {
        if (!confirm(m.sureRevoke(c.name))) return;
        try { await I.api(`/api/llm-clients/${encodeURIComponent(c.id)}/revoke`, { confirm: true }); await load(); }
        catch (e) {
          $("listMsg").hidden = false; $("listMsg").textContent = err(e);
          await load().catch(() => {});   // zeigt auch eine jetzt gesetzte Sendesperre
        }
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

  async function targetCall(path, body) {
    const msg = $("targetMsg"); msg.hidden = true;
    try { await I.api(path, body); } catch (e) { msg.hidden = false; msg.textContent = err(e); }
    await loadTargets(true);
  }

  // Im Dialog steht die Adresse zuerst und nur die Ziel-ID: Der Anzeigename stammt aus config.yaml (Review 3b X4).
  // Ob es ein Cloud-Ziel ist, entscheidet der Server nach der Auflösung. Erst dann fragt die Seite danach (X2).
  async function confirmTarget(t) {
    if (!confirm(m.sureTarget(t.id, t.url, t))) return;
    const path = "/api/llm-clients/targets", body = { target: t.id, url: t.url, confirm: true, check: t.check };
    try { $("targetMsg").hidden = true; await I.api(path, body); } catch (e) {
      if (e.data && e.data.confirm_cloud) {
        if (confirm(m.sureTargetCloud(t.id, t.url))) await targetCall(path, { ...body, confirm_cloud: true });
        return;
      }
      $("targetMsg").hidden = false; $("targetMsg").textContent = err(e);
    }
    await loadTargets(true);
  }
  $("ruleReset").addEventListener("click", async () => {
    if (!confirm(m.sureReset)) return;
    let msg = "";
    try { await I.api("/api/llm-clients/targets/reset", { confirm: true }); } catch (e) { msg = err(e); }
    await loadTargets(true); await loadRules();
    if (msg) $("ruleMsg").textContent = msg;
  });
  $("targetReset").addEventListener("click", () => { if (confirm(m.sureReset)) targetCall("/api/llm-clients/targets/reset", { confirm: true }); });

  // Bestätigt wird genau die angezeigte Adresse. Hat sie sich inzwischen geändert, lehnt der Server ab (Review W1).
  function showTargets(d, keepMsg) {
    if (d.problem || !keepMsg) { $("targetMsg").hidden = !d.problem; $("targetMsg").textContent = d.problem ? I.tr(d.problem) : ""; }
    $("targetFix").hidden = !d.problem;
    const tb = $("targetBody"); tb.replaceChildren();
    if (!d.targets.length) { const td = tb.insertRow().insertCell(); td.colSpan = 5; td.className = "muted"; td.textContent = m.noTargets; }
    for (const t of d.targets) {
      const tr = tb.insertRow(), name = t.id === "local" ? I.tr(t.label) : `${t.label} (${t.id})`;
      tr.insertCell().textContent = name;
      for (const u of [t.url, (t.confirmed && t.confirmed.url) || ""]) { const td = tr.insertCell(); td.className = "mono"; td.textContent = u; }
      const isCloud = t.state === "ok" && t.confirmed ? t.confirmed.cloud : t.cloud;
      tr.insertCell().textContent = (m.state[t.state] || t.state) + (isCloud && t.state !== "invalid" ? " · " + m.cloudTag : "");
      const td = tr.insertCell();
      const add = (label, fn) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn"; b.textContent = label; b.addEventListener("click", fn); td.append(b, " "); };
      if (t.url && t.check && !d.problem) add(m.confirm, () => confirmTarget(t));
      if (t.confirmed) add(m.remove, () => {
        if (confirm(m.sureTargetRemove(t.id))) targetCall(`/api/llm-clients/targets/${encodeURIComponent(t.id)}/remove`, { confirm: true });
      });
    }
  }

  async function loadTargets(keepMsg) {
    try { showTargets(await I.api("/api/llm-clients/targets"), keepMsg); }
    catch (e) { $("targetMsg").hidden = false; $("targetMsg").textContent = err(e); }
  }

  // Cloud und „immer vertraulich“ je Rolle (routes.json). Alles andere darin bleibt, wie es gerade gespeichert ist.
  let ruleRev = "";
  async function loadRules() {
    try {
      const d = await I.api("/api/llm-clients/routing");
      ruleRev = d.rev;
      const tb = $("ruleBody"); tb.replaceChildren();
      for (const r of Object.keys(data.roles)) {
        const tr = tb.insertRow(), e = d.routes.roles[r] || {};
        tr.insertCell().textContent = roleLabel(r);
        for (const f of ["allow_cloud", "sensitive"]) {
          const i = document.createElement("input"); i.type = "checkbox"; i.checked = e[f] === true;
          i.dataset.role = r; i.dataset.flag = f; i.dataset.was = i.checked ? "1" : "0"; i.setAttribute("aria-label", `${roleLabel(r)}: ${f === "sensitive" ? m.sens : m.cloudTag}`);
          tr.insertCell().append(i);
        }
      }
      $("ruleSave").disabled = !!d.problem;   // beschädigte routes.json nie überschreiben
      $("ruleFix").hidden = !d.problem;
      if (d.problem) $("ruleMsg").textContent = I.tr(d.problem);
    } catch (e) { $("ruleSave").disabled = true; $("ruleMsg").textContent = err(e); }
  }
  // Nur geänderte Schalter senden. Einschränken geht immer. Lockerungen nennt der Server, der Dialog zeigt jede davon,
  // und gespeichert wird erst mit genau dieser Liste und dem geladenen Stand (Review 3c Y5).
  $("ruleSave").addEventListener("click", async () => {
    const changes = {};
    for (const i of document.querySelectorAll("#ruleBody input"))
      if (i.checked !== (i.dataset.was === "1")) (changes[i.dataset.role] = changes[i.dataset.role] || {})[i.dataset.flag] = i.checked;
    if (!Object.keys(changes).length) { $("ruleMsg").textContent = m.noChange; return; }
    const path = "/api/llm-clients/roles", body = { changes, rev: ruleRev };
    $("ruleSave").disabled = true; $("ruleMsg").textContent = m.busy;
    let msg = m.saved;
    try { await I.api(path, body); } catch (e) {
      if (!(e.data && e.data.loosens)) msg = err(e);
      else {
        const list = e.data.loosens.map((x) => { const [r, f] = x.split(":"); return "- " + roleLabel(r) + ": " + (m.loosen[f] || f); });
        if (!confirm(m.sureRules(list.join("\n")))) { $("ruleSave").disabled = false; $("ruleMsg").textContent = ""; return; }
        try { await I.api(path, { ...body, confirm_loosen: e.data.loosens }); } catch (e2) { msg = err(e2); }
      }
    }
    await loadRules();
    $("ruleMsg").textContent = msg;
  });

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
                   handoff: $("cHandoff").checked, sensitive: $("cSensitive").checked };
    $("cCreate").disabled = true; $("cMsg").textContent = m.busy;
    try {
      const r = await I.api("/api/llm-clients/create", body);
      $("cMsg").textContent = m.created;
      $("tokenBox").hidden = false;
      $("tokenText").textContent = r.token || "";
      $("tokenText").hidden = !r.token;
      $("tokenHandoff").hidden = !r.handoff; $("tokenHandoff").textContent = r.handoff ? m.handed(r.handoff) : "";
      $("cName").value = ""; $("cCloud").checked = false; $("cSensitive").checked = false;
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
    loadTargets();
    loadRules();
  }).catch((e) => { $("listMsg").hidden = false; $("listMsg").textContent = err(e); });
};
