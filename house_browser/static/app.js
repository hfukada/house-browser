"use strict";

// ---------------------------------------------------------------- state
const state = {
  kind: localStorage.getItem("kind") || "mansion",
  tab: "list",
  results: [],
  total: 0,
  offset: 0,
  config: null,
  openId: null,
};
const PAGE = 60;
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// ---------------------------------------------------------------- helpers
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function yen(man) {
  if (!man) return "price n/a";
  const oku = Math.floor(man / 10000), rest = Math.round(man % 10000);
  if (!oku) return `${rest.toLocaleString()}万円`;
  return rest ? `${oku}億${rest.toLocaleString()}万円` : `${oku}億円`;
}
function scoreClass(s) { return s >= 130 ? "s1" : s >= 110 ? "s2" : s >= 90 ? "s3" : ""; }
const FACTOR_LABELS = {
  station: "station", station_walk: "station walk", area: "floor area", layout: "layout", price: "price",
  age: "building age", dishwasher: "dishwasher", brightness: "sunlight", ceiling: "ceiling/windows",
  basement: "basement", house_stories: "storeys", land_area: "land area", freshness: "freshness",
  missing_detail: "missing detail", running_path: "running path", large_park: "large park",
};
function miles(m) { return `${(m / 1609.344).toFixed(2)} mi`; }
function amenityLabel(key) {
  const a = state.config?.amenities.find(a => a.key === key);
  return a ? a.label : key;
}
function countRadius(key) {
  return state.config?.amenities.find(a => a.key === key)?.count_radius_m || null;
}
function shortAmenity(key) {
  const label = amenityLabel(key);
  return label.replace(/ store$/, "");
}
async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

// ---------------------------------------------------------------- filters
function filterParams() {
  const f = $("#filters");
  const p = new URLSearchParams();
  p.set("kind", state.kind);
  for (const name of ["q", "station", "price_min", "price_max", "area_min", "walk_max", "built_min", "status", "sort"]) {
    const v = f.elements[name].value.trim();
    if (v) p.set(name, v);
  }
  p.set("strict_only", f.elements.strict_only.checked);
  p.set("dedupe", f.elements.dedupe.checked);
  return p;
}
function saveFilters() {
  const f = $("#filters"), out = {};
  for (const el of f.elements) if (el.name) out[el.name] = el.type === "checkbox" ? el.checked : el.value;
  localStorage.setItem("filters", JSON.stringify(out));
}
function restoreFilters() {
  const saved = JSON.parse(localStorage.getItem("filters") || "{}");
  const f = $("#filters");
  for (const [k, v] of Object.entries(saved)) {
    const el = f.elements[k];
    if (!el) continue;
    if (el.type === "checkbox") el.checked = v; else el.value = v;
  }
}

// ---------------------------------------------------------------- listings
async function loadListings(append = false) {
  const p = filterParams();
  state.offset = append ? state.offset + PAGE : 0;
  p.set("limit", PAGE);
  p.set("offset", state.offset);
  const data = await api(`/api/listings?${p}`);
  state.total = data.total;
  state.results = append ? state.results.concat(data.results) : data.results;
  renderGrid();
  if (state.tab === "map") renderBigMap();
}

