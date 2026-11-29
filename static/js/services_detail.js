/* static/js/service-detail.js
   Service detail page (/services/<id>). Reads the id from the URL, loads that
   service from /api/services/<id>, and lists other services from the same category. */
(function () {
  "use strict";

  const mainEl = document.getElementById("sd-main");
  const relatedEl = document.getElementById("sd-related");
  const relatedRow = document.getElementById("sd-related-row");
  const relatedTitle = document.getElementById("sd-related-title");

  // Same colours and icons as the services page
  const PALETTE = [
    ["#eff6ff", "#2563eb"], ["#fff7ed", "#ea580c"], ["#ecfdf5", "#059669"],
    ["#fdf2f8", "#db2777"], ["#f5f3ff", "#7c3aed"], ["#fefce8", "#ca8a04"]
  ];
  const ICONS = [
    ["fan", "🌀"], ["light", "💡"], ["wiring", "⚡"], ["switch", "⚡"], ["electric", "⚡"],
    ["pipe", "🚰"], ["leak", "🚰"], ["plumb", "🚰"], ["geyser", "🚿"],
    [" ro ", "💧"], ["water", "💧"], ["purifier", "💧"],
    [" ac ", "❄️"], [" air ", "❄️"], ["refrigerator", "🧊"], ["fridge", "🧊"], ["washing", "🧺"],
    ["carpent", "🪚"], ["furniture", "🪑"], ["paint", "🎨"], ["clean", "🧹"],
    ["appliance", "🔧"], ["repair", "🔧"], ["install", "🛠️"]
  ];

  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function iconFor(s) {
    const text = " " + ((s.name ?? "") + " " + (s.category ?? "")).toLowerCase() + " ";
    for (const [key, icon] of ICONS) {
      if (text.includes(key)) return icon;
    }
    return "🏠";
  }

  // "150-300" -> "₹150 - ₹300" (some rows have the rupee sign, some do not)
  function formatPrice(p) {
    let t = String(p ?? "").trim();
    if (!t) return "";
    if (!t.includes("₹")) t = t.replace(/\d[\d,]*/g, (m) => "₹" + m);
    return t.replace(/\s*[-–]\s*/g, " - ");
  }

  // Pick the same colour pair for a category every time
  function paletteFor(category) {
    let sum = 0;
    for (const ch of String(category || "")) sum += ch.charCodeAt(0);
    return PALETTE[sum % PALETTE.length];
  }

  function showMessage(html) {
    mainEl.innerHTML = html;
  }

  /* ---------- Main service ---------- */

  function renderService(s) {
    const [bg, accent] = paletteFor(s.category);
    const id = encodeURIComponent(s.service_id);
    const price = formatPrice(s.price_range);

    document.title = (s.name ?? "Service") + " — HomeService OS";
    mainEl.style.setProperty("--sp-bg", bg);
    mainEl.style.setProperty("--sp-accent", accent);

    const facts = [];
    if (price) facts.push(`<div><dt>Estimated price</dt><dd class="sd-price">${esc(price)}</dd></div>`);
    if (s.estimated_duration) facts.push(`<div><dt>Estimated time</dt><dd>${esc(s.estimated_duration)}</dd></div>`);
    if (s.required_skill) facts.push(`<div><dt>Technician skill</dt><dd>${esc(s.required_skill)}</dd></div>`);

    showMessage(`
      <div class="sd-hero">
        <span class="sd-hero__icon" aria-hidden="true">${iconFor(s)}</span>
        <div>
          ${s.category ? `<span class="sd-cat">${esc(s.category)}</span>` : ""}
          <h1>${esc(s.name ?? "Service")}</h1>
        </div>
      </div>
      ${s.description ? `<p class="sd-desc">${esc(s.description)}</p>` : ""}
      ${facts.length ? `<dl class="sd-facts">${facts.join("")}</dl>` : ""}
      <div class="sd-actions">
        <a class="sp-btn sp-btn--book" href="/bookings/new?service_id=${id}">Book this service</a>
        <a class="sp-btn sp-btn--more" href="/technicians">Browse technicians</a>
      </div>`);
  }

  /* ---------- More from the same category ---------- */

  function cardHtml(s) {
    const id = encodeURIComponent(s.service_id);
    const price = formatPrice(s.price_range);
    return `
      <article class="sp-card">
        <span class="sp-card__icon" aria-hidden="true">${iconFor(s)}</span>
        <h3 class="sp-card__name">${esc(s.name ?? "Service")}</h3>
        <p class="sp-card__desc">${esc(s.description ?? "")}</p>
        <div class="sp-card__meta">
          ${price ? `<span class="sp-card__price">${esc(price)}</span>` : ""}
          ${s.estimated_duration ? `<span class="sp-card__dur">⏱ ${esc(s.estimated_duration)}</span>` : ""}
        </div>
        <div class="sp-card__actions">
          <a class="sp-btn sp-btn--book" href="/bookings/new?service_id=${id}">Book</a>
          <a class="sp-btn sp-btn--more" href="/services/${id}">Details</a>
        </div>
      </article>`;
  }

  function renderRelated(current, all) {
    if (!current.category) return;
    const others = all
      .filter((s) => s.category === current.category && s.service_id !== current.service_id)
      .slice(0, 4);
    if (!others.length) return;

    const [bg, accent] = paletteFor(current.category);
    relatedEl.style.setProperty("--sp-bg", bg);
    relatedEl.style.setProperty("--sp-accent", accent);
    relatedTitle.textContent = "More in " + current.category;
    relatedRow.innerHTML = others.map(cardHtml).join("");
    relatedEl.hidden = false;
  }

  /* ---------- Start ---------- */

  // /services/5  ->  "5"
  const id = window.location.pathname.split("/").filter(Boolean).pop();

  if (!/^\d+$/.test(id || "")) {
    showMessage('<p class="sp-msg">That service link is not valid. <a href="/services">See all services</a>.</p>');
    return;
  }

  fetch("/api/services/" + id)
    .then((r) => {
      if (r.status === 404) throw new Error("NOT_FOUND");
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    })
    .then((service) => {
      renderService(service);
      // The related list is a bonus: if it fails, the page still works
      return fetch("/api/services")
        .then((r) => (r.ok ? r.json() : []))
        .then((data) => {
          const list = Array.isArray(data) ? data : (data.services ?? data.data ?? []);
          renderRelated(service, list);
        })
        .catch(() => {});
    })
    .catch((err) => {
      if (err.message === "NOT_FOUND") {
        showMessage('<p class="sp-msg">We could not find that service. <a href="/services">See all services</a>.</p>');
      } else {
        showMessage('<p class="sp-msg">Could not load this service (' + esc(err.message) + '). <a href="/services">Back to services</a>.</p>');
      }
    });
})();
