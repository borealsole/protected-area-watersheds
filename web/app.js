/* Protected area watersheds – interactive map.
 * Data: data/index.json (attributes, bounding boxes) and data/tiles/<designation>/{z}/{x}/{y}.mvt
 * (vector layers "ws" = watersheds and "site" = site boundaries, property "c" = site code).
 * All data-derived text is inserted with textContent, never as HTML. */
(() => {
  "use strict";

  const BASEMAPS = {
    light: "https://tiles.openfreemap.org/styles/positron",
    dark: "https://tiles.openfreemap.org/styles/dark",
  };
  const ENGLAND = [[-6.5, 49.85], [2.1, 55.85]];
  const PRECISE_ZOOM = 9;

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  };
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const nf = (v, dp) => v.toLocaleString("en-GB", { minimumFractionDigits: dp, maximumFractionDigits: dp });
  const fmtKm2 = (v) => nf(v, v < 10 ? 2 : v < 1000 ? 1 : 0);
  const fmtHa = (v) => nf(v, v < 10 ? 2 : v < 1000 ? 1 : 0);

  const state = { active: "sssi", showAll: false, selected: null, marker: null, designations: [], byKey: {} };

  /* ---------- data ---------- */
  async function loadIndex() {
    const res = await fetch("data/index.json");
    if (!res.ok) throw new Error(`index.json: HTTP ${res.status}`);
    const idx = await res.json();
    for (const d of idx.designations) {
      const f = Object.fromEntries(d.fields.map((k, i) => [k, i]));
      d.rows = d.sites.map((r) => ({
        d: d.key, code: r[f.code], name: r[f.name], siteHa: r[f.site_ha], wsKm2: r[f.ws_km2],
        viaSea: r[f.via_sea], clipped: r[f.clipped], wsBbox: r[f.ws_bbox], siteBbox: r[f.site_bbox],
        neUrl: idx.ne_url + encodeURIComponent(r[f.ne_code]),
        estuaries: f.estuaries === undefined ? "" : r[f.estuaries],
        coastal: f.coastal_waters === undefined ? "" : r[f.coastal_waters],
        marine: f.marine_areas === undefined ? "" : r[f.marine_areas],
      }));
      d.byCode = new Map(d.rows.map((r) => [r.code, r]));
      for (const r of d.rows) r.search = `${r.name} ${r.code}`.toLowerCase();
      // data extent: no tile requests outside it
      d.extent = d.rows.reduce((e, r) => [Math.min(e[0], r.wsBbox[0]), Math.min(e[1], r.wsBbox[1]),
        Math.max(e[2], r.wsBbox[2]), Math.max(e[3], r.wsBbox[3])], [180, 90, -180, -90]);
      state.byKey[d.key] = d;
    }
    state.designations = idx.designations;
  }
  const colour = (key) => css(`--${key}`);

  /* ---------- panel: tabs ---------- */
  function renderTabs() {
    const tabs = $("tabs");
    tabs.replaceChildren();
    for (const d of state.designations) {
      const b = el("button", "tab");
      b.type = "button";
      b.dataset.key = d.key;
      b.title = d.label;
      b.setAttribute("aria-pressed", String(d.key === state.active));
      const name = el("span", "name");
      const sw = el("span", "swatch");
      sw.style.setProperty("--c", `var(--${d.key})`);
      name.append(sw, document.createTextNode(d.short));
      b.append(name, el("span", "count", d.rows.length.toLocaleString("en-GB")));
      b.addEventListener("click", () => setActive(d.key));
      tabs.append(b);
    }
    $("show-all-label").textContent = `${state.byKey[state.active].short} watersheds`;
  }

  /* ---------- panel: downloads ---------- */
  const fmtBytes = (b) => `${nf(b / 1e6, b < 1e7 ? 1 : 0)} MB`;
  function renderDownloads() {
    const tbody = $("dl-rows");
    tbody.replaceChildren();
    for (const d of state.designations) {
      const tr = el("tr");
      const th = el("th", null);
      th.scope = "row";
      const badge = el("span", "badge", d.short);
      badge.style.setProperty("--c", `var(--${d.key})`);
      badge.title = d.label;
      th.append(badge);
      tr.append(th);
      for (const f of d.downloads || []) {
        const td = el("td");
        const a = el("a", "btn dl", f.format);
        a.href = f.href;
        a.setAttribute("download", "");
        a.title = `${d.label} watersheds, ${f.format}, ${fmtBytes(f.bytes)}`;
        td.append(a, el("span", "size", fmtBytes(f.bytes)));
        tr.append(td);
      }
      tbody.append(tr);
    }
  }

  function setActive(key) {
    state.active = key;
    for (const b of $("tabs").children) b.setAttribute("aria-pressed", String(b.dataset.key === key));
    $("show-all-label").textContent = `${state.byKey[key].short} watersheds`;
    applyVisibility();
  }

  /* ---------- map ---------- */
  const FALLBACK_STYLE = () => ({
    version: 8, sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": dark.matches ? "#191919" : "#f2f2ee" } }],
  });

  async function baseStyle() {
    try {
      const ctl = new AbortController();
      const t = setTimeout(() => ctl.abort(), 6000);
      const res = await fetch(dark.matches ? BASEMAPS.dark : BASEMAPS.light, { signal: ctl.signal });
      clearTimeout(t);
      if (!res.ok) throw new Error(res.statusText);
      return await res.json();
    } catch (e) {
      console.warn("Basemap unavailable, using a plain background:", e);
      return FALLBACK_STYLE();
    }
  }

  let map;
  const layerIds = (k) => ({
    wsHit: `${k}-ws-hit`, wsAll: `${k}-ws-all`, wsSel: `${k}-ws-sel`, wsSelLine: `${k}-ws-sel-line`,
    siteHit: `${k}-site-hit`, site: `${k}-site`, siteLine: `${k}-site-line`, siteSel: `${k}-site-sel`,
  });
  const NONE = ["==", ["get", "c"], "\u0000"];

  function addOverlays() {
    const style = map.getStyle();
    const firstSymbol = (style.layers || []).find((l) => l.type === "symbol");
    const before = firstSymbol ? firstSymbol.id : undefined;
    const ink = css("--ink");
    for (const d of state.designations) {
      const k = d.key, ids = layerIds(k), c = colour(k);
      if (!map.getSource(k)) {
        map.addSource(k, {
          type: "vector",
          tiles: [new URL(`data/${d.tiles}`, location.href).href.replace(/%7B/g, "{").replace(/%7D/g, "}")],
          minzoom: d.minzoom, maxzoom: d.maxzoom,
          bounds: d.extent,
        });
      }
      // invisible hit layers: every designation is queryable for "what drains here"
      map.addLayer({ id: ids.wsHit, type: "fill", source: k, "source-layer": "ws",
        paint: { "fill-opacity": 0 } }, before);
      map.addLayer({ id: ids.wsAll, type: "line", source: k, "source-layer": "ws",
        layout: { visibility: "none" },
        paint: { "line-color": c, "line-opacity": 0.55, "line-width": 0.8 } }, before);
      map.addLayer({ id: ids.wsSel, type: "fill", source: k, "source-layer": "ws", filter: NONE,
        paint: { "fill-color": c, "fill-opacity": 0.2 } }, before);
      map.addLayer({ id: ids.wsSelLine, type: "line", source: k, "source-layer": "ws", filter: NONE,
        paint: { "line-color": c, "line-width": 2 } }, before);
      map.addLayer({ id: ids.siteHit, type: "fill", source: k, "source-layer": "site",
        paint: { "fill-opacity": 0 } }, before);
      map.addLayer({ id: ids.site, type: "fill", source: k, "source-layer": "site",
        layout: { visibility: "none" },
        paint: { "fill-color": c, "fill-opacity": 0.45 } }, before);
      map.addLayer({ id: ids.siteLine, type: "line", source: k, "source-layer": "site",
        layout: { visibility: "none" },
        paint: { "line-color": c, "line-width": ["interpolate", ["linear"], ["zoom"], 6, 0.5, 12, 1.5] } }, before);
      map.addLayer({ id: ids.siteSel, type: "line", source: k, "source-layer": "site", filter: NONE,
        paint: { "line-color": ink, "line-width": 2 } }, before);
    }
    applyVisibility();
    applySelection();
  }

  function applyVisibility() {
    if (!map || !map.getLayer(layerIds(state.designations[0].key).site)) return;
    for (const d of state.designations) {
      const ids = layerIds(d.key), on = d.key === state.active;
      map.setLayoutProperty(ids.site, "visibility", on ? "visible" : "none");
      map.setLayoutProperty(ids.siteLine, "visibility", on ? "visible" : "none");
      map.setLayoutProperty(ids.wsAll, "visibility", on && state.showAll ? "visible" : "none");
    }
  }

  function applySelection() {
    if (!map || !map.getLayer(layerIds(state.designations[0].key).wsSel)) return;
    for (const d of state.designations) {
      const ids = layerIds(d.key);
      const f = state.selected && state.selected.d === d.key ? ["==", ["get", "c"], state.selected.code] : NONE;
      map.setFilter(ids.wsSel, f);
      map.setFilter(ids.wsSelLine, f);
      map.setFilter(ids.siteSel, f);
    }
  }

  /* ---------- selection ---------- */
  function select(row, { fit = true, updateHash = true } = {}) {
    state.selected = row;
    if (row) {
      if (row.d !== state.active) setActive(row.d);
      if (fit && map) map.fitBounds(bboxBounds(row.wsBbox), { padding: 40, maxZoom: 13, duration: 700 });
      if (updateHash) history.replaceState(null, "", `#${row.d}/${encodeURIComponent(row.code)}`);
    } else if (updateHash) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    applySelection();
    renderSelected();
    if (row && window.matchMedia("(max-width: 760px)").matches)
      $("selected").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  const bboxBounds = (b) => [[b[0], b[1]], [b[2], b[3]]];

  function badge(key) {
    const d = state.byKey[key];
    const b = el("span", "badge", d.short);
    b.style.setProperty("--c", `var(--${key})`);
    b.title = d.label;
    return b;
  }

  function statBox(label, value, unit) {
    const box = el("div", "stat");
    const dd = el("dd", null, value);
    if (unit) { dd.append(" "); dd.append(el("small", null, unit)); }
    box.append(el("dt", null, label), dd);
    return box;
  }

  function siteLink(row) {
    // Natural England Designated Sites View page (SSSIs use their DSV code, not ref_code)
    return { href: row.neUrl, text: "Natural England record" };
  }

  function renderSelected() {
    const box = $("selected");
    box.replaceChildren();
    const row = state.selected;
    box.hidden = !row;
    if (!row) return;
    const title = el("div", "card-title");
    title.append(el("h2", null, row.name), badge(row.d));
    box.append(title, el("p", "code", `${state.byKey[row.d].singular} · ${row.code}`));

    const stats = el("dl", "stats");
    stats.append(statBox("Watershed", fmtKm2(row.wsKm2), "km²"), statBox("Site", fmtHa(row.siteHa), "ha"));
    const ratio = (row.wsKm2 * 100) / Math.max(row.siteHa, 1e-6);
    box.append(stats);

    const notes = el("ul", "notes");
    notes.append(el("li", null, ratio >= 1.05
      ? `The watershed is ${nf(ratio, ratio < 10 ? 1 : 0)}× the area of the site.`
      : "Little or no land drains into the site from outside it."));
    if (row.viaSea) {
      const li = el("li");
      li.append(el("span", "flag", "via sea"), " Part of this watershed reaches the site only across tidal water or the sea, not by draining into it directly.");
      notes.append(li);
    }
    if (row.estuaries) {
      const li = el("li");
      li.append(el("span", "flag", "estuary"),
        ` Covers part of ${row.estuaries.includes(";") ? "these estuaries" : "an estuary"}, so it includes every catchment draining into ${row.estuaries.includes(";") ? "them" : "it"}: `,
        el("strong", null, row.estuaries.split("; ").join(", ")), ".");
      notes.append(li);
    }
    if (row.coastal || row.marine) {
      const li = el("li");
      const parts = [];
      if (row.coastal) parts.push(`coastal waters ${row.coastal.split("; ").join(", ")}`);
      if (row.marine) parts.push(`offshore OSPAR areas ${row.marine.split("; ").join(", ")}`);
      li.append(el("span", "flag", "marine"),
        " Includes all land draining to the part of the sea the site covers: ",
        el("strong", null, parts.join("; ")), ".");
      notes.append(li);
    }
    box.append(notes);

    const actions = el("div", "actions");
    const zw = el("button", "btn", "Zoom to watershed");
    zw.type = "button";
    zw.addEventListener("click", () => map.fitBounds(bboxBounds(row.wsBbox), { padding: 40, maxZoom: 13 }));
    actions.append(zw);
    if (row.siteBbox) {
      const zs = el("button", "btn", "Zoom to site");
      zs.type = "button";
      zs.addEventListener("click", () => map.fitBounds(bboxBounds(row.siteBbox), { padding: 60, maxZoom: 14 }));
      actions.append(zs);
    }
    const link = siteLink(row);
    if (link) {
      const a = el("a", "btn", `${link.text} ↗`);
      a.href = link.href; a.target = "_blank"; a.rel = "noopener";
      actions.append(a);
    }
    const clr = el("button", "btn", "Clear");
    clr.type = "button";
    clr.addEventListener("click", () => select(null));
    actions.append(clr);
    box.append(actions);
  }

  /* ---------- "what drains here" ---------- */
  function drainsHere(e) {
    const ws = new Map(), inside = new Set();
    const layersWs = state.designations.map((d) => layerIds(d.key).wsHit);
    const layersSite = state.designations.map((d) => layerIds(d.key).siteHit);
    for (const f of map.queryRenderedFeatures(e.point, { layers: layersWs })) {
      const row = state.byKey[f.source].byCode.get(f.properties.c);
      if (row) ws.set(`${row.d}/${row.code}`, row);
    }
    for (const f of map.queryRenderedFeatures(e.point, { layers: layersSite })) inside.add(`${f.source}/${f.properties.c}`);

    if (state.marker) state.marker.remove();
    state.marker = new maplibregl.Marker({ color: css("--ink"), scale: 0.7 }).setLngLat(e.lngLat).addTo(map);

    const box = $("drains");
    box.replaceChildren();
    box.hidden = false;
    $("hint").hidden = true;
    const rows = [...ws.values()].sort((a, b) => a.wsKm2 - b.wsKm2);
    const counts = state.designations.map((d) => [d.short, rows.filter((r) => r.d === d.key).length]).filter(([, n]) => n);
    box.append(el("h2", null, rows.length
      ? `This point drains into ${rows.length} protected site${rows.length === 1 ? "" : "s"}`
      : "This point drains into no protected site"));
    if (counts.length) box.append(el("p", "muted", counts.map(([s, n]) => `${n} ${s}`).join(" · ") + " · smallest watershed first"));
    if (map.getZoom() < PRECISE_ZOOM) box.append(el("p", "muted", "Zoom in further for precise results near watershed edges."));
    const list = el("ul", "dlist");
    for (const r of rows) {
      const li = el("li");
      li.tabIndex = 0;
      const nm = el("span", "nm", r.name);
      if (inside.has(`${r.d}/${r.code}`)) nm.append(" ", el("span", "flag", "inside"));
      li.append(badge(r.d), nm, el("span", "area", `${fmtKm2(r.wsKm2)} km²`));
      li.addEventListener("click", () => select(r));
      li.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); select(r); } });
      list.append(li);
    }
    box.append(list);
  }

  /* ---------- search ---------- */
  function setupSearch() {
    const input = $("search"), list = $("search-list");
    let items = [], active = -1;
    const close = () => { list.hidden = true; input.setAttribute("aria-expanded", "false"); active = -1; };
    const highlight = (i) => {
      active = i;
      [...list.children].forEach((li, j) => li.setAttribute("aria-selected", String(j === i)));
      if (i >= 0 && list.children[i]) {
        list.children[i].scrollIntoView({ block: "nearest" });
        input.setAttribute("aria-activedescendant", list.children[i].id);
      }
    };
    const choose = (r) => { input.value = r.name; close(); select(r); };
    input.addEventListener("input", () => {
      const q = input.value.trim().toLowerCase();
      list.replaceChildren();
      if (q.length < 2) return close();
      const scored = [];
      for (const d of state.designations) for (const r of d.rows) {
        const i = r.search.indexOf(q);
        if (i < 0) continue;
        const score = (i === 0 ? 0 : r.search[i - 1] === " " ? 1 : 2) + (r.d === state.active ? 0 : 0.5);
        scored.push([score, r]);
      }
      scored.sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name));
      items = scored.slice(0, 25).map((s) => s[1]);
      if (!items.length) list.append(el("li", "empty", "No matching sites"));
      items.forEach((r, i) => {
        const li = el("li");
        li.id = `opt-${i}`;
        li.setAttribute("role", "option");
        li.append(badge(r.d), el("span", "nm", r.name), el("span", "area", r.code));
        li.addEventListener("mousedown", (ev) => { ev.preventDefault(); choose(r); });
        list.append(li);
      });
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      highlight(items.length ? 0 : -1);
    });
    input.addEventListener("keydown", (ev) => {
      if (list.hidden) return;
      if (ev.key === "ArrowDown") { ev.preventDefault(); highlight(Math.min(active + 1, items.length - 1)); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); highlight(Math.max(active - 1, 0)); }
      else if (ev.key === "Enter" && active >= 0) { ev.preventDefault(); choose(items[active]); }
      else if (ev.key === "Escape") close();
    });
    input.addEventListener("blur", () => setTimeout(close, 100));
  }

  /* ---------- hover tooltip ---------- */
  function setupHover() {
    const tip = $("tooltip");
    map.on("mousemove", (e) => {
      const ids = layerIds(state.active);
      if (!map.getLayer(ids.site)) return;
      const f = map.queryRenderedFeatures(e.point, { layers: [ids.site] })[0];
      const row = f && state.byKey[state.active].byCode.get(f.properties.c);
      map.getCanvas().style.cursor = row ? "pointer" : "";
      if (!row) { tip.hidden = true; return; }
      tip.replaceChildren(el("div", "tt-name", row.name),
        el("div", "tt-sub", `${state.byKey[row.d].short} · watershed ${fmtKm2(row.wsKm2)} km²`));
      tip.hidden = false;
      const { width, height } = map.getContainer().getBoundingClientRect();
      const x = Math.min(e.point.x + 14, width - tip.offsetWidth - 8);
      const y = e.point.y + 14 + tip.offsetHeight > height ? e.point.y - tip.offsetHeight - 10 : e.point.y + 14;
      tip.style.left = `${x}px`; tip.style.top = `${y}px`;
    });
    map.getCanvas().addEventListener("mouseleave", () => { tip.hidden = true; });
  }

  function fromHash() {
    const m = location.hash.match(/^#(spa|sac|ramsar|sssi)\/(.+)$/);
    if (!m) return null;
    return state.byKey[m[1]] && state.byKey[m[1]].byCode.get(decodeURIComponent(m[2]));
  }

  function showStatus(msg) {
    const s = $("status");
    s.textContent = msg;
    s.hidden = !msg;
  }

  /* ---------- boot ---------- */
  async function main() {
    showStatus("Loading…");
    const [style] = await Promise.all([baseStyle(), loadIndex()]);
    renderTabs();
    renderDownloads();
    setupSearch();
    map = new maplibregl.Map({
      container: "map", style, bounds: ENGLAND, fitBoundsOptions: { padding: 20 },
      attributionControl: false, maxBounds: [[-12, 48], [6, 60]], dragRotate: false,
    });
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    map.addControl(new maplibregl.AttributionControl({
      compact: true,
      customAttribution: "© Natural England copyright. Contains OS data © Crown copyright and database right 2026. " +
        "Estuaries and coastal waters: © Environment Agency and Natural Resources Wales. Offshore areas: OSPAR. " +
        "1 m boundaries: EA LIDAR Composite DTM; culverts and bridges © OpenStreetMap contributors (ODbL), EA River Obstacles",
    }));
    map.on("style.load", addOverlays);
    map.on("load", () => {
      showStatus("");
      // start with the compact attribution collapsed (it covers small maps)
      document.querySelectorAll(".maplibregl-ctrl-attrib.maplibregl-compact-show")
        .forEach((n) => n.classList.remove("maplibregl-compact-show"));
      const row = fromHash();
      if (row) select(row, { updateHash: false });
    });
    map.on("click", (e) => {
      const ids = layerIds(state.active);
      const f = map.queryRenderedFeatures(e.point, { layers: [ids.site] })[0];
      const row = f && state.byKey[state.active].byCode.get(f.properties.c);
      if (row) select(row, { fit: false });
      drainsHere(e);
    });
    setupHover();
    $("show-all").addEventListener("change", (e) => { state.showAll = e.target.checked; applyVisibility(); });
    window.addEventListener("hashchange", () => { const r = fromHash(); if (r) select(r, { updateHash: false }); });
    dark.addEventListener("change", async () => map.setStyle(await baseStyle(), { diff: false }));
  }

  main().catch((err) => {
    console.error(err);
    showStatus(`Could not load the map data (${err.message}).`);
  });
})();