function cardHTML(s) {
  const mark = s.mark?.status || "";
  const stores = s.amenities
    ? Object.entries(s.amenities).map(([k, v]) => countRadius(k)
        ? `<span class="chip ${(v?.count || 0) === 0 ? "far" : ""}">${esc(shortAmenity(k))} ×${v?.count || 0}</span>`
        : v ? `<span class="chip ${v.walk_min > 10 ? "far" : ""}">${esc(shortAmenity(k))} ${v.walk_min} min</span>`
          : `<span class="chip far">no ${esc(shortAmenity(k))}</span>`).join("")
    : `<span class="chip">stores unknown</span>`;
  const run = s.running_path
    ? `<span class="chip ${s.breakdown.running_path > 0 ? "" : "far"}">${esc(s.running_path.name)} ${miles(s.running_path.distance_m)}</span>` : "";
  const park = s.large_park?.walk_min
    ? `<span class="chip ${s.breakdown.large_park > 0 ? "" : "far"}">${esc(s.large_park.name || "park")} ${s.large_park.walk_min} min</span>` : "";
  const want = $("#filters").elements.station.value;  // with a station filter, show that station
  const [stName, stWalk] = want && s.station_walks[want] !== undefined
    ? [want, s.station_walks[want]] : [s.station, s.station_walk_min];
  const station = stName ? `<span class="chip station">${esc(stName)} ${stWalk} min</span>` : "";
  const facts = [s.area_sqm ? `${s.area_sqm}㎡` : null, s.layout, s.built_year ? `built ${s.built_year}` : null]
    .filter(Boolean).join(" · ");
  return `
  <article class="card mark-${mark}" data-id="${esc(s.id)}">
    <div class="thumb ${s.image ? "" : "empty"}" style="${s.image ? `background-image:url('${esc(s.image)}')` : ""}">
      <span class="score ${scoreClass(s.score)}">${s.score > -999 ? s.score.toFixed(1) : "—"}</span>
      ${s.strict ? `<span class="badge-strict">strict match</span>` : ""}
    </div>
    <div class="card-body">
      <div class="card-title" title="${esc(s.name)}">${esc(s.name)}</div>
      <div class="price">${yen(s.price_man)}</div>
      <div class="facts">${esc(facts)}</div>
      <div class="chips">${station}${run}${park}${stores}</div>
      ${s.mark?.note ? `<div class="note-snip">“${esc(s.mark.note)}”</div>` : ""}
      <div class="card-actions">${markButtons(mark)}</div>
    </div>
  </article>`;
}
function markButtons(current) {
  return [["liked", "♥ like"], ["maybe", "? maybe"], ["rejected", "✕ no"]]
    .map(([k, label]) => `<button class="mark-btn ${k} ${current === k ? "on" : ""}" data-mark="${k}">${label}</button>`)
    .join("");
}

function renderGrid() {
  $("#result-count").textContent = `${state.total.toLocaleString()} listings`;
  $("#grid").innerHTML = state.results.map(cardHTML).join("") ||
    `<p class="facts">Nothing matches these filters.</p>`;
  $("#more").hidden = state.results.length >= state.total;
}

async function setMark(id, status, note, current) {
  const listing = state.results.find(r => r.id === id);
  if (current === undefined) current = listing?.mark?.status || null;
  const body = {};
  if (status !== undefined) body.status = status === current ? "" : status;  // clicking again clears
  if (note !== undefined) body.note = note;
  const mark = await api(`/api/listings/${id}/mark`, { method: "PUT", body });
  if (listing) listing.mark = mark;
  return mark;
}

