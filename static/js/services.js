/* static/js/services.js
   Services page. Services are grouped by category and every category is a row
   of cards that slides right to left. The row pauses while the mouse is over it,
   while a finger is on it, or while a card has keyboard focus. The arrow buttons
   and swiping also work. Search and the category chips filter the rows. */
(function () {
  "use strict";

  const lanesEl = document.getElementById("sp-lanes");
  const chipsEl = document.getElementById("sp-chips");
  const searchEl = document.getElementById("sp-search");

  const reduceMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  let all = [];          // every service from the API
  let category = "";     // selected chip ("" = All)
  let lanes = [];        // the rows currently on screen
  let rafId = 0;
  let lastTime = 0;
  let observer = null;

  // [soft background, accent colour] - each category row gets the next pair
  const PALETTE = [
    ["#eff6ff", "#2563eb"], ["#fff7ed", "#ea580c"], ["#ecfdf5", "#059669"],
    ["#fdf2f8", "#db2777"], ["#f5f3ff", "#7c3aed"], ["#fefce8", "#ca8a04"]
  ];

  // First keyword found in "name + category" picks the icon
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

  const getId = (s) => s.service_id;
  const getName = (s) => s.name ?? "Service";
  const getCat = (s) => s.category ?? "";
  // "150-300" -> "₹150 - ₹300" (some rows have the rupee sign, some do not)
  function formatPrice(p) {
    let t = String(p ?? "").trim();
    if (!t) return null;
    if (!t.includes("₹")) t = t.replace(/\d[\d,]*/g, (m) => "₹" + m);
    return t.replace(/\s*[-–]\s*/g, " - ");
  }
  const getPrice = (s) => formatPrice(s.price_range);

  function iconFor(s) {
    const text = " " + (getName(s) + " " + getCat(s)).toLowerCase() + " ";
    for (const [key, icon] of ICONS) {
      if (text.includes(key)) return icon;
    }
    return "🏠";
  }

  /* ---------- Filters ---------- */

  const categories = () => [...new Set(all.map(getCat).filter(Boolean))];

  function filtered() {
    const q = searchEl.value.trim().toLowerCase();
    return all.filter((s) => {
      const text = (getName(s) + " " + (s.description ?? "") + " " + getCat(s)).toLowerCase();
      return (!category || getCat(s) === category) && (!q || text.includes(q));
    });
  }

  // Lets the home page tiles open /services?category=... and ?q=...
  function applyUrlParams() {
    const p = new URLSearchParams(window.location.search);
    const q = p.get("q");
    if (q) searchEl.value = q;

    const want = (p.get("category") || "").trim().toLowerCase();
    if (!want) return;
    const cats = categories();
    const hit =
      cats.find((c) => c.toLowerCase() === want) ||
      cats.find((c) => want.indexOf(c.toLowerCase()) === 0 || c.toLowerCase().indexOf(want) === 0);
    if (hit) category = hit;
  }

  function renderChips() {
    chipsEl.innerHTML = "";
    const cats = categories();
    if (!cats.length) return;
    ["", ...cats].forEach((c) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "sp-chip" + (c === category ? " active" : "");
      b.textContent = c || "All";
      b.setAttribute("aria-pressed", c === category ? "true" : "false");
      b.addEventListener("click", () => {
        category = c;
        renderChips();
        renderLanes();
      });
      chipsEl.appendChild(b);
    });
  }

  /* ---------- Building a row ---------- */

  function cardHtml(s, isCopy) {
    const id = encodeURIComponent(getId(s));
    const price = getPrice(s);
    const dur = s.estimated_duration;
    // Repeated copies exist only to make the loop seamless:
    // keep them out of screen readers and the tab order.
    const hide = isCopy ? ' tabindex="-1"' : "";
    return `
      <article class="sp-card"${isCopy ? ' aria-hidden="true"' : ""}>
        <span class="sp-card__icon" aria-hidden="true">${iconFor(s)}</span>
        <h3 class="sp-card__name">${esc(getName(s))}</h3>
        <p class="sp-card__desc">${esc(s.description ?? "")}</p>
        <div class="sp-card__meta">
          ${price ? `<span class="sp-card__price">${esc(price)}</span>` : ""}
          ${dur ? `<span class="sp-card__dur">⏱ ${esc(dur)}</span>` : ""}
        </div>
        <div class="sp-card__actions">
          <a class="sp-btn sp-btn--book" href="/bookings/new?service_id=${id}"${hide}>Book</a>
          <a class="sp-btn sp-btn--more" href="/services/${id}"${hide}>Details</a>
        </div>
      </article>`;
  }

  function buildLane(cat, items, idx) {
    const [bg, accent] = PALETTE[idx % PALETTE.length];
    const section = document.createElement("section");
    section.className = "sp-lane";
    section.style.setProperty("--sp-bg", bg);
    section.style.setProperty("--sp-accent", accent);
    section.setAttribute("aria-label", cat);
    section.innerHTML = `
      <header class="sp-lane__head">
        <h2 class="sp-lane__title">
          <span class="sp-lane__icon" aria-hidden="true">${iconFor({ name: cat, category: cat })}</span>
          <span>${esc(cat)}<small class="sp-lane__count">${items.length} ${items.length === 1 ? "service" : "services"}</small></span>
        </h2>
        <div class="sp-lane__nav" hidden>
          <button type="button" class="sp-arrow" data-dir="-1" aria-label="Scroll ${esc(cat)} services left">‹</button>
          <button type="button" class="sp-arrow" data-dir="1" aria-label="Scroll ${esc(cat)} services right">›</button>
        </div>
      </header>
      <div class="sp-lane__view"><div class="sp-lane__track"></div></div>`;
    return section;
  }

  // Called after the row is in the page, because it needs to measure widths
  function initLane(section, items, idx) {
    const view = section.querySelector(".sp-lane__view");
    const track = section.querySelector(".sp-lane__track");
    const nav = section.querySelector(".sp-lane__nav");

    const lane = {
      view,
      loop: false,        // true = slides by itself, forever
      visible: true,      // only rows on screen are animated
      mouse: false,
      focus: false,
      pausedUntil: 0,
      pos: 0,             // our own float position (scrollLeft rounds to whole pixels)
      lastSet: 0,
      A: 0,               // width of one full copy of the list
      speed: 34 + (idx % 3) * 6   // pixels per second, a little different per row
    };

    track.innerHTML = items.map((s) => cardHtml(s, false)).join("");
    const setW = track.scrollWidth;
    const viewW = view.clientWidth;
    let canScroll = setW > viewW + 1;

    // 3 or more services: repeat the list so the row can slide without ever ending
    if (!reduceMotion && items.length >= 3 && setW > 0) {
      const reps = Math.max(1, Math.ceil(viewW / setW));
      let html = "";
      for (let k = 0; k < reps * 3; k++) {
        html += items.map((s) => cardHtml(s, k > 0)).join("");
      }
      track.innerHTML = html;
      lane.A = track.scrollWidth / 3;
      lane.loop = true;
      lane.pos = lane.A;               // start in the middle copy
      view.scrollLeft = lane.A;
      lane.lastSet = view.scrollLeft;
      canScroll = true;
    }

    if (canScroll) {
      view.classList.add("is-scroll");
      nav.hidden = false;
    }

    // Pause rules
    const pause = (ms) => { lane.pausedUntil = performance.now() + ms; };
    view.addEventListener("pointerenter", (e) => { if (e.pointerType === "mouse") lane.mouse = true; });
    view.addEventListener("pointerleave", () => { lane.mouse = false; });
    section.addEventListener("focusin", (e) => { lane.focus = e.target.matches(":focus-visible"); });
    section.addEventListener("focusout", () => { lane.focus = false; });
    view.addEventListener("wheel", () => pause(2500), { passive: true });
    view.addEventListener("touchstart", () => pause(4000), { passive: true });
    view.addEventListener("touchmove", () => pause(4000), { passive: true });

    // Arrow buttons
    section.querySelectorAll(".sp-arrow").forEach((btn) => {
      btn.addEventListener("click", () => {
        pause(4000);
        view.scrollBy({
          left: Number(btn.dataset.dir) * Math.max(240, view.clientWidth * 0.8),
          behavior: reduceMotion ? "auto" : "smooth"
        });
      });
    });

    section._lane = lane;
    lanes.push(lane);
    if (observer) observer.observe(section);
  }

  /* ---------- The sliding loop ---------- */

  function tick(now) {
    rafId = requestAnimationFrame(tick);
    const dt = Math.min(now - lastTime, 50) / 1000;
    lastTime = now;

    for (const l of lanes) {
      if (!l.loop || !l.visible) continue;
      const el = l.view;

      // Someone dragged, swiped or used an arrow: follow them and wait a moment
      const sl = el.scrollLeft;
      if (Math.abs(sl - l.lastSet) > 1.5) {
        l.pos = sl;
        l.pausedUntil = now + 2500;
      }

      const auto = now >= l.pausedUntil && !l.mouse && !l.focus;
      if (auto) l.pos += l.speed * dt;      // content moves right to left

      // Stay inside the middle copy; jumping by one copy width is invisible
      let wrapped = false;
      if (l.pos < l.A * 0.5) { l.pos += l.A; wrapped = true; }
      else if (l.pos > l.A * 1.5) { l.pos -= l.A; wrapped = true; }

      if (auto || wrapped) el.scrollLeft = l.pos;
      l.lastSet = el.scrollLeft;
    }
  }

  function startLoop() {
    if (rafId || !lanes.some((l) => l.loop)) return;
    lastTime = performance.now();
    rafId = requestAnimationFrame(tick);
  }

  function stopLoop() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = 0;
    if (observer) { observer.disconnect(); observer = null; }
    lanes = [];
  }

  /* ---------- Rendering ---------- */

  function renderLanes() {
    stopLoop();
    const list = filtered();

    if (!list.length) {
      lanesEl.innerHTML = '<p class="sp-msg">No services found.</p>';
      return;
    }

    // Group by category, keeping the order they first appear in
    const groups = new Map();
    list.forEach((s) => {
      const c = getCat(s) || "Other services";
      if (!groups.has(c)) groups.set(c, []);
      groups.get(c).push(s);
    });

    lanesEl.innerHTML = "";

    if ("IntersectionObserver" in window) {
      observer = new IntersectionObserver((entries) => {
        entries.forEach((en) => {
          if (en.target._lane) en.target._lane.visible = en.isIntersecting;
        });
      }, { rootMargin: "120px" });
    }

    let i = 0;
    groups.forEach((items, cat) => {
      const section = buildLane(cat, items, i);
      lanesEl.appendChild(section);
      initLane(section, items, i);
      i++;
    });

    startLoop();
  }

  /* ---------- Start ---------- */

  searchEl.addEventListener("input", renderLanes);

  // Rebuild when the width changes (rotating a phone, resizing the window)
  let resizeTimer = 0;
  let lastWidth = window.innerWidth;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (all.length && window.innerWidth !== lastWidth) {
        lastWidth = window.innerWidth;
        renderLanes();
      }
    }, 250);
  });

  fetch("/api/services")
    .then((r) => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); })
    .then((data) => {
      all = Array.isArray(data) ? data : (data.services ?? data.data ?? []);
      applyUrlParams();
      renderChips();
      renderLanes();
    })
    .catch((err) => {
      lanesEl.innerHTML = '<p class="sp-msg">Could not load services (' + esc(err.message) + ').</p>';
    });
})();
