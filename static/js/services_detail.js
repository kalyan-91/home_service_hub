/* =====================================================================
   services-detail.js  ->  save as  static/js/services-detail.js
   Used by templates/services/detail.html (URL: /services/<id>)

   - Reads the id from the URL, loads GET /api/services/<id>
   - Fills <section id="sd-main"> with the service details
   - Fills the "More in <category>" row from GET /api/services
   - Shows a clear message (never an endless "Loading...") if anything fails
   Its own styles are injected below, so no extra CSS file is needed.
   ===================================================================== */
(function () {
  "use strict";

  var main = document.getElementById("sd-main");
  var relatedWrap = document.getElementById("sd-related");
  var relatedRow = document.getElementById("sd-related-row");
  var relatedTitle = document.getElementById("sd-related-title");
  if (!main) return;

  /* ---------- Styles (injected, scoped with the sdx- prefix) ---------- */
  var css = [
    ".sdx-head{display:flex;align-items:center;gap:16px;margin-bottom:18px}",
    ".sdx-icon{display:grid;place-items:center;width:60px;height:60px;flex:none;border-radius:16px;",
    "background:linear-gradient(135deg,#feeee4,#fde3c9);border:1px solid #ffdbb7}",
    ".sdx-icon svg{width:28px;height:28px;fill:none;stroke:#d9723c;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}",
    ".sdx-cat{display:inline-block;margin-bottom:8px;padding:5px 12px;border-radius:999px;background:#fbece0;",
    "color:#c2622a;font-size:12px;font-weight:700;letter-spacing:.01em;line-height:1.2}",
    ".sdx-title{margin:0;font-size:28px;line-height:1.2;color:#14283d}",
    ".sdx-desc{margin:0 0 22px;font-size:17px;line-height:1.55;color:#5b6573}",
    ".sdx-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin:0 0 24px;padding:0;list-style:none}",
    ".sdx-fact{padding:14px 16px;border-radius:14px;background:#fdfbf7;border:1px solid rgba(20,40,61,.08)}",
    ".sdx-fact span{display:block;margin-bottom:4px;font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#8a93a0}",
    ".sdx-fact strong{font-size:18px;color:#14283d}",
    ".sdx-actions{display:flex;flex-wrap:wrap;gap:12px}",
    ".sdx-btn{display:inline-block;padding:12px 22px;border-radius:12px;border:2px solid transparent;font-size:15px;font-weight:700;",
    "text-decoration:none;cursor:pointer;font-family:inherit;transition:background .2s,color .2s}",
    ".sdx-btn--primary{background:#d9722b;color:#fff}",
    ".sdx-btn--primary:hover{background:#c2622a}",
    ".sdx-btn--ghost{border-color:#d9722b;color:#c2622a;background:transparent}",
    ".sdx-btn--ghost:hover{background:#fbece0}",
    ".sdx-msg{margin:0 0 14px;color:#5b6573;font-size:16px}",
    ".sdx-relrow{display:flex;flex-wrap:wrap;gap:14px}",
    ".sdx-rel{display:flex;flex-direction:column;flex:1 1 200px;max-width:260px;padding:16px 18px;border-radius:14px;",
    "background:#fdfbf7;border:1px solid rgba(20,40,61,.08);border-top:4px solid #d9722b;color:#14283d;text-decoration:none;",
    "transition:transform .2s,box-shadow .2s}",
    ".sdx-rel:hover{transform:translateY(-4px);box-shadow:0 14px 26px -14px rgba(20,40,61,.3)}",
    ".sdx-rel strong{font-size:16px;line-height:1.25;margin-bottom:6px}",
    ".sdx-rel span{font-size:14px;color:#5b6573;margin-bottom:12px}",
    ".sdx-rel em{margin-top:auto;font-style:normal;font-weight:700;font-size:14px;color:#d9722b}"
  ].join("");
  var styleEl = document.createElement("style");
  styleEl.textContent = css;
  document.head.appendChild(styleEl);

  /* ---------- Small helpers ---------- */
  var NS = "http://www.w3.org/2000/svg";

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }

  // One icon per kind of service (24x24 stroke paths)
  function iconPath(category) {
    var c = String(category || "").toLowerCase();
    if (/electric|power/.test(c)) return "M13 2L4 14h7l-1 8 9-12h-7l1-8z";
    if (/plumb|water/.test(c)) return "M12 3s6 6.3 6 10.5A6 6 0 016 13.5C6 9.3 12 3 12 3z";
    if (/appliance|repair|\bac\b|geyser|\bro\b/.test(c)) return "M14.7 6.3a1 1 0 000 1.4l1.6 1.6a1 1 0 001.4 0l3.77-3.77a6 6 0 01-7.94 7.94l-6.91 6.91a2.12 2.12 0 01-3-3l6.91-6.91a6 6 0 017.94-7.94l-3.76 3.76z";
    if (/carpent|furnit|moving|packing/.test(c)) return "M21 8l-9-5-9 5v8l9 5 9-5V8zM3 8l9 5 9-5M12 13v8";
    if (/paint|decor/.test(c)) return "M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4L16.5 3.5z";
    if (/event|cater/.test(c)) return "M12 2l3.1 6.3 6.9 1-5 4.9 1.2 6.9L12 17.8 5.8 21.1 7 14.2 2 9.3l6.9-1L12 2z";
    return "M9 2v6M15 2v6M7 8h10v3a5 5 0 01-10 0V8zM12 16v6";
  }

  function iconEl(category) {
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    var p = document.createElementNS(NS, "path");
    p.setAttribute("d", iconPath(category));
    svg.appendChild(p);
    return svg;
  }

  // "150-300" -> "₹150 – 300";  values that already have ₹ or Rs are kept
  function formatPrice(v) {
    if (v === null || v === undefined || v === "") return "Ask for a quote";
    var s = String(v).trim();
    if (/₹|rs\.?|inr/i.test(s)) return s;
    return "₹" + s.replace(/\s*-\s*/, " – ");
  }

  function getServiceId() {
    var m = location.pathname.match(/\/services\/(\d+)/);
    if (m) return m[1];
    var q = new URLSearchParams(location.search).get("id");
    return q && /^\d+$/.test(q) ? q : null;
  }

  // fetch JSON with a timeout, so the page can never hang on "Loading..." forever
  function getJSON(url, ms) {
    var ctrl = typeof AbortController === "function" ? new AbortController() : null;
    var timer = setTimeout(function () { if (ctrl) ctrl.abort(); }, ms || 15000);
    return fetch(url, {
      headers: { "Accept": "application/json" },
      credentials: "same-origin",
      signal: ctrl ? ctrl.signal : undefined
    }).then(function (r) {
      clearTimeout(timer);
      if (r.status === 404) { var nf = new Error("not found"); nf.notFound = true; throw nf; }
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }, function (err) { clearTimeout(timer); throw err; });
  }

  /* ---------- Rendering ---------- */
  function showMessage(text, retry) {
    main.textContent = "";
    main.appendChild(el("p", "sdx-msg", text));
    var actions = el("div", "sdx-actions");
    if (retry) {
      var b = el("button", "sdx-btn sdx-btn--primary", "Try again");
      b.type = "button";
      b.addEventListener("click", load);
      actions.appendChild(b);
    }
    var back = el("a", "sdx-btn sdx-btn--ghost", "Browse all services");
    back.href = "/services";
    actions.appendChild(back);
    main.appendChild(actions);
  }

  function renderService(s) {
    document.title = s.name + " \u2014 HomeService OS";
    main.textContent = "";

    var head = el("div", "sdx-head");
    var tile = el("span", "sdx-icon");
    tile.appendChild(iconEl(s.category));
    head.appendChild(tile);
    var titles = el("div");
    titles.appendChild(el("span", "sdx-cat", s.category || "Service"));
    titles.appendChild(el("h1", "sdx-title", s.name));
    head.appendChild(titles);
    main.appendChild(head);

    main.appendChild(el("p", "sdx-desc", s.description || "Ask our team for details about this service."));

    var facts = el("ul", "sdx-facts");
    [
      ["Typical price", formatPrice(s.price_range)],
      ["Time needed", s.estimated_duration || "Varies"],
      ["Skill required", s.required_skill || "Verified technician"]
    ].forEach(function (f) {
      var li = el("li", "sdx-fact");
      li.appendChild(el("span", "", f[0]));
      li.appendChild(el("strong", "", f[1]));
      facts.appendChild(li);
    });
    main.appendChild(facts);

    var actions = el("div", "sdx-actions");
    var book = el("a", "sdx-btn sdx-btn--primary", "Book this service");
    book.href = "/bookings/new?service_id=" + encodeURIComponent(s.service_id);
    var techs = el("a", "sdx-btn sdx-btn--ghost", "See technicians");
    techs.href = "/technicians";
    actions.appendChild(book);
    actions.appendChild(techs);
    main.appendChild(actions);
  }

  function renderRelated(current, all) {
    if (!relatedWrap || !relatedRow) return;
    var list = (Array.isArray(all) ? all : (all && all.services) || []).filter(function (x) {
      return String(x.service_id) !== String(current.service_id) && x.category === current.category;
    }).slice(0, 4);
    if (!list.length) return;

    if (relatedTitle) relatedTitle.textContent = "More in " + current.category;
    relatedRow.textContent = "";
    relatedRow.className = (relatedRow.className + " sdx-relrow").trim();
    list.forEach(function (x) {
      var a = el("a", "sdx-rel");
      a.href = "/services/" + encodeURIComponent(x.service_id);
      a.appendChild(el("strong", "", x.name));
      a.appendChild(el("span", "", formatPrice(x.price_range)));
      a.appendChild(el("em", "", "View details \u2192"));
      relatedRow.appendChild(a);
    });
    relatedWrap.hidden = false;
  }

  /* ---------- Load ---------- */
  function load() {
    var id = getServiceId();
    if (!id) { showMessage("We couldn't tell which service you opened.", false); return; }

    main.textContent = "";
    main.appendChild(el("p", "sp-msg", "Loading service\u2026"));

    getJSON("/api/services/" + encodeURIComponent(id))
      .then(function (service) {
        renderService(service);
        // The related row is a bonus: if it fails, the main details stay on screen
        getJSON("/api/services").then(function (all) { renderRelated(service, all); }).catch(function () {});
      })
      .catch(function (err) {
        if (err && err.notFound) showMessage("This service doesn't exist (or was removed).", false);
        else showMessage("We couldn't load this service right now.", true);
      });
  }

  load();
})();