// ---------------------------------------------------------------- detail drawer
let miniMap = null;
async function openListing(id) {
  state.openId = id;
  history.replaceState(null, "", `#${id}`);
  const s = await api(`/api/listings/${id}`);
  const d = $("#drawer");
  const facts = [
    [yen(s.price_man), "price"],
    [s.area_sqm ? `${s.area_sqm}㎡` : "?", s.kind === "house" && s.land_area_sqm ? `building · land ${s.land_area_sqm}㎡` : "floor area"],
    [s.layout || "?", "layout"],
    [s.built_year || "?", "built"],
  ];
  const breakdown = Object.entries(s.breakdown).sort((a, b) => b[1] - a[1]);
  const maxAbs = Math.max(25, ...breakdown.map(([, v]) => Math.abs(v)));
  const bars = breakdown.map(([k, v]) => {
    const w = Math.abs(v) / maxAbs * (v >= 0 ? 70 : 30);
    return `<div class="bar-row"><span>${esc(FACTOR_LABELS[k] || amenityLabel(k))}</span>
      <div class="bar-track"><div class="bar ${v >= 0 ? "pos" : "neg"}" style="width:${w}%"></div></div>
      <span class="bar-val">${v > 0 ? "+" : ""}${v}</span></div>`;
  }).join("");

  const stationLines = Object.entries({ ...s.station_matches.exact, ...s.station_matches.nearby })
    .sort((a, b) => a[1] - b[1])
    .map(([name, min]) => `<div><span class='tag'>station</span> ${esc(name)} — ${min} min walk${s.station_matches.nearby?.[name] !== undefined ? " <span class='muted'>(nearby)</span>" : ""}</div>`)
    .join("");
  const storeLines = s.amenities_detail
    ? Object.entries(s.amenities_detail).map(([k, v]) => v
        ? `<div><span class='tag'>${esc(shortAmenity(k))}</span> ${countRadius(k) ? `${v.count} within ${countRadius(k)} m · nearest ` : ""}${v.walk_min} min · ${v.distance_m} m ${v.name ? `<span class="muted">(${esc(v.name)})</span>` : ""}</div>`
        : `<div><span class='tag'>${esc(shortAmenity(k))}</span> <span class="muted">none within search radius</span></div>`).join("")
    : `<div class="muted">Store distances unknown (${s.coords ? "lookup failed; rescore retries" : "no map pin"}).</div>`;
  const runLine = s.running_path
    ? `<div><span class='tag'>running</span> ${esc(s.running_path.name)} — ${miles(s.running_path.distance_m)} direct</div>` : "";
  const parkLine = !s.large_park ? "" : s.large_park.walk_min
    ? `<div><span class='tag'>park</span> ${s.large_park.walk_min} min · ${s.large_park.distance_m} m <span class="muted">(${esc(s.large_park.name || "unnamed")}, ${(s.large_park.area_sqm / 10000).toFixed(1)} ha)</span></div>`
    : `<div><span class='tag'>park</span> <span class="muted">no large park within search radius</span></div>`;
  const kw = Object.entries(s.keyword_hits || {}).filter(([, v]) => v.length)
    .map(([g, words]) => words.map(w => `<span class="chip">${esc(w)}</span>`).join("")).join("");
  const overview = Object.entries(s.overview || {})
    .map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join("");
  const mapsUrl = s.coords ? `https://www.google.com/maps/search/?api=1&query=${s.coords[0]},${s.coords[1]}` : null;
  const idx = state.results.findIndex(r => r.id === id);

  d.innerHTML = `
    <div class="drawer-head">
      <div class="nav">
        <button data-nav="-1" ${idx <= 0 ? "disabled" : ""}>← prev</button>
        <button data-nav="1" ${idx < 0 || idx >= state.results.length - 1 ? "disabled" : ""}>next →</button>
      </div>
      <button class="close" aria-label="Close">×</button>
    </div>
    ${s.image ? `<img class="hero" src="${esc(s.image)}" alt="">` : ""}
    <div class="drawer-body">
      <div>
        <h2>${esc(s.name)}</h2>
        <div class="headline">${esc(s.headline !== s.name ? s.headline : "")} ${esc(s.address)}</div>
      </div>
      <div class="keyfacts">${facts.map(([b, l]) => `<div class="keyfact"><b>${esc(b)}</b><span>${esc(l)}</span></div>`).join("")}</div>
      <div>
        <div class="mark-row" id="drawer-marks">${markButtons(s.mark?.status || "")}</div>
        <textarea class="note" id="note" placeholder="Notes (saved automatically)">${esc(s.mark?.note || "")}</textarea>
        <div class="saved-hint" id="saved-hint"></div>
      </div>
      <div>
        <h3>Score ${s.score > -999 ? s.score.toFixed(1) : "— rejected"} ${s.strict ? "· strict match" : ""}</h3>
        ${s.rejected ? `<p class="msg err">Rejected: ${esc(s.rejected)}</p>` : `<div class="bars">${bars}</div>`}
      </div>
      <div>
        <h3>Location</h3>
        <div class="dist-list">${stationLines || "<div class='muted'>No configured station within walking distance.</div>"}${storeLines}${runLine}${parkLine}</div>
        ${s.coords ? `<div class="minimap" id="minimap"></div>` : ""}
      </div>
      ${kw ? `<div><h3>Matched keywords</h3><div class="chips">${kw}</div></div>` : ""}
      ${s.detail_summary || s.list_blurb ? `<div><h3>Description</h3><div class="desc">${esc(s.detail_summary || s.list_blurb)}</div></div>` : ""}
      ${s.feature_tags?.length ? `<div><h3>Features</h3><div class="chips">${s.feature_tags.map(t => `<span class="chip">${esc(t)}</span>`).join("")}</div></div>` : ""}
      ${overview ? `<details><summary>Full overview table (物件概要)</summary><table class="overview">${overview}</table></details>` : ""}
      <div class="links">
        <a href="${esc(s.url)}" target="_blank" rel="noopener">Open on SUUMO ↗</a>
        ${mapsUrl ? `<a href="${mapsUrl}" target="_blank" rel="noopener">Google Maps ↗</a>` : ""}
        ${s.active ? "" : "<span class='msg err'>No longer listed on SUUMO</span>"}
      </div>
    </div>`;
  d.hidden = false;
  $("#backdrop").hidden = false;
  d.scrollTop = 0;

  $("#drawer-marks").addEventListener("click", async e => {
    const btn = e.target.closest("[data-mark]");
    if (!btn) return;
    s.mark = await setMark(id, btn.dataset.mark, undefined, s.mark?.status || null);
    $("#drawer-marks").innerHTML = markButtons(s.mark.status || "");
    renderGrid();
    loadStats();
  });
  $("#note").addEventListener("change", async e => {
    s.mark = await setMark(id, undefined, e.target.value);
    $("#saved-hint").textContent = "saved";
    setTimeout(() => { const h = $("#saved-hint"); if (h) h.textContent = ""; }, 1500);
    renderGrid();
  });
  $(".close", d).addEventListener("click", closeDrawer);
  $$("[data-nav]", d).forEach(b => b.addEventListener("click", () => {
    const next = state.results[idx + Number(b.dataset.nav)];
    if (next) openListing(next.id);
  }));

  if (s.coords) drawMiniMap(s);
}

