"use strict";
(() => {
  const RADII = [1, 2, 5, 10, 15, 25];
  const STATUS = ["dry", "damp", "wet", "puddles", "frozen", "indoor"];
  const COST = { free: "Free", paid: "Paid", private: "Private" };
  const costBadge = (c) => `<span class="cost c-${c.cost}${c.cost_inferred ? " guess" : ""}" title="${esc(c.cost_why)}">${COST[c.cost]}${c.cost_inferred ? "?" : ""}</span>`;
  const LABEL = { dry: "Dry", damp: "Damp", wet: "Wet", puddles: "Puddles", frozen: "Icy", indoor: "Indoor" };
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = { zip: "", place: null, radius: 5, data: null, filter: "all", sort: "dry", step: "zip" };
  let map, markers = {}, pollTimer = null, reqSeq = 0;

  // ---------------------------------------------------------------- routing (hash = shareable)
  function readHash() {
    const p = new URLSearchParams(location.hash.slice(1));
    return { zip: p.get("zip") || "", r: parseFloat(p.get("r")) || null, court: p.get("court") };
  }
  function writeHash(extra = {}) {
    const p = new URLSearchParams();
    if (state.zip) p.set("zip", state.zip);
    if (state.step === "courts") p.set("r", state.radius);
    if (extra.court) p.set("court", extra.court);
    const h = "#" + p.toString();
    if (location.hash !== h) history.replaceState(null, "", h === "#" ? location.pathname : h);
  }

  function show(step) {
    state.step = step;
    for (const s of ["zip", "radius", "courts"]) $("#step-" + s).hidden = s !== step;
    document.querySelectorAll(".crumb").forEach((b) => {
      const s = b.dataset.step;
      b.classList.toggle("on", s === step);
      b.disabled = (s === "radius" && !state.place) || (s === "courts" && !state.data);
    });
    if (step === "zip") $("#zip").focus();
    if (step === "courts" && map) setTimeout(() => map.invalidateSize(), 50);
    writeHash();
  }

  // ---------------------------------------------------------------- API
  async function api(path) {
    const r = await fetch(path);
    let j;
    try { j = await r.json(); } catch { throw new Error("Server error (" + r.status + ")"); }
    if (!r.ok) throw new Error(j.error || "Request failed");
    return j;
  }

  // ---------------------------------------------------------------- step 1: zip
  $("#zip").addEventListener("input", (e) => { e.target.value = e.target.value.replace(/\D/g, "").slice(0, 5); });
  $("#zip-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const z = $("#zip").value.trim();
    const msg = $("#zip-msg");
    if (!/^\d{5}$/.test(z)) { msg.textContent = "Enter a 5-digit US ZIP code."; msg.className = "hint err"; return; }
    msg.textContent = "Looking up " + z + "…"; msg.className = "hint";
    try {
      state.place = await api("/api/geocode?zip=" + z);
      state.zip = z; state.data = null;
      msg.textContent = "";
      $("#radius-place").textContent = "Courts around " + state.place.place + " (" + z + ").";
      show("radius");
    } catch (err) { msg.textContent = err.message; msg.className = "hint err"; }
  });

  // ---------------------------------------------------------------- step 2: radius
  function renderRadius() {
    $("#radius-chips").innerHTML = RADII.map((r) =>
      `<button class="chip" role="radio" aria-checked="${r === state.radius}" data-r="${r}">${r} mi</button>`).join("");
  }
  $("#radius-chips").addEventListener("click", (e) => {
    const b = e.target.closest("[data-r]"); if (!b) return;
    state.radius = +b.dataset.r; renderRadius();
  });
  $("#radius-go").addEventListener("click", () => loadCourts());

  // ---------------------------------------------------------------- step 3: courts
  async function loadCourts(opts = {}) {
    const seq = ++reqSeq;
    clearTimeout(pollTimer);
    if (!opts.silent) {
      for (const s of ["zip", "radius", "courts"]) $("#step-" + s).hidden = true;
      $("#loading").hidden = false;
      const msgs = ["Finding tennis courts in OpenStreetMap…", "Pulling 3 days of rain and the forecast…",
                    "Working out sun and shade…", "Running the drying model…"];
      let i = 0; $("#loading-msg").textContent = msgs[0];
      const t = setInterval(() => { if (seq !== reqSeq || $("#loading").hidden) return clearInterval(t); $("#loading-msg").textContent = msgs[Math.min(++i, msgs.length - 1)]; }, 3500);
    }
    try {
      const d = await api(`/api/courts?zip=${state.zip}&radius=${state.radius}`);
      if (seq !== reqSeq) return;
      state.data = d;
      $("#loading").hidden = true;
      show("courts");
      renderCourts();
      if (opts.court) openDetail(opts.court);
      if (d.topo_pending > 0 && (opts.polls || 0) < 15) {
        pollTimer = setTimeout(() => loadCourts({ silent: true, polls: (opts.polls || 0) + 1 }), 4000);
      }
    } catch (err) {
      if (seq !== reqSeq) return;
      $("#loading").hidden = true;
      if (opts.silent) return;
      show("radius");
      $("#radius-place").innerHTML = `<span class="hint err">${esc(err.message)}</span>`;
    }
  }

  const FILTERS = [["all", "All"], ["dry", "Dry now"], ["playable", "Dry or damp"], ["free", "Free"], ["paid", "Paid"], ["private", "Private"], ["hard", "Hard"], ["clay", "Clay"], ["lit", "Lights"]];
  function passes(c) {
    switch (state.filter) {
      case "dry": return c.status === "dry" || c.status === "indoor";
      case "playable": return ["dry", "damp", "indoor"].includes(c.status);
      case "hard": return c.surface === "hard";
      case "clay": return c.surface === "clay";
      case "lit": return c.lit;
      case "free": case "paid": case "private": return c.cost === state.filter;
      default: return true;
    }
  }

  function fmtTime(t, off, withDay) {
    const d = new Date((t + off) * 1000);
    let h = d.getUTCHours(); const ap = h < 12 ? "AM" : "PM"; h = h % 12 || 12;
    const s = h + " " + ap;
    if (!withDay) return s;
    const now = new Date((Date.now() / 1000 + off) * 1000);
    const dd = Math.round((Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) -
                           Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())) / 864e5);
    const day = dd === 0 ? "today" : dd === 1 ? "tomorrow" : dd === -1 ? "yesterday" :
      ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][d.getUTCDay()];
    return s + " " + day;
  }
  function ago(t) {
    const h = (Date.now() / 1000 - t) / 3600;
    if (h < 1) return "under an hour ago";
    if (h < 36) return Math.round(h) + " h ago";
    return Math.round(h / 24) + " days ago";
  }
  function whenLine(c) {
    if (c.status === "indoor") return "Covered court: weather doesn't matter";
    let s = "";
    if (c.status === "dry") s = "Dry now";
    else if (c.dry_at) s = "Dry by about " + fmtTime(c.dry_at, c.utc_offset, true);
    else s = "Not drying in the next 2 days";
    if (c.next_rain) {
      const p = c.next_rain.prob != null ? ` (${c.next_rain.prob}%)` : "";
      s += ` · rain ${fmtTime(c.next_rain.t, c.utc_offset, true)}${p}`;
    }
    return s;
  }

  function puddleLine(c) {
    if (c.covered || !c.puddle_courts || !c.puddle_courts.length) return "";
    const n = c.puddle_courts.length;
    const wet = c.puddle_courts.filter((p) => p.pct >= 1).length;
    const worst = c.puddle_max;
    let s;
    if (!wet) s = n > 1 ? `No puddles on any of the ${n} courts` : "No puddles";
    else {
      s = n > 1 ? `Puddles on ${wet} of ${n} courts, worst ${worst}% of the play area` : `Puddles on ${worst}% of the play area`;
      if (c.puddle_clear_at) s += ` · gone by ~${fmtTime(c.puddle_clear_at, c.utc_offset, true)}`;
    }
    return `<div class="puddle ${wet ? "has" : ""}"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2C6 5.5 4 7.6 4 10a4 4 0 0 0 8 0c0-2.4-2-4.5-4-8z"/></svg>${esc(s)}</div>`;
  }

  function renderCourts() {
    const d = state.data;
    const shown = d.courts.filter(passes).sort((a, b) => state.sort === "near" ? a.dist_mi - b.dist_mi :
      (b.score - a.score) || (a.puddle_max - b.puddle_max) || (a.dist_mi - b.dist_mi));
    const dryN = d.courts.filter((c) => c.status === "dry" || c.status === "indoor").length;
    const totalCourts = d.courts.reduce((n, c) => n + c.n_courts, 0);
    const readyCourts = d.courts.reduce((n, c) => n + (c.covered ? c.n_courts : c.courts_clear || 0), 0);
    $("#summary").innerHTML = `<h1>${dryN} of ${d.courts.length} spots dry</h1>
      <p>${totalCourts} courts at ${d.courts.length} locations within ${d.radius_mi} mi of ${esc(d.place.place)} (${esc(d.place.zip)}) · ${readyCourts} playable without puddles${
        d.topo_pending ? ` · refining terrain for ${d.topo_pending}…` : ""}</p>`;
    $("#filters").innerHTML = FILTERS.map(([k, l]) =>
      `<button class="chip" aria-pressed="${state.filter === k}" data-f="${k}">${l}</button>`).join("");

    $("#list").innerHTML = shown.length ? shown.map((c) => `
      <li class="court c-${c.cost}" data-id="${esc(c.id)}" tabindex="0">
        <div>
          <h3>${esc(c.name)}</h3>
          <div class="sub">${c.dist_mi.toFixed(1)} mi · ${c.n_courts} court${c.n_courts > 1 ? "s" : ""} · ${esc(c.surface_label)}${c.surface_assumed ? "?" : ""}${
            c.parent && c.parent !== c.name ? " · " + esc(c.parent) : ""}</div>
        </div>
        <span class="pill s-${c.status}"><i></i>${LABEL[c.status]}</span>
        <div class="meter s-${c.status}"><b style="width:${Math.max(4, c.score)}%"></b></div>
        <div class="when">${esc(whenLine(c))}</div>
        ${puddleLine(c)}
        <div class="meta">${costBadge(c)}${c.lit ? '<span class="badge">Lights</span>' : ""}${
          ""}${
          c.shade_today != null && c.shade_today > 0.25 ? '<span class="badge">Shaded</span>' : ""}${
          c.topo && c.topo.depression_m > 0.15 ? '<span class="badge">Low spot</span>' : ""}</div>
      </li>`).join("") : `<li class="empty">${d.courts.length ? "No courts match this filter." :
        "No tennis courts in OpenStreetMap within this radius. Try a bigger one."}</li>`;
    renderMap(shown);
  }

  function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
  function renderMap(courts) {
    if (!window.L) return;
    if (!map) {
      map = L.map("map", { scrollWheelZoom: true });
      L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
      }).addTo(map);
      const lg = L.control({ position: "bottomleft" });
      lg.onAdd = () => {
        const d = L.DomUtil.create("div", "map-legend");
        d.innerHTML = ["free", "paid", "private"].map((k) => `<div><i class="ring" style="border-color:var(--${k})"></i>${COST[k]}</div>`).join("") +
          ["dry", "damp", "wet"].map((k) => `<div><i style="background:var(--${k})"></i>${LABEL[k]}</div>`).join("");
        return d;
      };
      lg.addTo(map);
    }
    Object.values(markers).forEach((m) => { m.remove(); m._ring.remove(); }); markers = {};
    const d = state.data;
    const pts = [[d.place.lat, d.place.lon]];
    if (map._radiusCircle) map._radiusCircle.remove();
    map._radiusCircle = L.circle([d.place.lat, d.place.lon], { radius: d.radius_mi * 1609.344, color: cssVar("--brand"), weight: 1, fill: false, dashArray: "4 6", interactive: false }).addTo(map);
    for (const c of courts) {
      const r = 6 + Math.min(c.n_courts, 8);
      const ring = L.circleMarker([c.lat, c.lon], { radius: r + 4, color: cssVar("--" + c.cost), weight: 3.5,
        fill: false, interactive: false });
      const m = L.circleMarker([c.lat, c.lon], { radius: r, color: "#fff", weight: 2,
        fillColor: cssVar("--" + c.status), fillOpacity: 0.95 });
      L.featureGroup([ring, m]).addTo(map);
      m._ring = ring;
      m.bindTooltip(`${esc(c.name)} · ${LABEL[c.status]} · ${COST[c.cost]}${c.cost_inferred ? "?" : ""}`);
      m.on("click", () => openDetail(c.id));
      markers[c.id] = m; pts.push([c.lat, c.lon]);
    }
    if (!map._fitted || map._fittedKey !== d.place.zip + d.radius_mi) {
      map.fitBounds(L.latLngBounds(pts).pad(0.1)); map._fitted = true; map._fittedKey = d.place.zip + d.radius_mi;
    }
  }

  $("#filters").addEventListener("click", (e) => {
    const b = e.target.closest("[data-f]"); if (!b) return;
    state.filter = b.dataset.f; renderCourts();
  });
  $("#sort").addEventListener("change", (e) => { state.sort = e.target.value; renderCourts(); });
  $("#list").addEventListener("click", (e) => { const li = e.target.closest("[data-id]"); if (li) openDetail(li.dataset.id); });
  $("#list").addEventListener("keydown", (e) => { if (e.key === "Enter") { const li = e.target.closest("[data-id]"); if (li) openDetail(li.dataset.id); } });
  $("#list").addEventListener("mouseover", (e) => {
    const li = e.target.closest("[data-id]"); if (!li || !markers[li.dataset.id]) return;
    markers[li.dataset.id].openTooltip();
  });

  // ---------------------------------------------------------------- detail
  function chart(c) {
    const s = c.series, n = s.t.length;
    const W = 700, H = 210, L0 = 38, R0 = 8, T0 = 10, B0 = 26;
    const thr = c.thresholds;
    const maxW = Math.max(thr.wet * 1.3, ...s.w) * 1.05;
    const maxP = Math.max(2, ...s.p);
    const x = (i) => L0 + (i / (n - 1)) * (W - L0 - R0);
    const y = (v) => T0 + (1 - v / maxW) * (H - T0 - B0);
    const bw = (W - L0 - R0) / n;
    let out = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Water on the court over time">`;
    for (const [v, k] of [[thr.dry, "dry"], [thr.damp, "damp"], [thr.wet, "wet"]]) {
      if (v < maxW) out += `<line class="thr" x1="${L0}" x2="${W - R0}" y1="${y(v)}" y2="${y(v)}" stroke="${cssVar("--" + k)}"/><text x="${W - R0 - 2}" y="${y(v) - 3}" text-anchor="end">${k}</text>`;
    }
    s.p.forEach((p, i) => {
      if (p <= 0) return;
      const h = (p / maxP) * (H - T0 - B0) * 0.45;
      out += `<rect class="rain" x="${x(i) - bw / 2}" y="${H - B0 - h}" width="${Math.max(1, bw - 1)}" height="${h}"><title>${p} mm rain</title></rect>`;
    });
    // water line, coloured by status per segment
    for (let i = 1; i < n; i++) {
      const st = STATUS[s.st[i]];
      out += `<line x1="${x(i - 1)}" y1="${y(s.w[i - 1])}" x2="${x(i)}" y2="${y(s.w[i])}" stroke="${cssVar("--" + st)}" stroke-width="2.5" stroke-linecap="round"/>`;
    }
    out += `<line class="now" x1="${x(s.now)}" x2="${x(s.now)}" y1="${T0}" y2="${H - B0}"/><text x="${x(s.now) + 4}" y="${T0 + 10}">now</text>`;
    for (let i = 0; i < n; i++) {
      const t = s.t[i] + c.utc_offset;
      const hr = new Date(t * 1000).getUTCHours();
      if (hr % 12 === 0) {
        out += `<line class="grid" x1="${x(i)}" x2="${x(i)}" y1="${H - B0}" y2="${H - B0 + 4}"/><text x="${x(i)}" y="${H - 8}" text-anchor="middle">${hr === 0 ? ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][new Date(t * 1000).getUTCDay()] : "noon"}</text>`;
      }
    }
    out += `<text x="4" y="${T0 + 8}">mm</text><line class="grid" x1="${L0}" x2="${W - R0}" y1="${H - B0}" y2="${H - B0}"/></svg>`;
    return out;
  }

  function miniChart(c, vals, label) {
    const W = 700, H = 90, L0 = 38, R0 = 8, T0 = 8, B0 = 18, n = vals.length;
    const max = Math.max(5, ...vals);
    const x = (i) => L0 + (i / (n - 1)) * (W - L0 - R0);
    const y = (v) => T0 + (1 - v / max) * (H - T0 - B0);
    let path = vals.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
    let area = path + `L${x(n - 1)},${y(0)}L${x(0)},${y(0)}Z`;
    const s = c.series;
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)}">
      <line class="grid" x1="${L0}" x2="${W - R0}" y1="${y(0)}" y2="${y(0)}"/>
      <line class="thr" x1="${L0}" x2="${W - R0}" y1="${y(1)}" y2="${y(1)}" stroke="${cssVar("--muted")}"/>
      <path d="${area}" fill="${cssVar("--wet")}" opacity=".18"/><path d="${path}" fill="none" stroke="${cssVar("--wet")}" stroke-width="2"/>
      <line class="now" x1="${x(s.now)}" x2="${x(s.now)}" y1="${T0}" y2="${H - B0}"/>
      <text x="4" y="${T0 + 8}">${Math.round(max)}%</text><text x="4" y="${y(0)}">0%</text>
      <text x="${L0 + 4}" y="${H - 4}">${esc(label)}</text></svg>`;
  }

  function courtMap(p, idx, c) {
    const m = p.map, S = 9;
    const W = m.nx * S, H = m.ny * S;
    let cells = "";
    for (let k = 0; k < m.nx * m.ny; k++) {
      if (m.mask[k] !== "1") continue;
      const i = k % m.nx, jj = Math.floor(k / m.nx), code = +m.grid[k];
      const yv = (m.ny - 1 - jj) * S;
      if (code > 0) cells += `<rect x="${i * S}" y="${yv}" width="${S}" height="${S}" rx="2" fill="${code === 9 ? "#1d4ed8" : "#38bdf8"}" opacity="${code === 9 ? 0.95 : Math.min(0.95, 0.45 + code * 0.08)}"/>`;
    }
    // court lines (ITF dimensions) centred on the outline
    const cx = m.ac * S, cy = H - m.bc * S, hl = 11.885 * S, dw = 5.485 * S, sw = 4.115 * S, sv = 6.4 * S;
    const ln = `stroke="${cssVar("--surface")}" stroke-width="1.6" fill="none"`;
    const lines = `<rect x="${cx - hl}" y="${cy - dw}" width="${2 * hl}" height="${2 * dw}" ${ln}/>
      <line x1="${cx - hl}" x2="${cx + hl}" y1="${cy - sw}" y2="${cy - sw}" ${ln}/><line x1="${cx - hl}" x2="${cx + hl}" y1="${cy + sw}" y2="${cy + sw}" ${ln}/>
      <line x1="${cx - sv}" x2="${cx - sv}" y1="${cy - sw}" y2="${cy + sw}" ${ln}/><line x1="${cx + sv}" x2="${cx + sv}" y1="${cy - sw}" y2="${cy + sw}" ${ln}/>
      <line x1="${cx - sv}" x2="${cx + sv}" y1="${cy}" y2="${cy}" ${ln}/><line x1="${cx}" x2="${cx}" y1="${cy - dw - 4}" y2="${cy + dw + 4}" stroke="${cssVar("--ink")}" stroke-width="2"/>`;
    const surf = c.surface === "clay" ? "#b0705a" : c.surface === "grass" ? "#6f8f63" : "#6b7a74";
    return `<figure class="cmap"><svg viewBox="-4 -4 ${W + 8} ${H + 8}" role="img" aria-label="Court ${idx + 1} puddle map">
        <path d="${[...Array(m.nx * m.ny).keys()].filter((k) => m.mask[k] === "1").map((k) => `M${(k % m.nx) * S},${(m.ny - 1 - Math.floor(k / m.nx)) * S}h${S}v${S}h-${S}z`).join("")}" fill="${surf}"/>
        ${cells}${lines}</svg>
      <figcaption><b>Court ${idx + 1}</b> · ${p.pct >= 1 ? `${p.pct}% wet${p.clear_at ? `, clear ~${esc(fmtTime(p.clear_at, c.utc_offset, true))}` : ""}` : "clear"}</figcaption></figure>`;
  }

  function puddleSection(c) {
    const pcs = c.puddle_courts || [];
    if (!pcs.length) return "";
    const maps = pcs.filter((p) => p.map);
    return `<h3 class="sec">Puddles</h3>
      ${miniChart(c, c.series.pud, "% of play area under water (worst court)")}
      ${maps.length ? `<div class="cmaps">${maps.slice(0, 12).map((p, i) => courtMap(p, i, c)).join("")}</div>
        <p class="note">Bright blue = where puddles are sitting now (deeper colour = bigger share of that square metre). Lidar finds where each court flattens out and where runoff
        converges; small birdbaths are estimated from that, real sags are drawn darker. Courts sorted clearest first.</p>`
        : `<p class="note">${c.topo ? "No court outline or lidar here, so puddles are a whole-court estimate." : "Measuring court surfaces…"}</p>`}`;
  }

  function openDetail(id) {
    const c = state.data && state.data.courts.find((x) => x.id === id);
    if (!c) return;
    const t = c.topo;
    const pct = (v) => v == null ? "–" : Math.round(v * 100) + "%";
    const facts = [
      [`${c.rain_24h} mm`, "rain, last 24 h"],
      [`${c.rain_72h} mm`, "rain, last 3 days"],
      [c.last_rain ? ago(c.last_rain) : "> 3 days", "last rain"],
      [c.next_rain ? fmtTime(c.next_rain.t, c.utc_offset, true) : "none in 2 days", "next rain"],
      [c.shade_today == null ? "–" : pct(1 - c.shade_today), "sun reaching court today"],
      [`${c.shade_objects.trees} trees${c.shade_objects.woods ? " + woods" : ""}`, "mapped within 35 m"],
      [t ? (t.slope * 100).toFixed(1) + "%" : "measuring…", "ground slope"],
      [t ? (t.depression_m > 0.05 ? `${Math.round(t.depression_m * 100)} cm below` : t.depression_m < -0.05 ? `${Math.round(-t.depression_m * 100)} cm above` : "level with") + " surroundings" : "measuring…", "terrain"],
      [c.temp_c != null ? `${Math.round(c.temp_c * 9 / 5 + 32)}°F` : "–", "air temp"],
      [c.wind_ms != null ? `${Math.round(c.wind_ms * 2.237)} mph` : "–", "wind"],
      [c.cloud != null ? c.cloud + "%" : "–", "cloud cover"],
      [`${c.water_mm} mm`, "modelled water on surface"],
    ];
    if (c.soil != null) facts.push([pct(c.soil), "top-soil moisture"]);
    $("#detail-body").innerHTML = `
      <header>
        <div><h2>${esc(c.name)}</h2>
          <div class="sub" style="color:var(--muted)">${c.dist_mi.toFixed(1)} mi · ${c.n_courts} court${c.n_courts > 1 ? "s" : ""} · ${esc(c.surface_label)}${
            c.surface_tag ? ` (${esc(c.surface_tag)})` : c.surface_assumed ? " (surface not mapped, assumed hard)" : ""}${c.lit ? " · lights" : ""}${
            ""}${c.parent && c.parent !== c.name ? " · " + esc(c.parent) : ""}</div></div>
        <button class="close" aria-label="Close">✕</button>
      </header>
      <div class="big"><span class="pill s-${c.status}"><i></i>${LABEL[c.status]}</span>${costBadge(c)}<span>${esc(whenLine(c))}</span></div>
      ${c.covered ? "" : chart(c)}
      ${c.covered ? "" : `<div class="legend"><span style="--c:var(--rain)">rain (mm/h)</span><span style="--c:var(--dry)">dry</span><span style="--c:var(--damp)">damp</span><span style="--c:var(--wet)">wet</span><span style="--c:var(--puddles)">puddles</span><span>Past 24 h + next 48 h</span></div>`}
      ${c.covered ? "" : puddleSection(c)}
      <div class="facts">${facts.map(([b, s]) => `<div class="fact"><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join("")}</div>
      <div class="links">
        <a href="https://www.google.com/maps/dir/?api=1&destination=${c.lat},${c.lon}" target="_blank" rel="noopener">Directions</a>
        <a href="https://www.openstreetmap.org/${c.osm[0].startsWith("w") ? "way" : c.osm[0].startsWith("r") ? "relation" : "node"}/${c.osm[0].slice(1)}" target="_blank" rel="noopener">View on OpenStreetMap</a>
      </div>
      <details class="how"><summary>How this is estimated</summary>
        <p>An hourly water balance runs from 3 days ago through the forecast. Each hour adds rain (and dew on clear,
        calm nights), sheds water by slope, holds more in low spots, and evaporates it using sunlight, wind and air dryness.
        Sunlight is cut by shade from mapped trees, computed from where the sun actually is that hour (bare deciduous
        trees count less in winter). Clay and grass soak water into the surface and drain slowly; hard courts mostly shed it.</p>
        <p>Terrain: ${t ? esc(t.source) + " elevation sampled around the court" : "being fetched"}. ${
          c.surface_assumed ? "This court's surface isn't in OpenStreetMap, so it's treated as a hard court." : ""}
        Access: ${esc(COST[c.cost])}${c.cost_inferred ? " (guess)" : ""}, from ${esc(c.cost_why)}.
        Weather: Open-Meteo model data for the past 3 days and forecast.</p>
      </details>`;
    const dlg = $("#detail");
    dlg.querySelector(".close").onclick = () => dlg.close();
    if (!dlg.open) dlg.showModal();
    writeHash({ court: id });
    Object.values(markers).forEach((m) => m._ring.setStyle({ weight: 3.5 }));
    if (markers[id]) { markers[id]._ring.setStyle({ weight: 7 }); map.panTo(markers[id].getLatLng()); }
  }
  $("#detail").addEventListener("close", () => writeHash());
  $("#detail").addEventListener("click", (e) => { if (e.target === e.currentTarget) e.currentTarget.close(); });

  // ---------------------------------------------------------------- crumbs + boot
  $("#crumbs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-step]"); if (!b || b.disabled) return;
    if (b.dataset.step === "courts") { show("courts"); renderCourts(); } else show(b.dataset.step);
  });

  async function boot() {
    renderRadius();
    const h = readHash();
    if (/^\d{5}$/.test(h.zip)) {
      $("#zip").value = h.zip;
      try {
        state.place = await api("/api/geocode?zip=" + h.zip);
        state.zip = h.zip;
        $("#radius-place").textContent = "Courts around " + state.place.place + " (" + h.zip + ").";
        if (h.r) { state.radius = RADII.includes(h.r) ? h.r : 5; renderRadius(); return loadCourts({ court: h.court }); }
        return show("radius");
      } catch { /* fall through */ }
    }
    show("zip");
  }
  boot();
})();
