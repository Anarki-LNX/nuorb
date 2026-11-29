// NuOrb: Spendenleiste, fest am unteren Rand jeder Admin-Seite (Admin-Panel und Docker-Zusatzseiten). Eine Umsetzung für alle Seiten,
// Texte je Sprache hier (die Überschrift hat den Akzent in DE und EN an verschiedenen Stellen). Nur textContent und
// Klassen (CSP ohne Inline-Styles und Inline-Skripte), Gestaltung in donate.css.
window.NuDonate = (function () {
  const PAYPAL = "https://www.paypal.com/paypalme/HenryMeinekat";
  const GITHUB = "https://github.com/Anarki-LNX/nuorb";
  const T = {
    de: { head: ["NuOrb ", "unterstützen"], accent: 1,
          text: "Kostenlos und Open Source (MIT). Keine Konten, keine Bezahlfunktionen, kein Tracking.",
          btn: "Über PayPal spenden", short: "Spenden", note: "Freiwillig. Öffnet PayPal in einem neuen Tab. Hier findet keine Zahlung statt.", star: "Stern auf GitHub" },
    en: { head: ["Support ", "NuOrb"], accent: 1,
          text: "Free and open source (MIT). No accounts, no paid features, no tracking.",
          btn: "Donate via PayPal", short: "Donate", note: "Voluntary. Opens PayPal in a new tab. No payment happens here.", star: "Star on GitHub" },
  };
  const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const deco = (text) => { const s = mk("span", "", text); s.setAttribute("aria-hidden", "true"); return s; };
  const ext = (a, href) => { a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; return a; };

  // Schmale Leiste, fest am unteren Rand (donate.css). Der Hinweis zur Zahlung steht als Tooltip und für Screenreader am Knopf.
  function build(lang) {
    const t = T[lang] || T.en;
    const bar = mk("aside", "donate"); bar.id = "nuDonate"; bar.setAttribute("aria-labelledby", "nuDonateTitle");
    bar.setAttribute("data-noi18n", "");   // eigene Texte je Sprache, die Wort-Übersetzung des Panels nicht anwenden
    const h = mk("h2", "donate-title"); h.id = "nuDonateTitle";
    h.append(deco("♥"));
    t.head.forEach((part, i) => { if (part) h.append(i === t.accent ? mk("em", "", part) : document.createTextNode(part)); });
    const star = ext(mk("a", "donate-star"), GITHUB); star.append(deco("☆"), mk("span", "", t.star));
    const btn = ext(mk("a", "donate-btn"), PAYPAL); btn.append(deco("♡"), mk("span", "donate-long", t.btn), mk("span", "donate-short", t.short), deco("↗"));
    btn.title = t.note; btn.setAttribute("aria-description", t.note);
    bar.append(h, mk("p", "donate-line", t.text), star, btn);
    return bar;
  }

  // render(Container, Sprache): Karte am Ende des Containers anlegen oder in der neuen Sprache ersetzen
  function render(container, lang) {
    if (!container) return;
    const old = document.getElementById("nuDonate");
    const card = build(lang === "de" ? "de" : "en");
    if (old) old.replaceWith(card); else container.append(card);
  }
  // Admin-Panel: am Ende der Hauptspalte, Sprache des Panels, beim Umschalten neu
  const adminMain = () => document.querySelector("main#main.main");
  const adminLang = () => (window.I18N && window.I18N.lang) || document.documentElement.lang || "de";
  function auto() {
    const m = adminMain();
    if (!m) return;
    render(m, adminLang());
    // Vor der Anmeldung stellt das Panel die Sprache erst nach dem Laden ein (applyCfg): dann neu in der richtigen Sprache
    new MutationObserver(() => render(adminMain(), adminLang())).observe(document.documentElement, { attributes: true, attributeFilter: ["lang"] });
    document.addEventListener("click", (e) => {
      if (e.target.closest && e.target.closest("[data-langtoggle] button")) setTimeout(() => render(adminMain(), adminLang()), 60);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", auto); else auto();
  return { render };
})();