function drawMiniMap(s) {
  if (miniMap) { miniMap.remove(); miniMap = null; }
  miniMap = L.map("minimap", { scrollWheelZoom: false }).setView(s.coords, 16);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19, attribution: "© OpenStreetMap contributors",
  }).addTo(miniMap);
  const pts = [s.coords];
  L.circleMarker(s.coords, { radius: 9, color: "#2b6f5f", fillColor: "#2b6f5f", fillOpacity: .9 })
    .addTo(miniMap).bindTooltip("this listing", { permanent: false });
  for (const [k, v] of Object.entries(s.amenities_detail || {})) {
    if (!v || v.lat === undefined) continue;
    pts.push([v.lat, v.lon]);
    L.circleMarker([v.lat, v.lon], { radius: 6, color: "#c98a1b", fillColor: "#c98a1b", fillOpacity: .9 })
      .addTo(miniMap).bindTooltip(`${amenityLabel(k)}: ${v.name || ""} (${v.walk_min} min)`);
  }
  if (s.running_path) {
    const r = s.running_path;
    pts.push([r.lat, r.lon]);
    L.polyline([s.coords, [r.lat, r.lon]], { color: "#2f6fb3", weight: 3, dashArray: "6 6" }).addTo(miniMap);
    L.circleMarker([r.lat, r.lon], { radius: 6, color: "#2f6fb3", fillColor: "#2f6fb3", fillOpacity: .9 })
      .addTo(miniMap).bindTooltip(`${esc(r.name)} ${miles(r.distance_m)}`,
        { permanent: true, direction: r.lon >= s.coords[1] ? "right" : "left", offset: [r.lon >= s.coords[1] ? 8 : -8, 0] });
  }
  if (s.large_park?.walk_min) {
    const p = s.large_park;
    pts.push([p.lat, p.lon]);
    L.circleMarker([p.lat, p.lon], { radius: 6, color: "#3c9a4b", fillColor: "#3c9a4b", fillOpacity: .9 })
      .addTo(miniMap).bindTooltip(`park: ${esc(p.name || "unnamed")} (${p.walk_min} min)`);
  }
  if (pts.length > 1) miniMap.fitBounds(pts, { padding: [30, 30], maxZoom: 17 });
}

function closeDrawer() {
  $("#drawer").hidden = true;
  $("#backdrop").hidden = true;
  state.openId = null;
  history.replaceState(null, "", location.pathname);
  if (miniMap) { miniMap.remove(); miniMap = null; }
}

