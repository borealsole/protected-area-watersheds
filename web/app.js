/* Protected area watersheds – interactive map.
 * Data: data/index.json (attributes, bounding boxes) and data/tiles/<country>/<designation>/{z}/{x}/{y}.mvt
 * (vector layers "ws" = watersheds and "site" = site boundaries, property "c" = site code).
 * Each country's designation is its own layer ("england-sssi", "wales-sac", ...); the country
 * toggle chooses which countries' layers are shown and queried.
 * All data-derived text is inserted with textContent, never as HTML. */
(() => {
  "use strict";

  const BASEMAPS = {
    light: "https://tiles.openfreemap.org/styles/positron",
    dark: "https://tiles.openfreemap.org/styles/dark",
  };
  const GB = [[-8.7, 49.85], [2.1, 60.9]];
  const PRECISE_ZOOM = 9;

  const $ = (id) => document.getElementById(id);
  // a new element with a class and text (text, never HTML)
  const el = (tag, cls, text) => {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = text;
    return n;
  };
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  // a colour of the current theme, from style.css
  const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  // numbers as text: fixed decimals; and areas, with fewer decimals the larger they are
  const nf = (v, dp) => v.toLocaleString("en-GB", { minimumFractionDigits: dp, maximumFractionDigits: dp });
  const fmtKm2 = (v) => nf(v, v < 10 ? 2 : v < 1000 ? 1 : 0);
  const fmtHa = (v) => nf(v, v < 10 ? 2 : v < 1000 ? 1 : 0);

  // country: "all" or a country key; active: the designation key shown (spa, sac, ramsar, sssi)
  const state = { country: "all", active: "sssi", showAll: false, selected: null, marker: null,
    layers: [], byId: {}, countries: [], keys: [] };

  /* ---------- data ---------- */
  // read data/index.json into state: the layers, and every site with its attributes by layer and code
  async function loadIndex() {
    const res = await fetch("data/index.json");
    if (!res.ok) throw new Error(`index.json: HTTP ${res.status}`);
    const idx = await res.json();
    state.countries = idx.countries;
    const cname = Object.fromEntries(idx.countries.map((c) => [c.key, c.name]));
    for (const d of idx.designations) {
      const f = Object.fromEntries(d.fields.map((k, i) => [k, i]));
      d.countryName = cname[d.country];
      d.rows = d.sites.map((r) => ({
        d: d.id, code: r[f.code], name: r[f.name], siteHa: r[f.site_ha], wsKm2: r[f.ws_km2],
        viaSea: r[f.via_sea], clipped: r[f.clipped], wsBbox: r[f.ws_bbox], siteBbox: r[f.site_bbox],
        link: d.link && r[f.link_code] !== null ? d.link.prefix + encodeURIComponent(r[f.link_code]) : null,
        linkText: d.link ? d.link.text : null,
        estuaries: f.estuaries === undefined ? "" : r[f.estuaries],
        coastal: f.coastal_waters === undefined ? "" : r[f.coastal_waters],
        floodRivers: f.flood_rivers === undefined ? null : r[f.flood_rivers],
        localKm2: f.local_km2 === undefined ? null : r[f.local_km2],
      }));
      d.byCode = new Map(d.rows.map((r) => [r.code, r]));
      for (const r of d.rows) r.search = `${r.name} ${r.code}`.toLowerCase();
      // data extent: no tile requests outside it
      d.extent = d.rows.reduce((e, r) => [Math.min(e[0], r.wsBbox[0]), Math.min(e[1], r.wsBbox[1]),
        Math.max(e[2], r.wsBbox[2]), Math.max(e[3], r.wsBbox[3])], [180, 90, -180, -90]);
      state.byId[d.id] = d;
      if (!state.keys.some((k) => k.key === d.key)) state.keys.push({ key: d.key, short: d.short, label: d.label });
    }
    state.layers = idx.designations;
  }
  // a designation's colour; whether a layer's country is shown; the designation of a layer
  const colour = (key) => css(`--${key}`);
  const shown = (d) => state.country === "all" || d.country === state.country;
  const keyOf = (id) => state.byId[id].key;

  /* ---------- panel: countries ---------- */
  // the England / Wales / Scotland / All buttons
  function renderCountries() {
    const box = $("countries");
    box.replaceChildren();
    for (const c of [{ key: "all", name: "All" }, ...state.countries]) {
      const b = el("button", "tab country", c.name);
      b.type = "button";
      b.dataset.key = c.key;
      b.setAttribute("aria-pressed", String(c.key === state.country));
      b.addEventListener("click", () => setCountry(c.key, { fit: true }));
      box.append(b);
    }
  }

  // bounding box of a country's layers, or of all of them
  function countryExtent(key) {
    const ls = state.layers.filter((d) => key === "all" || d.country === key);
    return ls.reduce((e, d) => [Math.min(e[0], d.extent[0]), Math.min(e[1], d.extent[1]),
      Math.max(e[2], d.extent[2]), Math.max(e[3], d.extent[3])], [180, 90, -180, -90]);
  }

  // show one country or all; the selection is dropped if its country is now hidden
  function setCountry(key, { fit = false } = {}) {
    state.country = key;
    for (const b of $("countries").children) b.setAttribute("aria-pressed", String(b.dataset.key === key));
    if (state.selected && !shown(state.byId[state.selected.d])) select(null);
    renderTabs();
    applyVisibility();
    if (fit && map) map.fitBounds(key === "all" ? GB : bboxBounds(countryExtent(key)), { padding: 20, duration: 600 });
  }

  /* ---------- panel: tabs ---------- */
  // the designation buttons, with the number of sites shown for each
  function renderTabs() {
    const tabs = $("tabs");
    tabs.replaceChildren();
    for (const k of state.keys) {
      const b = el("button", "tab");
      b.type = "button";
      b.dataset.key = k.key;
      b.title = k.label;
      b.setAttribute("aria-pressed", String(k.key === state.active));
      const name = el("span", "name");
      const sw = el("span", "swatch");
      sw.style.setProperty("--c", `var(--${k.key})`);
      name.append(sw, document.createTextNode(k.short));
      const n = state.layers.filter((d) => d.key === k.key && shown(d)).reduce((a, d) => a + d.rows.length, 0);
      b.append(name, el("span", "count", n.toLocaleString("en-GB")));
      b.addEventListener("click", () => setActive(k.key));
      tabs.append(b);
    }
    $("show-all-label").textContent = `${shortOf(state.active)} watersheds`;
  }
  // a designation's short name, such as SAC
  const shortOf = (key) => state.keys.find((k) => k.key === key).short;

  /* ---------- panel: downloads ---------- */
  const fmtBytes = (b) => `${nf(b / 1e6, b < 1e7 ? 1 : 0)} MB`;
  // the table of files to download, one row per layer
  function renderDownloads() {
    const tbody = $("dl-rows");
    tbody.replaceChildren();
    for (const d of state.layers) {
      const tr = el("tr");
      const th = el("th", null);
      th.scope = "row";
      const badge = el("span", "badge", d.short);
      badge.style.setProperty("--c", `var(--${d.key})`);
      badge.title = `${d.label}, ${d.countryName}`;
      th.append(badge, " ", el("span", "country-name", d.countryName));
      tr.append(th);
      for (const f of d.downloads || []) {
        const td = el("td");
        const a = el("a", "btn dl", f.format);
        a.href = f.href;
        a.setAttribute("download", "");
        a.title = `${d.label} watersheds (${d.countryName}), ${f.format}, ${fmtBytes(f.bytes)}`;
        td.append(a, el("span", "size", fmtBytes(f.bytes)));
        tr.append(td);
      }
      tbody.append(tr);
    }
  }

  // choose the designation drawn on the map
  function setActive(key) {
    state.active = key;
    for (const b of $("tabs").children) b.setAttribute("aria-pressed", String(b.dataset.key === key));
    $("show-all-label").textContent = `${shortOf(key)} watersheds`;
    applyVisibility();
  }

  /* ---------- map ---------- */
  // a plain background, for when the basemap cannot be reached
  const FALLBACK_STYLE = () => ({
    version: 8, sources: {},
    layers: [{ id: "bg", type: "background", paint: { "background-color": dark.matches ? "#191919" : "#f2f2ee" } }],
  });

  // the basemap of the current theme, or the plain background after 6 seconds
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
  // names of the map layers made for one data layer (see addOverlays)
  const layerIds = (k) => ({
    wsHit: `${k}-ws-hit`, wsAll: `${k}-ws-all`, wsSel: `${k}-ws-sel`, wsSelLine: `${k}-ws-sel-line`,
    siteHit: `${k}-site-hit`, site: `${k}-site`, siteLine: `${k}-site-line`, siteSel: `${k}-site-sel`,
  });
  const NONE = ["==", ["get", "c"], "\u0000"];

  // add every data layer to the map, below the basemap's labels; runs again when the theme changes
  function addOverlays() {
    const style = map.getStyle();
    const firstSymbol = (style.layers || []).find((l) => l.type === "symbol");
    const before = firstSymbol ? firstSymbol.id : undefined;
    const ink = css("--ink");
    for (const d of state.layers) {
      const k = d.id, ids = layerIds(k), c = colour(d.key);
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

  // draw the active designation of the shown countries, and its watersheds if asked for
  function applyVisibility() {
    if (!map || !map.getLayer(layerIds(state.layers[0].id).site)) return;
    for (const d of state.layers) {
      const ids = layerIds(d.id), vis = shown(d), on = vis && d.key === state.active;
      map.setLayoutProperty(ids.site, "visibility", on ? "visible" : "none");
      map.setLayoutProperty(ids.siteLine, "visibility", on ? "visible" : "none");
      map.setLayoutProperty(ids.wsAll, "visibility", on && state.showAll ? "visible" : "none");
      // hidden countries are not queried for "what drains here"
      map.setLayoutProperty(ids.wsHit, "visibility", vis ? "visible" : "none");
      map.setLayoutProperty(ids.siteHit, "visibility", vis ? "visible" : "none");
    }
  }

  // draw the selected site and its watershed
  function applySelection() {
    if (!map || !map.getLayer(layerIds(state.layers[0].id).wsSel)) return;
    for (const d of state.layers) {
      const ids = layerIds(d.id);
      const f = state.selected && state.selected.d === d.id ? ["==", ["get", "c"], state.selected.code] : NONE;
      map.setFilter(ids.wsSel, f);
      map.setFilter(ids.wsSelLine, f);
      map.setFilter(ids.siteSel, f);
    }
  }

  /* ---------- selection ---------- */
  // select a site (null: none): draw it, move the map to it, describe it and put it in the address
  function select(row, { fit = true, updateHash = true } = {}) {
    state.selected = row;
    if (row) {
      const d = state.byId[row.d];
      if (!shown(d)) setCountry(d.country);
      if (d.key !== state.active) setActive(d.key);
      if (fit && map) map.fitBounds(bboxBounds(row.wsBbox), { padding: 40, maxZoom: 13, duration: 700 });
      if (updateHash) history.replaceState(null, "", `#${d.country}/${d.key}/${encodeURIComponent(row.code)}`);
    } else if (updateHash) {
      history.replaceState(null, "", location.pathname + location.search);
    }
    applySelection();
    renderSelected();
    if (row && window.matchMedia("(max-width: 760px)").matches)
      $("selected").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  // [west, south, east, north] as MapLibre bounds
  const bboxBounds = (b) => [[b[0], b[1]], [b[2], b[3]]];

  // the small coloured label of a designation
  function badge(id) {
    const d = state.byId[id];
    const b = el("span", "badge", d.short);
    b.style.setProperty("--c", `var(--${d.key})`);
    b.title = `${d.label}, ${d.countryName}`;
    return b;
  }

  // one figure of the site card
  function statBox(label, value, unit) {
    const box = el("div", "stat");
    const dd = el("dd", null, value);
    if (unit) { dd.append(" "); dd.append(el("small", null, unit)); }
    box.append(el("dt", null, label), dd);
    return box;
  }

  function siteLink(row) {
    // the site's page: Natural England's Designated Sites View (SSSIs use their DSV code, not
    // ref_code), NatureScot's SiteLink, or JNCC's page for Welsh SACs
    return row.link ? { href: row.link, text: row.linkText } : null;
  }

  // the card of the selected site: its figures, notes on rivers and tidal water, and links
  function renderSelected() {
    const box = $("selected");
    box.replaceChildren();
    const row = state.selected;
    box.hidden = !row;
    if (!row) return;
    const title = el("div", "card-title");
    title.append(el("h2", null, row.name), badge(row.d));
    const layer = state.byId[row.d];
    box.append(title, el("p", "code", `${layer.singular} · ${layer.countryName} · ${row.code}`));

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
    if (row.floodRivers !== null) {
      const li = el("li");
      const names = row.floodRivers ? row.floodRivers.split("; ") : [];
      const many = names.length > 1;
      li.append(el("span", "flag", "river floods site"),
        ` The national flood maps show ${many ? "these rivers" : names.length ? "this river" : "a nearby river"} `
        + `flooding much of the site, so ${many ? "their catchments are" : "its catchment is"} included`);
      if (names.length) li.append(": ", el("strong", null, names.join(", ")));
      li.append(`. Without ${many ? "them" : "it"} the watershed is ${fmtKm2(row.localKm2)} km².`);
      notes.append(li);
    }
    if (row.estuaries) {
      const li = el("li");
      li.append(el("span", "flag", "estuary"),
        ` Rivers reach the site through ${row.estuaries.includes(";") ? "these estuaries" : "this estuary"}: `,
        el("strong", null, row.estuaries.split("; ").join(", ")), ".");
      notes.append(li);
    }
    if (row.coastal) {
      const li = el("li");
      li.append(el("span", "flag", "coastal"),
        ` Water reaches the site through ${row.coastal.includes(";") ? "these coastal waters" : "this coastal water"}: `,
        el("strong", null, row.coastal.split("; ").join(", ")), ".");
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
  // list every shown site whose watershed holds the clicked point, smallest watershed first
  function drainsHere(e) {
    const ws = new Map(), inside = new Set();
    const vis = state.layers.filter(shown);
    const layersWs = vis.map((d) => layerIds(d.id).wsHit);
    const layersSite = vis.map((d) => layerIds(d.id).siteHit);
    for (const f of map.queryRenderedFeatures(e.point, { layers: layersWs })) {
      const row = state.byId[f.source].byCode.get(f.properties.c);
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
    const counts = state.keys.map((k) => [k.short, rows.filter((r) => keyOf(r.d) === k.key).length]).filter(([, n]) => n);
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
  // search by name or code: matches at the start of a name or word come first; works from the keyboard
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
      for (const d of state.layers) for (const r of d.rows) {
        const i = r.search.indexOf(q);
        if (i < 0) continue;
        const score = (i === 0 ? 0 : r.search[i - 1] === " " ? 1 : 2) + (d.key === state.active ? 0 : 0.5)
          + (shown(d) ? 0 : 0.25);
        scored.push([score, r]);
      }
      scored.sort((a, b) => a[0] - b[0] || a[1].name.localeCompare(b[1].name));
      items = scored.slice(0, 25).map((s) => s[1]);
      if (!items.length) list.append(el("li", "empty", "No matching sites"));
      items.forEach((r, i) => {
        const li = el("li");
        li.id = `opt-${i}`;
        li.setAttribute("role", "option");
        li.append(badge(r.d), el("span", "nm", r.name),
          el("span", "area", state.country === "all" ? state.byId[r.d].countryName : r.code));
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
  // name the site under the pointer
  function setupHover() {
    const tip = $("tooltip");
    map.on("mousemove", (e) => {
      const row = activeSiteAt(e.point);
      map.getCanvas().style.cursor = row ? "pointer" : "";
      if (!row) { tip.hidden = true; return; }
      tip.replaceChildren(el("div", "tt-name", row.name),
        el("div", "tt-sub", `${state.byId[row.d].short} · watershed ${fmtKm2(row.wsKm2)} km²`));
      tip.hidden = false;
      const { width, height } = map.getContainer().getBoundingClientRect();
      const x = Math.min(e.point.x + 14, width - tip.offsetWidth - 8);
      const y = e.point.y + 14 + tip.offsetHeight > height ? e.point.y - tip.offsetHeight - 10 : e.point.y + 14;
      tip.style.left = `${x}px`; tip.style.top = `${y}px`;
    });
    map.getCanvas().addEventListener("mouseleave", () => { tip.hidden = true; });
  }

  // the shown site (of the active designation) under a point, if any
  function activeSiteAt(point) {
    const ls = state.layers.filter((d) => shown(d) && d.key === state.active && map.getLayer(layerIds(d.id).site));
    if (!ls.length) return null;
    const f = map.queryRenderedFeatures(point, { layers: ls.map((d) => layerIds(d.id).site) })[0];
    return f ? state.byId[f.source].byCode.get(f.properties.c) : null;
  }

  // the site named in the address, if any
  function fromHash() {
    // #<country>/<designation>/<code>; links from before Wales and Scotland were added
    // (#<designation>/<code>) are England's
    const m = location.hash.match(/^#(?:(england|wales|scotland)\/)?(spa|sac|ramsar|sssi)\/(.+)$/);
    if (!m) return null;
    const d = state.byId[`${m[1] || "england"}-${m[2]}`];
    return d && d.byCode.get(decodeURIComponent(m[3]));
  }

  // a message over the map; an empty one hides it
  function showStatus(msg) {
    const s = $("status");
    s.textContent = msg;
    s.hidden = !msg;
  }

  /* ---------- boot ---------- */
  // load the data, build the panel, then the map
  async function main() {
    showStatus("Loading…");
    const [style] = await Promise.all([baseStyle(), loadIndex()]);
    renderCountries();
    renderTabs();
    renderDownloads();
    setupSearch();
    map = new maplibregl.Map({
      container: "map", style, bounds: GB, fitBoundsOptions: { padding: 20 },
      attributionControl: false, maxBounds: [[-16, 47], [8, 63]], dragRotate: false,
    });
    map.touchZoomRotate.disableRotation();
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    map.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-right");
    map.addControl(new maplibregl.AttributionControl({
      compact: true,
      customAttribution: "© Natural England copyright. © Natural Resources Wales. NatureScot (OGL). " +
        "Contains OS data © Crown copyright and database right 2026. " +
        "Estuaries and coastal waters: © Environment Agency, Natural Resources Wales and SEPA. " +
        "1 m boundaries: EA LIDAR Composite DTM, EA National LIDAR Programme, Welsh Government LiDAR, Scottish Public Sector LiDAR; culverts, bridges, roads, railways and waterways © OpenStreetMap contributors (ODbL), EA River Obstacles, SEPA obstacles to fish passage",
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
      const row = activeSiteAt(e.point);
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
