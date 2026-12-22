/* Mumbai & Thane Toilet Finder: vanilla JS + Leaflet PWA client. */
(() => {
  "use strict";

  // ------------------------------------------------------------------ state
  const DEFAULT_CENTER = { lat: 19.08, lng: 72.88 };  // between Mumbai and Thane
  const DEFAULT_RADIUS = 1000, MAX_RADIUS = 10000, REFETCH_AFTER_M = 250;
  const savedRadius = Number(localStorage.getItem("radius"));
  const GPS_OPTS = { enableHighAccuracy: true, timeout: 12000, maximumAge: 15000 };
  const GPS_OPTS_LOW = { enableHighAccuracy: false, timeout: 15000, maximumAge: 120000 };

  const state = {
    config: null,
    origin: null,          // {lat, lng, accuracy, source: 'gps'|'locality'|'pin', label}
    fetchedAt: null,       // origin used for the last API call
    radius: Number.isFinite(savedRadius) && localStorage.getItem("radius") !== null
      ? Math.min(MAX_RADIUS, Math.max(0, savedRadius)) : DEFAULT_RADIUS,  // set by the distance slider
    toilets: [],
    filters: { city: null, openNow: false, fee: null, minRating: null, access: null, gender: null,
               wheelchair: false, changing_table: false, drinking_water: false, shower: false },
    view: "list",
    watchId: null,
    pinMode: false,
    rating: { toilet: null, stars: 0, fee: null, amount: null, openedAt: 0 },
  };

  // Same-origin by default (Netlify proxies /api/* to the API). Set window.TTF_API_BASE in
  // config.js only if you call the API host directly (then set CORS_ORIGINS on the API).
  const API = String(window.TTF_API_BASE || "").replace(/\/$/, "");
  const api = (path) => new URL(API + path, location.origin);

  const $ = (sel) => document.querySelector(sel);
  const el = {
    originLabel: $("#originLabel"), status: $("#statusBanner"), demo: $("#demoBanner"),
    list: $("#toiletList"), skeleton: $("#skeleton"), empty: $("#emptyState"),
    listView: $("#listView"), mapView: $("#mapView"), pinHint: $("#pinHint"),
    tabList: $("#tabList"), tabMap: $("#tabMap"),
    fallback: $("#fallbackSheet"), fbReason: $("#fbReason"), locality: $("#localitySelect"),
    rate: $("#rateSheet"), rateForm: $("#rateForm"), rateName: $("#rateName"), starText: $("#starText"),
    amountRow: $("#amountRow"), amtOther: $("#amtOther"), comment: $("#comment"), hp: $("#hpWebsite"),
    rateError: $("#rateError"), submit: $("#btnSubmit"), toast: $("#toast"), chipRating: $("#chipRating"),
    chipClear: $("#chipClear"),
  };

  // ---------------------------------------------------------------- helpers
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function haversine(a, b) {
    const R = 6371008.8, rad = Math.PI / 180;
    const dLat = (b.lat - a.lat) * rad, dLng = (b.lng - a.lng) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
  }

  function fmtDistance(m) {
    return m < 995 ? `${Math.round(m / 10) * 10} m away` : `${(m / 1000).toFixed(1)} km away`;
  }

  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

  function directionsLinks(t) {
    // Only pass an origin when we truly know where the device is; otherwise let
    // the maps app use its own live location.
    const o = state.origin && state.origin.source === "gps" ? state.origin : null;
    const dest = `${t.lat},${t.lng}`;
    const g = new URL("https://www.google.com/maps/dir/");
    g.searchParams.set("api", "1");
    if (o) g.searchParams.set("origin", `${o.lat},${o.lng}`);
    g.searchParams.set("destination", dest);
    g.searchParams.set("travelmode", "walking");
    const a = new URL("https://maps.apple.com/");
    if (o) a.searchParams.set("saddr", `${o.lat},${o.lng}`);
    a.searchParams.set("daddr", dest);
    a.searchParams.set("dirflg", "w");
    return isIOS ? { primary: a.href, primaryLabel: "Apple Maps", alt: g.href, altLabel: "Google Maps" }
                 : { primary: g.href, primaryLabel: "Google Maps", alt: null, altLabel: null };
  }

  function showStatus(html, kind = "") {
    el.status.className = "banner" + (kind ? " banner-" + kind : "");
    el.status.innerHTML = html;
    el.status.hidden = !html;
  }

  let toastTimer;
  function toast(msg) {
    el.toast.textContent = msg;
    el.toast.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (el.toast.hidden = true), 3500);
  }

  // ---------------------------------------------- opening_hours ("Open now")
  // Same rules as app/hours.py. Evaluated in IST whatever the device timezone.
  const DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];
  const DAY_RE = /^(Mo|Tu|We|Th|Fr|Sa|Su)(-(Mo|Tu|We|Th|Fr|Sa|Su))?$/;
  const TIME_RE = /^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})\+?$/;
  function parseHours(oh) {
    oh = (oh || "").trim();
    if (!oh) return null;
    if (oh === "24/7") return Object.fromEntries(DAYS.map((_, i) => [i, [[0, 1440]]]));
    const week = {};
    for (const rule of oh.split(";").map((r) => r.trim()).filter(Boolean)) {
      const sp = rule.indexOf(" ");
      const head = sp < 0 ? rule : rule.slice(0, sp);
      let days, rest;
      if (DAY_RE.test(head.split(",")[0])) {
        days = new Set();
        for (const part of head.split(",")) {
          const m = part.trim().match(DAY_RE);
          if (!m) return null;
          let i = DAYS.indexOf(m[1]); const b = m[3] ? DAYS.indexOf(m[3]) : i;
          for (;;) { days.add(i); if (i === b) break; i = (i + 1) % 7; }
        }
        rest = sp < 0 ? "00:00-24:00" : rule.slice(sp + 1).trim();
      } else { days = new Set([0, 1, 2, 3, 4, 5, 6]); rest = rule; }
      let ranges = [];
      if (rest !== "off" && rest !== "closed") {
        for (const part of rest.split(",")) {
          const m = part.trim().match(TIME_RE);
          if (!m) return null;
          const start = +m[1] * 60 + +m[2];
          let end = +m[3] * 60 + +m[4];
          if (+m[2] > 59 || +m[4] > 59 || start >= 1440) return null;
          if (end > 1440) { end -= 1440; if (end > start) return null; } // 22:00-26:00 = 22:00-02:00
          ranges.push([start, end]);
        }
      }
      for (const d of days) week[d] = ranges;
    }
    return Object.keys(week).length ? week : null;
  }
  function isOpenNow(oh) {
    const week = parseHours(oh);
    if (!week) return null;
    const ist = new Date(Date.now() + (330 + new Date().getTimezoneOffset()) * 60000);
    const d = (ist.getDay() + 6) % 7, t = ist.getHours() * 60 + ist.getMinutes();
    for (const [s, e] of week[d] || []) if (e > s ? s <= t && t < e : t >= s) return true;
    for (const [s, e] of week[(d + 6) % 7] || []) if (e <= s && t < e) return true;
    return false;
  }

  // --------------------------------------------------------------- location
  function locate({ quiet = false } = {}) {
    hideSheet(el.fallback);
    if (!window.isSecureContext) {
      return fallback("Location needs a secure (HTTPS) connection, so it is turned off on this page. Pick your area instead.");
    }
    if (!("geolocation" in navigator)) {
      return fallback("This browser can't share your location. Pick your area or drop a pin.");
    }
    if (!quiet) { el.originLabel.textContent = "Getting your location…"; showStatus("📡 Finding toilets near you…"); }
    if (!state.toilets.length) el.skeleton.hidden = false;

    // Some browsers never call back if the permission prompt is ignored.
    const slow = setTimeout(() => {
      if (!state.origin) showStatus('Still waiting for GPS… <button type="button" id="btnChooseArea">Choose area instead</button>');
      const b = $("#btnChooseArea"); if (b) b.onclick = () => fallback("");
    }, 8000);

    const ok = (pos) => {
      clearTimeout(slow);
      setOrigin({ lat: pos.coords.latitude, lng: pos.coords.longitude, accuracy: pos.coords.accuracy,
                  source: "gps", label: "Near you" });
      startWatch();
    };
    navigator.geolocation.getCurrentPosition(ok, (err) => {
      if (err.code === err.TIMEOUT || err.code === err.POSITION_UNAVAILABLE) {
        // Retry once with network/Wi-Fi positioning, which works indoors.
        navigator.geolocation.getCurrentPosition(ok, (err2) => { clearTimeout(slow); onGeoError(err2); }, GPS_OPTS_LOW);
      } else { clearTimeout(slow); onGeoError(err); }
    }, GPS_OPTS);
  }

  function onGeoError(err) {
    const msgs = {
      1: "Location permission is off. Pick your area or drop a pin. (To allow it later: tap the lock/ⓘ icon in the address bar → Location → Allow.)",
      2: "We couldn't get a GPS fix. Pick your area or drop a pin.",
      3: "GPS is taking too long. Pick your area or drop a pin.",
    };
    fallback(msgs[err.code] || "We couldn't get your location.");
  }

  function startWatch() {
    if (state.watchId != null || !navigator.geolocation) return;
    state.watchId = navigator.geolocation.watchPosition((pos) => {
      if (state.origin && state.origin.source !== "gps") return; // user chose a manual location
      const o = { lat: pos.coords.latitude, lng: pos.coords.longitude, accuracy: pos.coords.accuracy, source: "gps", label: "Near you" };
      state.origin = o;
      if (!state.fetchedAt || haversine(o, state.fetchedAt) > REFETCH_AFTER_M) fetchNearby();
      else render(); // live distances re-sort without a network call
      updateMeMarker();
    }, () => {}, { enableHighAccuracy: true, maximumAge: 10000 });
  }

  function stopWatch() {
    if (state.watchId != null) navigator.geolocation.clearWatch(state.watchId);
    state.watchId = null;
  }

  function setOrigin(o) {
    state.origin = o;
    if (o.source !== "gps") stopWatch();
    const acc = o.accuracy ? ` (±${Math.round(o.accuracy)} m)` : "";
    el.originLabel.textContent = o.source === "gps" ? `Near you${acc}` : `Near ${o.label}`;
    updateMeMarker(true);
    fetchNearby();
  }

  function fallback(reason) {
    showStatus("");
    el.skeleton.hidden = true;
    el.fbReason.textContent = reason;
    el.fbReason.hidden = !reason;
    el.originLabel.textContent = "Location not set";
    showSheet(el.fallback);
    if (!state.toilets.length) {
      el.empty.innerHTML = `<p>Choose where you are to see nearby toilets.</p>
        <button class="btn btn-secondary" id="btnOpenFallback">Choose area</button>`;
      el.empty.hidden = false;
      $("#btnOpenFallback").onclick = () => showSheet(el.fallback);
    }
  }

  // ------------------------------------------------------------------- data
  // The API returns at most API_LIMIT toilets. When there are more than that nearby, filters
  // are sent to the server too, so a rare feature is looked for in the whole radius.
  const API_LIMIT = 300;
  let fetchSeq = 0;
  function serverFilters() {
    const f = state.filters, q = {};
    if (f.city) q.city = f.city;
    if (f.openNow) q.open_now = true;
    if (f.fee) q.fee = f.fee;
    if (f.minRating) q.min_rating = f.minRating;
    if (f.access) q.access = f.access;
    if (f.gender) q.gender = f.gender;
    for (const k of ["wheelchair", "changing_table", "drinking_water", "shower"]) if (f[k]) q[k] = true;
    return q;
  }
  function filtersChanged() {
    syncChips();
    render();  // instant, from the toilets already loaded
    if (state.capped || state.serverFiltered) fetchNearby();
  }
  async function fetchNearby() {
    if (!state.origin) return;
    const o = state.origin;
    state.fetchedAt = { lat: o.lat, lng: o.lng };
    showStatus(state.toilets.length ? "" : "🔎 Searching nearby…");
    const req = ++fetchSeq;
    if (state.radius <= 0) { state.toilets = []; showStatus(""); el.skeleton.hidden = true; return render(); }
    try {
      const u = api("/api/toilets/nearby");
      // Ask a little wider than the slider so walking a few metres doesn't drop edge results.
      u.search = new URLSearchParams({ lat: o.lat, lng: o.lng, radius_meters: Math.min(20000, state.radius + 300),
                                       limit: API_LIMIT, ...serverFilters() });
      const filtered = activeFilterCount() > 0;
      const res = await fetch(u);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (req !== fetchSeq) return; // a newer search (e.g. slider moved) already started
      state.toilets = data.results;
      state.capped = data.count >= API_LIMIT && data.total_in_radius > data.count;
      state.serverFiltered = filtered;
      showStatus("");
    } catch (e) {
      if (req !== fetchSeq) return;
      showStatus(navigator.onLine ? "Couldn't load toilets. Pull to refresh or try again." : "You're offline. Showing the last results.", "warn");
    }
    el.skeleton.hidden = true;
    render();
  }

  function applyFilters(list) {
    const f = state.filters;
    return list.filter((t) => {
      if (t._dist > state.radius) return false;   // distance slider
      if (f.city && t.city !== f.city) return false;
      if (f.openNow && t._open !== true) return false;
      if (f.fee && t.fee.status !== f.fee) return false;
      if (f.minRating && (t.cleanliness.score || 0) < f.minRating) return false;
      if (f.access === "public" && !["public", "permissive"].includes(t.access)) return false;
      if (f.access === "customers" && t.access !== "customers") return false;
      if (f.gender === "women" && !(t.is_pink || t.female === true || t.unisex === true)) return false;
      if (f.gender === "men" && !(t.male === true || t.unisex === true)) return false;
      if (f.gender === "unisex" && t.unisex !== true) return false;
      if (f.wheelchair && !["yes", "limited"].includes(t.wheelchair)) return false;
      if (f.changing_table && t.changing_table !== true) return false;
      if (f.drinking_water && t.drinking_water !== true) return false;
      if (f.shower && t.shower !== true) return false;
      return true;
    });
  }

  // ----------------------------------------------------------------- render
  function feeBadge(t) {
    const s = t.fee.status;
    if (s === "free") return `<span class="badge free">Free</span>`;
    if (s === "paid") return `<span class="badge paid">Paid${t.fee.amount_inr != null ? " · ₹" + Number(t.fee.amount_inr) : ""}</span>`;
    if (s === "disputed") return `<span class="badge" title="Reports disagree">Free/Paid? (reports differ)</span>`;
    return `<span class="badge">Fee unknown</span>`;
  }

  function ago(iso) {
    if (!iso) return null;
    const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
    if (!Number.isFinite(days)) return null;
    if (days < 1) return "today";
    if (days === 1) return "yesterday";
    if (days < 30) return `${days} days ago`;
    if (days < 365) return `${Math.round(days / 30)} month${Math.round(days / 30) === 1 ? "" : "s"} ago`;
    return `${Math.round(days / 365)} year${Math.round(days / 365) === 1 ? "" : "s"} ago`;
  }

  function reportedHtml(t) {
    const r = ago(t.cleanliness.last_review_at), f = ago(t.fee.last_report_at);
    const bits = [];
    if (r) bits.push(`Last rated ${r}`);
    if (f) bits.push(`fee reported ${f}`);
    return bits.length ? `<p class="reported">${bits.join(" · ").replace(/^./, (c) => c.toUpperCase())}</p>` : "";
  }

  function ratingHtml(t) {
    const c = t.cleanliness;
    if (c.score == null) return `<span class="rating"><span class="n">No ratings yet</span></span>`;
    return `<span class="rating"><span class="s">★</span> ${c.score.toFixed(1)}/5 <span class="n">(${c.review_count} review${c.review_count === 1 ? "" : "s"})</span></span>`;
  }

  function iconsHtml(t) {
    const i = [];
    if (t.is_pink) i.push(`<span class="badge pink">Pink toilet</span>`);
    if (t.female) i.push(`<span title="Women">♀ Women</span>`);
    if (t.male) i.push(`<span title="Men">♂ Men</span>`);
    if (t.unisex) i.push(`<span title="Unisex">⚥ Unisex</span>`);
    if (t.wheelchair === "yes") i.push(`<span title="Wheelchair accessible">♿ Accessible</span>`);
    if (t.wheelchair === "limited") i.push(`<span title="Partly wheelchair accessible">♿ Partly</span>`);
    if (t.changing_table) i.push(`<span title="Baby changing table">🚼 Changing</span>`);
    if (t.drinking_water) i.push(`<span title="Drinking water">🚰 Water</span>`);
    if (t.shower) i.push(`<span title="Shower">🚿 Shower</span>`);
    return i.length ? `<div class="icons">${i.join("")}</div>` : "";
  }

  function statusBadges(t) {
    const b = [];
    if (t._open === true) b.push(`<span class="badge open">${t.is_24x7 ? "Open 24×7" : "Open now"}</span>`);
    else if (t._open === false) b.push(`<span class="badge closed">Closed now</span>`);
    if (t.access === "customers") b.push(`<span class="badge">Customers only</span>`);
    if (t.coord_status === "placeholder") b.push(`<span class="badge approx" title="Pin not yet verified on site">Approx. location</span>`);
    if (t.source === "demo") b.push(`<span class="badge demo">DEMO</span>`);
    return b.join("");
  }

  function cardHtml(t) {
    const d = directionsLinks(t);
    const sub = [(t.locality || "").replace(/ \((Mumbai|Thane)\)$/, ""), t.operator, t.details].filter(Boolean).map(esc).join(" · ");
    return `<li class="card" data-id="${t.id}">
      <div class="top">
        <div><h3>${esc(t.name)}</h3>${sub ? `<p class="sub">${sub}</p>` : ""}</div>
        <div class="dist">${fmtDistance(t._dist)}</div>
      </div>
      <div class="meta"><span class="badge city">${esc(t.city || "")}</span> ${ratingHtml(t)} ${feeBadge(t)} ${statusBadges(t)}</div>
      ${reportedHtml(t)}
      ${iconsHtml(t)}
      <div class="actions">
        <a class="btn btn-primary" href="${d.primary}" target="_blank" rel="noopener">➜ Directions</a>
        <button class="btn btn-secondary" data-rate="${t.id}">Rate / Fee</button>
      </div>
      ${d.alt ? `<a class="alt-link" href="${d.alt}" target="_blank" rel="noopener">Open in ${d.altLabel}</a>` : ""}
    </li>`;
  }

  function render() {
    const o = state.origin;
    for (const t of state.toilets) {
      t._dist = o ? haversine(o, t) : t.distance_m;   // live distance from the device
      t._open = isOpenNow(t.opening_hours);
    }
    state.toilets.sort((a, b) => a._dist - b._dist);
    const shown = applyFilters(state.toilets);
    el.list.innerHTML = shown.map(cardHtml).join("") +
      (state.capped && shown.length ? `<li class="muted small cap-note">Showing the nearest ${shown.length}. Reduce the distance or add filters to narrow it down.</li>` : "");
    const active = activeFilterCount();
    el.empty.hidden = shown.length > 0 || !o;
    if (!shown.length && o) {
      el.empty.innerHTML = state.toilets.length || (active && state.radius > 0)
        ? `<p>No toilets match ${active > 1 ? "these filters" : "this filter"} nearby.</p><button class="btn btn-secondary" id="btnClear2">Clear filters</button>`
        : state.radius <= 0
          ? `<p>Distance is set to 0 m. Slide it up to see toilets.</p>`
          : `<p>No toilets found within ${fmtRadius(state.radius)}.</p><p class="small">Slide the distance up to search further.</p>`;
      const b = $("#btnClear2"); if (b) b.onclick = clearFilters;
    }
    renderMarkers(shown);
  }

  // -------------------------------------------------------------------- map
  let map, markersLayer, meMarker, meCircle, searchCircle;
  function ensureMap() {
    if (map) return;
    const c = state.origin || DEFAULT_CENTER;
    map = L.map("map", { zoomControl: true }).setView([c.lat, c.lng], 15);
    L.tileLayer(state.config?.tile_url || "https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: state.config?.tile_attribution || "&copy; OpenStreetMap contributors",
    }).addTo(map);
    markersLayer = L.layerGroup().addTo(map);
    map.on("click", (e) => {
      if (!state.pinMode) return;
      state.pinMode = false;
      el.pinHint.hidden = true;
      setOrigin({ lat: e.latlng.lat, lng: e.latlng.lng, source: "pin", label: "your pin" });
    });
    map.on("popupopen", (e) => {
      const b = e.popup.getElement().querySelector("[data-rate]");
      if (b) b.onclick = () => openRate(+b.dataset.rate);
    });
    updateMeMarker(true);
    renderMarkers(applyFilters(state.toilets));
  }

  function updateMeMarker(recenter = false) {
    if (!map || !state.origin) return;
    const o = state.origin, ll = [o.lat, o.lng];
    if (!meMarker) {
      meMarker = L.marker(ll, { icon: L.divIcon({ className: "", html: '<div class="me-dot"></div>', iconSize: [18, 18] }),
                                draggable: true, zIndexOffset: 1000, title: "You" }).addTo(map);
      meMarker.on("dragend", () => {
        const p = meMarker.getLatLng();
        setOrigin({ lat: p.lat, lng: p.lng, source: "pin", label: "your pin" });
      });
      meCircle = L.circle(ll, { radius: o.accuracy || 0, weight: 1, color: "#2563eb", fillOpacity: 0.08 }).addTo(map);
    }
    meMarker.setLatLng(ll);
    meCircle.setLatLng(ll).setRadius(o.accuracy || 0);
    if (recenter) map.setView(ll, Math.max(map.getZoom(), 15));
  }

  function renderMarkers(list) {
    if (!map) return;
    markersLayer.clearLayers();
    if (state.origin) {  // outline of the distance-slider area
      const ll = [state.origin.lat, state.origin.lng];
      if (!searchCircle) searchCircle = L.circle(ll, { radius: state.radius, weight: 1.5, color: "#0f766e", dashArray: "6 6", fill: false, interactive: false }).addTo(map);
      searchCircle.setLatLng(ll).setRadius(state.radius);
    }
    const colors = { free: "#15803d", paid: "#b45309", disputed: "#6b7280", unknown: "#6b7280" };
    for (const t of list) {
      const d = directionsLinks(t);
      L.circleMarker([t.lat, t.lng], {
        radius: t.is_pink ? 10 : 9, color: t.is_pink ? "#be185d" : "#fff", weight: 2,
        fillColor: colors[t.fee.status], fillOpacity: 0.95, dashArray: t.coord_status === "placeholder" ? "3" : null,
      }).bindPopup(`<strong>${esc(t.name)}</strong><br>${fmtDistance(t._dist)}<br>
          <div class="meta"><span class="badge city">${esc(t.city || "")}</span> ${ratingHtml(t)} ${feeBadge(t)} ${statusBadges(t)}</div>${reportedHtml(t)}${iconsHtml(t)}
          <div class="actions"><a class="btn btn-primary" href="${d.primary}" target="_blank" rel="noopener">Directions</a>
          <button class="btn btn-secondary" data-rate="${t.id}">Rate</button></div>`).addTo(markersLayer);
    }
  }

  function setView(v) {
    state.view = v;
    el.listView.hidden = v !== "list";
    el.mapView.hidden = v !== "map";
    el.tabList.setAttribute("aria-selected", v === "list");
    el.tabMap.setAttribute("aria-selected", v === "map");
    document.querySelector(".disclaimer").hidden = v === "map";
    if (v === "map") { ensureMap(); setTimeout(() => map.invalidateSize(), 50); }
  }

  // --------------------------------------------------------- distance slider
  const fmtRadius = (m) => (m < 1000 ? `${m} m` : `${(m / 1000).toFixed(m % 1000 ? 1 : 0)} km`);
  const slider = $("#radiusSlider"), radiusOut = $("#radiusValue");
  function syncSlider() {
    slider.value = state.radius;
    radiusOut.textContent = fmtRadius(state.radius);
    slider.style.setProperty("--pct", `${(state.radius / MAX_RADIUS) * 100}%`);
    slider.setAttribute("aria-valuetext", `within ${fmtRadius(state.radius)}`);
  }
  let radiusTimer;
  slider.addEventListener("input", () => {
    state.radius = Number(slider.value);
    localStorage.setItem("radius", state.radius);
    syncSlider();
    render();                       // instant: hide toilets beyond the new distance
    clearTimeout(radiusTimer);      // then fetch once the thumb stops moving
    radiusTimer = setTimeout(fetchNearby, 350);
  });
  syncSlider();

  // ---------------------------------------------------------------- filters
  function activeFilterCount() {
    return Object.values(state.filters).filter((v) => v !== null && v !== false).length;
  }
  function syncChips() {
    document.querySelectorAll(".chip[data-filter]").forEach((c) => {
      const k = c.dataset.filter, v = state.filters[k];
      const on = c.dataset.value ? v === c.dataset.value : k === "minRating" ? v != null : !!v;
      c.setAttribute("aria-pressed", on);
    });
    el.chipRating.textContent = state.filters.minRating === 4 ? "★ 4+" : "★ 3+";
    el.chipClear.hidden = activeFilterCount() === 0;
  }
  function clearFilters() {
    for (const k of Object.keys(state.filters)) state.filters[k] = typeof state.filters[k] === "boolean" ? false : null;
    filtersChanged();
  }
  document.querySelector(".chips").addEventListener("click", (e) => {
    const c = e.target.closest(".chip");
    if (!c) return;
    if (c === el.chipClear) return clearFilters();
    const k = c.dataset.filter, val = c.dataset.value;
    if (k === "minRating") state.filters.minRating = state.filters.minRating == null ? 3 : state.filters.minRating === 3 ? 4 : null;
    else if (val) state.filters[k] = state.filters[k] === val ? null : val;
    else state.filters[k] = !state.filters[k];
    filtersChanged();
  });

  // ----------------------------------------------------------------- sheets
  function showSheet(s) { s.hidden = false; const f = s.querySelector("select, button, textarea"); if (f) f.focus(); }
  function hideSheet(s) { s.hidden = true; }
  [el.fallback, el.rate].forEach((s) => s.addEventListener("click", (e) => {
    if (e.target === s || e.target.closest("[data-close]")) hideSheet(s);
  }));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") { hideSheet(el.rate); if (state.origin) hideSheet(el.fallback); } });

  // ------------------------------------------------------------ rate & fee
  const STAR_TEXT = ["", "Very dirty", "Dirty", "Okay", "Clean", "Spotless"];
  const rateKey = (id) => `rated:${id}`;

  function openRate(id) {
    const t = state.toilets.find((x) => x.id === id);
    if (!t) return;
    const last = +localStorage.getItem(rateKey(id) ) || 0;
    if (Date.now() - last < 24 * 3600 * 1000) return toast("You already rated this toilet today. Thank you!");
    Object.assign(state.rating, { toilet: t, stars: 0, fee: null, amount: null, openedAt: performance.now() });
    el.rateForm.reset();
    el.rateName.textContent = `${t.name} · ${fmtDistance(t._dist)}`;
    el.rateError.hidden = true;
    syncRateForm();
    showSheet(el.rate);
  }

  function syncRateForm() {
    const r = state.rating;
    el.rate.querySelectorAll("[data-star]").forEach((b) => {
      b.classList.toggle("on", +b.dataset.star <= r.stars);
      b.setAttribute("aria-pressed", +b.dataset.star === r.stars);
    });
    el.starText.textContent = r.stars ? STAR_TEXT[r.stars] : "Tap a star";
    el.rate.querySelectorAll("[data-fee]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.fee === r.fee));
    el.amountRow.hidden = r.fee !== "paid";
    el.rate.querySelectorAll("[data-amt]").forEach((b) => b.setAttribute("aria-pressed", +b.dataset.amt === r.amount));
    el.submit.disabled = !r.stars && !r.fee;
  }

  el.rate.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const r = state.rating;
    if (b.dataset.star) r.stars = +b.dataset.star;
    else if (b.dataset.fee) { r.fee = r.fee === b.dataset.fee ? null : b.dataset.fee; if (r.fee !== "paid") r.amount = null; }
    else if (b.dataset.amt) { r.amount = +b.dataset.amt; el.amtOther.value = ""; }
    else return;
    syncRateForm();
  });
  el.amtOther.addEventListener("input", () => {
    const v = parseFloat(el.amtOther.value);
    state.rating.amount = Number.isFinite(v) ? v : null;
    syncRateForm();
  });

  el.rateForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = state.rating, t = r.toilet;
    if (!t || (!r.stars && !r.fee)) return;
    const body = {
      rating: r.stars || null,
      comment: r.stars ? el.comment.value.trim() || null : null,
      fee_status: r.fee,
      fee_amount_inr: r.fee === "paid" ? r.amount : null,
      form_elapsed_ms: Math.round(performance.now() - r.openedAt),
      website: el.hp.value,
    };
    if (state.origin?.source === "gps") { body.reporter_lat = state.origin.lat; body.reporter_lng = state.origin.lng; }
    el.submit.disabled = true;
    el.submit.textContent = "Sending…";
    try {
      const res = await fetch(api(`/api/toilets/${t.id}/reports`), {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const d = data.detail;
        throw new Error(Array.isArray(d) ? d.map((x) => x.msg).join(", ") : d || `Error ${res.status}`);
      }
      localStorage.setItem(rateKey(t.id), Date.now());
      if (data.toilet) Object.assign(t, data.toilet);
      hideSheet(el.rate);
      render();
      toast(data.counted_as_nearby === false && body.reporter_lat ? "Thanks! (Counted at half weight: you seem far from this toilet.)" : "Thanks! Your update helps everyone.");
    } catch (err) {
      el.rateError.textContent = err.message;
      el.rateError.hidden = false;
    } finally {
      el.submit.textContent = "Submit";
      syncRateForm();
    }
  });

  el.list.addEventListener("click", (e) => {
    const b = e.target.closest("[data-rate]");
    if (b) openRate(+b.dataset.rate);
  });

  // --------------------------------------------------------------- wiring
  $("#btnLocate").onclick = () => { stopWatch(); state.origin = null; locate(); };
  $("#btnRetryGps").onclick = () => locate();
  el.locality.onchange = () => {
    const l = state.config?.localities?.[+el.locality.value];
    if (!l) return;
    hideSheet(el.fallback);
    setOrigin({ lat: l.lat, lng: l.lng, source: "locality", label: l.name });
  };
  $("#btnPin").onclick = () => {
    hideSheet(el.fallback);
    setView("map");
    state.pinMode = true;
    el.pinHint.hidden = false;
    if (!state.origin) map.setView([DEFAULT_CENTER.lat, DEFAULT_CENTER.lng], 11);
  };
  el.tabList.onclick = () => setView("list");
  el.tabMap.onclick = () => setView("map");
  window.addEventListener("online", () => state.origin && fetchNearby());

  async function init() {
    try {
      state.config = await (await fetch(api("/api/config"))).json();
      // Text is only inserted when the server really has demo rows, so it never shows on real data.
      if (state.config.demo_data) {
        el.demo.textContent = "Demo data: these toilets are made up for testing. Do not rely on them.";
        el.demo.hidden = false;
      }
      const groups = {};
      state.config.localities.forEach((l, i) => {
        const city = l.city || "Other";
        if (!groups[city]) { groups[city] = document.createElement("optgroup"); groups[city].label = city; el.locality.appendChild(groups[city]); }
        groups[city].appendChild(new Option(l.name, i));
      });
    } catch { /* offline: keep defaults */ }
    if ("serviceWorker" in navigator) {
      // When a new version takes over (after a deploy), reload once so the new files show.
      const hadController = !!navigator.serviceWorker.controller;
      let reloaded = false;
      navigator.serviceWorker.addEventListener("controllerchange", () => {
        if (hadController && !reloaded) { reloaded = true; location.reload(); }
      });
      navigator.serviceWorker.register("/sw.js", { updateViaCache: "none" }).then((r) => r.update()).catch(() => {});
    }
    syncChips();
    locate(); // asks for permission straight away (spec); falls back gracefully
  }
  init();
})();