// ---------------------------------------------------------------- map tab
let bigMap = null, bigLayer = null;
async function renderBigMap() {
  if (!bigMap) {
    bigMap = L.map("bigmap").setView([35.665, 139.68], 13);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, attribution: "© OpenStreetMap contributors",
    }).addTo(bigMap);
    bigLayer = L.layerGroup().addTo(bigMap);
  }
  setTimeout(() => bigMap.invalidateSize(), 0);
  const p = filterParams();
  p.set("limit", 500);
  const data = await api(`/api/listings?${p}`);
  bigLayer.clearLayers();
  const pts = [];
  for (const s of data.results) {
    if (!s.coords) continue;
    pts.push(s.coords);
    const color = s.mark?.status === "liked" ? "#2f8a4f" : s.mark?.status === "maybe" ? "#c98a1b"
      : s.score >= 130 ? "#2b6f5f" : s.score >= 110 ? "#4f8f80" : "#8a9a96";
    L.circleMarker(s.coords, { radius: s.mark?.status === "liked" ? 9 : 7, color: "#fff", weight: 1.5, fillColor: color, fillOpacity: .9 })
      .addTo(bigLayer)
      .bindPopup(`<div class="map-pop"><b>${esc(s.name)}</b>${yen(s.price_man)} · ${s.area_sqm || "?"}㎡ · score ${s.score.toFixed(1)}<br>
        <a data-open="${esc(s.id)}">details</a></div>`);
  }
  if (pts.length) bigMap.fitBounds(pts, { padding: [30, 30], maxZoom: 15 });
}

// ---------------------------------------------------------------- settings tab
async function loadConfig() {
  state.config = await api("/api/config");
  const sel = $("#filters").elements.station;
  const current = sel.value;
  sel.innerHTML = `<option value="">any</option>` +
    state.config.stations.map(s => `<option>${esc(s.name)}</option>`).join("");
  sel.value = current;
}

function renderSettings() {
  const c = state.config;
  const stationRows = c.stations.map(s => `
    <tr data-name="${esc(s.name)}">
      <td>${esc(s.name)}</td>
      <td><select data-f="priority"><option ${s.priority === "exact" ? "selected" : ""}>exact</option><option ${s.priority === "nearby" ? "selected" : ""}>nearby</option></select></td>
      <td><input class="num" type="number" step="0.5" min="0" max="10" data-f="preference" value="${s.preference}"></td>
      <td><input class="num" data-f="prefecture" value="${esc(s.prefecture)}"></td>
      <td><button class="row-btn" data-remove="${esc(s.name)}" title="Remove">✕</button></td>
    </tr>`).join("");
  const weightInputs = c.weight_factors.map(f => `
    <label>${esc(FACTOR_LABELS[f] || f)} <input type="number" step="0.1" min="0" data-weight="${f}" value="${c.weights[f]}"></label>`).join("");
  const amenityRows = c.amenities.map(a => `
    <tr data-key="${esc(a.key)}">
      <td>${esc(a.label)}<br><span class="facts">${esc(a.tags.join(", "))}</span></td>
      <td><input class="num" type="number" step="0.1" data-f="weight" value="${a.weight}"></td>
      ${a.count_radius_m
        ? `<td><input class="num" type="number" step="50" data-f="count_radius_m" value="${a.count_radius_m}" title="count within metres"></td>
           <td><input class="num" data-f="count_points" data-list value="${esc(a.count_points.join(", "))}" title="share of 20 pts for 0, 1, 2, … places"></td>`
        : `<td><input class="num" type="number" step="1" data-f="ideal_walk_min" value="${a.ideal_walk_min}"></td>
           <td><input class="num" type="number" step="1" data-f="max_walk_min" value="${a.max_walk_min}"></td>`}
      <td><button class="row-btn" data-remove-amenity="${esc(a.key)}" title="Remove">✕</button></td>
    </tr>`).join("");
  const b = c.budget;

  $("#settings").innerHTML = `
  <div class="settings-grid">
    <div class="panel" id="p-stations">
      <h3>Stations</h3>
      <p class="hint">Preference 0–10. New stations show up after the next scrape; other changes apply on save (automatic rescore).</p>
      <table class="edit"><thead><tr><th>Station</th><th>Priority</th><th>Pref.</th><th>Prefecture</th><th></th></tr></thead>
        <tbody>${stationRows}</tbody>
        <tfoot><tr>
          <td><input id="new-station" placeholder="e.g. 二子玉川"></td>
          <td><select id="new-priority"><option>exact</option><option>nearby</option></select></td>
          <td><input class="num" id="new-pref" type="number" step="0.5" value="5"></td>
          <td><input class="num" id="new-pref-slug" value="tokyo"></td>
          <td><button class="btn ghost" id="add-station">Add</button></td>
        </tr></tfoot>
      </table>
      <div class="btn-row"><button class="btn" id="save-stations">Save stations</button><span class="msg" id="msg-stations"></span></div>
    </div>

    <div class="panel" id="p-weights">
      <h3>Weights</h3>
      <p class="hint">Multipliers on each scoring factor. 1 = the reference scoring, 0 = ignore.</p>
      <div class="weights">${weightInputs}</div>
      <div class="btn-row"><button class="btn" id="save-weights">Save weights</button><span class="msg" id="msg-weights"></span></div>
    </div>

    <div class="panel" id="p-amenities">
      <h3>Walking distance to places</h3>
      <p class="hint">20 pts at ≤ ideal minutes, 2 pts at max, negative beyond; times weight. Count-mode places (radius m · shares for 0, 1, 2, … places) score 20 × share instead. Tags are OpenStreetMap tags.</p>
      <table class="edit"><thead><tr><th>Place</th><th>Weight</th><th>Ideal</th><th>Max</th><th></th></tr></thead>
        <tbody>${amenityRows}</tbody>
        <tfoot><tr>
          <td><input id="new-amenity-key" placeholder="key, e.g. park"><input id="new-amenity-tags" placeholder="tags, e.g. leisure=park" style="margin-top:4px"></td>
          <td><input class="num" id="new-amenity-weight" type="number" step="0.1" value="1"></td>
          <td><input class="num" id="new-amenity-ideal" type="number" value="3"></td>
          <td><input class="num" id="new-amenity-max" type="number" value="12"></td>
          <td><button class="btn ghost" id="add-amenity">Add</button></td>
        </tr></tfoot>
      </table>
      <div class="btn-row"><button class="btn" id="save-amenities">Save places</button><span class="msg" id="msg-amenities"></span></div>
    </div>

    <div class="panel" id="p-budget">
      <h3>Budget (万円)</h3>
      <p class="hint">Price points peak at ideal; at or above hard max a listing is rejected.</p>
      ${Object.entries(b).map(([kind, kb]) => `<h4>${kind === "mansion" ? "Apartments" : "Houses"}</h4>
      <div class="weights">
        ${["min", "ideal", "target_max", "hard_max"].map(k => `<label>${k.replace("_", " ")} <input type="number" step="any" data-budget="${kind}.${k}" value="${kb[k]}"></label>`).join("")}
      </div>`).join("")}
      <div class="btn-row"><button class="btn" id="save-budget">Save budget</button><span class="msg" id="msg-budget"></span></div>
    </div>

    <div class="panel">
      <h3>Data</h3>
      <p class="hint">Rescore re-ranks stored listings (seconds). Scrape fetches fresh listings from SUUMO (an hour or more).</p>
      <div class="btn-row">
        <button class="btn ghost" id="run-rescore">Rescore</button>
        <button class="btn" id="run-scrape">Scrape SUUMO</button>
        <span class="msg" id="msg-jobs"></span>
      </div>
    </div>
  </div>`;
}

async function saveWith(msgId, fn) {
  const msg = $(`#${msgId}`);
  msg.className = "msg";
  msg.textContent = "saving…";
  try {
    await fn();
    await loadConfig();
    renderSettings();
    const m = $(`#${msgId}`);
    m.className = "msg ok";
    m.textContent = "saved · rescoring";
    pollJobs();
  } catch (err) {
    msg.className = "msg err";
    msg.textContent = err.message;
  }
}

function wireSettings() {
  $("#settings").addEventListener("click", async e => {
    const t = e.target;
    if (t.id === "add-station") {
      const name = $("#new-station").value.trim();
      if (!name) return;
      await saveWith("msg-stations", () => api("/api/config/station", { method: "POST", body: {
        name, priority: $("#new-priority").value, preference: Number($("#new-pref").value),
        prefecture: $("#new-pref-slug").value.trim() || "tokyo" } }));
    } else if (t.dataset.remove) {
      if (!confirm(`Stop targeting ${t.dataset.remove}?`)) return;
      await saveWith("msg-stations", () => api(`/api/config/station/${encodeURIComponent(t.dataset.remove)}`, { method: "DELETE" }));
    } else if (t.id === "save-stations") {
      await saveWith("msg-stations", async () => {
        for (const row of $$("#p-stations tbody tr")) {
          const orig = state.config.stations.find(s => s.name === row.dataset.name);
          const next = {
            priority: $("[data-f=priority]", row).value,
            preference: Number($("[data-f=preference]", row).value),
            prefecture: $("[data-f=prefecture]", row).value.trim(),
          };
          if (orig.priority !== next.priority || orig.preference !== next.preference || orig.prefecture !== next.prefecture)
            await api("/api/config/station", { method: "POST", body: { name: orig.name, ...next } });
        }
      });
    } else if (t.id === "save-weights") {
      const body = {};
      for (const el of $$("[data-weight]")) {
        const v = Number(el.value);
        if (v !== state.config.weights[el.dataset.weight]) body[el.dataset.weight] = v;
      }
      await saveWith("msg-weights", () => api("/api/config/weights", { method: "POST", body }));
    } else if (t.id === "save-amenities") {
      await saveWith("msg-amenities", async () => {
        for (const row of $$("#p-amenities tbody tr")) {
          const body = { key: row.dataset.key };
          for (const el of $$("[data-f]", row)) {
            body[el.dataset.f] = "list" in el.dataset
              ? el.value.split(",").map(x => Number(x.trim())).filter(x => !Number.isNaN(x))
              : Number(el.value);
          }
          await api("/api/config/amenity", { method: "POST", body });
        }
      });
    } else if (t.id === "add-amenity") {
      const key = $("#new-amenity-key").value.trim();
      const tags = $("#new-amenity-tags").value.split(",").map(s => s.trim()).filter(Boolean);
      if (!key || !tags.length) return;
      await saveWith("msg-amenities", () => api("/api/config/amenity", { method: "POST", body: {
        key, label: key, tags, weight: Number($("#new-amenity-weight").value),
        ideal_walk_min: Number($("#new-amenity-ideal").value), max_walk_min: Number($("#new-amenity-max").value) } }));
    } else if (t.dataset.removeAmenity) {
      if (!confirm(`Stop scoring ${t.dataset.removeAmenity}?`)) return;
      await saveWith("msg-amenities", () => api(`/api/config/amenity/${encodeURIComponent(t.dataset.removeAmenity)}`, { method: "DELETE" }));
    } else if (t.id === "save-budget") {
      await saveWith("msg-budget", async () => {
        for (const el of $$("[data-budget]")) {
          const v = Number(el.value);
          const [kind, key] = el.dataset.budget.split(".");
          if (v !== state.config.budget[kind][key])
            await api("/api/config/setting", { method: "POST", body: { path: `budget.${el.dataset.budget}`, value: v } });
        }
      });
    } else if (t.id === "run-rescore" || t.id === "run-scrape") {
      const msg = $("#msg-jobs");
      if (t.id === "run-scrape" && !confirm("Scrape all stations on SUUMO now? This takes an hour or more.")) return;
      try {
        await api(`/api/jobs/${t.id === "run-rescore" ? "rescore" : "scrape"}`, { method: "POST", body: {} });
        msg.className = "msg ok"; msg.textContent = "started";
        pollJobs();
      } catch (err) { msg.className = "msg err"; msg.textContent = err.message; }
    }
  });
}

// ---------------------------------------------------------------- jobs
let jobTimer = null, lastJobState = null;
async function pollJobs() {
  clearTimeout(jobTimer);
  const st = await api("/api/jobs").catch(() => null);
  const pill = $("#job-pill");
  const job = st?.current;
  pill.className = "job-pill";
  if (job?.state === "running") {
    pill.classList.add("running");
    pill.textContent = `${job.kind} running…`;
    jobTimer = setTimeout(pollJobs, 3000);
  } else if (job?.state === "failed") {
    pill.classList.add("failed");
    pill.textContent = `${job.kind} failed`;
  } else {
    pill.textContent = job ? `${job.kind} done` : "idle";
  }
  if (lastJobState === "running" && job?.state !== "running") { loadListings(); loadStats(); }
  lastJobState = job?.state;
  $("#job-body").innerHTML = job
    ? `<h3>${esc(job.kind)} #${job.id} — ${esc(job.state)}</h3><div class="facts">started ${esc(job.started_at)}${job.finished_at ? ` · finished ${esc(job.finished_at)}` : ""}</div><pre>${esc(job.log.join("\n") || "(no output yet)")}</pre>`
    : "<p>No jobs have run since the server started.</p>";
}

async function loadStats() {
  const s = await api("/api/stats");
  const lines = ["mansion", "house"].map(k =>
    `${k === "mansion" ? "Apartments" : "Houses"}: ${s[k].scored_above_0.toLocaleString()} ranked of ${s[k].listings.toLocaleString()}`);
  const m = s.marks;
  lines.push(`Marked: ♥ ${m.liked || 0} · ? ${m.maybe || 0} · ✕ ${m.rejected || 0}`);
  $("#stats").innerHTML = lines.map(esc).join("<br>");
}

// ---------------------------------------------------------------- wiring
function setTab(tab) {
  state.tab = tab;
  $$("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.tab === tab));
  $$(".tab").forEach(t => t.classList.toggle("on", t.id === `tab-${tab}`));
  document.body.classList.toggle("no-filters", tab === "settings");
  if (tab === "map") renderBigMap();
  if (tab === "settings") renderSettings();
}

function init() {
  restoreFilters();
  $$("#kind-seg button").forEach(b => b.classList.toggle("on", b.dataset.kind === state.kind));

  $("#kind-seg").addEventListener("click", e => {
    const b = e.target.closest("button");
    if (!b) return;
    state.kind = b.dataset.kind;
    localStorage.setItem("kind", state.kind);
    $$("#kind-seg button").forEach(x => x.classList.toggle("on", x === b));
    loadListings();
  });
  $("#tabs").addEventListener("click", e => { const b = e.target.closest("button"); if (b) setTab(b.dataset.tab); });

  let debounce;
  $("#filters").addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(() => { saveFilters(); loadListings(); }, 250);
  });
  $("#reset-filters").addEventListener("click", () => {
    $("#filters").reset();
    $("#filters").elements.dedupe.checked = true;
    saveFilters();
    loadListings();
  });
  $("#more").addEventListener("click", () => loadListings(true));

  $("#grid").addEventListener("click", async e => {
    const card = e.target.closest(".card");
    if (!card) return;
    const btn = e.target.closest("[data-mark]");
    if (btn) {
      e.stopPropagation();
      await setMark(card.dataset.id, btn.dataset.mark);
      renderGrid();
      loadStats();
      return;
    }
    openListing(card.dataset.id);
  });
  $("#bigmap").addEventListener("click", e => {
    const a = e.target.closest("[data-open]");
    if (a) openListing(a.dataset.open);
  });
  $("#backdrop").addEventListener("click", closeDrawer);
  document.addEventListener("keydown", e => {
    if ($("#drawer").hidden || ["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName)) return;
    if (e.key === "Escape") closeDrawer();
    if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
      const idx = state.results.findIndex(r => r.id === state.openId);
      const next = state.results[idx + (e.key === "ArrowRight" ? 1 : -1)];
      if (next) openListing(next.id);
    }
  });
  $("#job-pill").addEventListener("click", () => { pollJobs(); $("#job-dialog").showModal(); });
  wireSettings();

  loadConfig().then(() => {
    loadListings();
    if (location.hash.length > 1) openListing(location.hash.slice(1));
  });
  loadStats();
  pollJobs();
}

init();
