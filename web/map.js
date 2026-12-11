/* Kuari Pass Snow Watch — Map tab.
 * Esri basemaps + red campsite flags + the actual recent satellite pictures on top
 * (Sentinel-2 10 m and Sentinel-1 radar from Microsoft Planetary Computer, daily NOAA/NASA views
 * from NASA GIBS).
 * Depends on Leaflet 1.9.4 (vendored in /vendor/leaflet). Exposes window.SnowMap. */
(function () {
  "use strict";

  const ESRI = {
    imagery: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    topo: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
    labels: "https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}",
  };
  const ESRI_ATTR = 'Basemap © <a href="https://www.esri.com/" target="_blank" rel="noopener noreferrer">Esri</a>, Maxar, Earthstar Geographics, and the GIS User Community';
  const PC_TILE = "https://planetarycomputer.microsoft.com/api/data/v1/item/tiles/WebMercatorQuad/{z}/{x}/{y}@1x.jpg";
  const PC_TILE_PNG = PC_TILE.replace("@1x.jpg", "@1x.png");
  const PC_ATTR = 'Sentinel-2: contains modified Copernicus Sentinel data, via <a href="https://planetarycomputer.microsoft.com/" target="_blank" rel="noopener noreferrer">Microsoft Planetary Computer</a>';
  const S1_ATTR = 'Sentinel-1: contains modified Copernicus Sentinel data, terrain-corrected (RTC), via <a href="https://planetarycomputer.microsoft.com/" target="_blank" rel="noopener noreferrer">Microsoft Planetary Computer</a>';
  const GIBS_TILE = "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/{layer}/default/{date}/{matrix}/{z}/{y}/{x}.{ext}";
  const GIBS_ATTR = 'Daily view: <a href="https://earthdata.nasa.gov/gibs" target="_blank" rel="noopener noreferrer">NASA GIBS</a> (ESDIS)';
  // Only request satellite tiles around the trek (the Sentinel-2 tile 44RLU covers all of this).
  const OVERLAY_BOUNDS = [[30.25, 79.3], [30.73, 79.95]];
  const S2_ID_RE = /^S2[A-D]_MSIL2A_\d{8}T\d{6}_R\d{3}_T[0-9A-Z]{5}_\d{8}T\d{6}$/;
  const S1_ID_RE = /^S1[A-D]_IW_GRDH_1S[DS][VH]_\d{8}T\d{6}_\d{8}T\d{6}_\d{6}_[0-9A-F]{6}_rtc$/;
  const PREFIX_RE = /^(VIIRS_NOAA20|VIIRS_NOAA21|MODIS_Aqua|MODIS_Terra)$/;
  const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

  const st = {
    map: null,
    base: "imagery",
    baseLayer: null,
    overlayKey: null, // chosen by the user; null = default (newest Sentinel-2)
    overlayLayer: null,
    opacity: 1,
    showRoute: true,
    showPoints: true,
    flags: null,
    route: null,
    points: null,
    ctx: null,
    fitted: false,
  };

  const esc = (s) =>
    String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

  function flagIcon(selected) {
    const w = selected ? 34 : 26;
    const h = selected ? 44 : 34;
    // Red flag on a pole; the pole's foot is the exact campsite location.
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 26 34" aria-hidden="true">
      <ellipse cx="4" cy="32.5" rx="3.2" ry="1.3" fill="rgba(0,0,0,0.35)"/>
      <rect x="3" y="2" width="2.2" height="31" rx="1" fill="#2b2b2b"/>
      <path d="M5.2 3 L23 7.5 L5.2 13.5 Z" fill="#e0221b" stroke="#ffffff" stroke-width="1.2" stroke-linejoin="round"/>
    </svg>`;
    return L.divIcon({
      className: `flag-icon${selected ? " sel" : ""}`,
      html: svg,
      iconSize: [w, h],
      iconAnchor: [Math.round((4 / 26) * w), h - 1],
      tooltipAnchor: [Math.round(w * 0.55), -Math.round(h * 0.62)],
      popupAnchor: [Math.round(w * 0.3), -h],
    });
  }

  function makeBase(kind) {
    const opts = { maxZoom: 18, maxNativeZoom: 16, attribution: ESRI_ATTR };
    if (kind === "topo") return L.tileLayer(ESRI.topo, opts);
    return L.layerGroup([L.tileLayer(ESRI.imagery, opts), L.tileLayer(ESRI.labels, { maxZoom: 18, maxNativeZoom: 16, opacity: 0.9 })]);
  }

  /** Overlay options built from the satellite payload: newest Sentinel-2 scenes + the latest daily view. */
  function overlayOptions(sat) {
    const fmt = (st.ctx && st.ctx.fmtDate) || ((d) => d);
    const out = [];
    for (const sc of (sat && sat.sentinel2) || []) {
      if (!S2_ID_RE.test(sc.id || "") || !DATE_RE.test(sc.date || "")) continue;
      const when = fmt(sc.date);
      const cloud = sc.region && isFinite(sc.region.cloud_pct) ? Math.round(sc.region.cloud_pct) : null;
      const sky = sc.clear ? " · cloud-free" : cloud !== null ? ` · ${cloud}% cloud` : "";
      const extra = { kind: "s2", item: sc.id, date: sc.date, when, clear: Boolean(sc.clear), cloud, group: "Sentinel-2 (sharp, needs clear sky)" };
      out.push({ ...extra, key: `s2:${sc.id}:photo`, label: `Sentinel-2 · ${when} · natural colour${sky}`, mode: "photo" });
      out.push({ ...extra, key: `s2:${sc.id}:snow`, label: `Sentinel-2 · ${when} · snow in blue${sky}`, mode: "snow" });
    }
    for (const sc of (sat && sat.sentinel1) || []) {
      if (!S1_ID_RE.test(sc.id || "") || !DATE_RE.test(sc.date || "")) continue;
      const when = fmt(sc.date);
      const group = "Sentinel-1 radar (sees through cloud)";
      const extra = { kind: "s1", item: sc.id, date: sc.date, when, pass: sc.pass, group };
      if (sc.snow_url && sc.wet_snow) {
        out.push({ ...extra, key: `s1:${sc.id}:wet`, label: `Sentinel-1 · ${when} · wet snow in blue`, mode: "wet", url: sc.snow_url, refWhen: sc.reference ? fmt(sc.reference.date) : "" });
      }
      out.push({ ...extra, key: `s1:${sc.id}:radar`, label: `Sentinel-1 · ${when} · radar picture`, mode: "radar" });
    }
    const days = ((sat && sat.daily) || []).filter((d) => d.available && PREFIX_RE.test(d.satellite || "") && DATE_RE.test(d.date || ""));
    const latest = days[days.length - 1];
    if (latest) {
      const when = fmt(latest.date);
      const group = "Daily view (blurry, every day)";
      out.push({ key: `gibs:${latest.satellite}:${latest.date}:photo`, label: `Daily view · ${when} · ${latest.satellite_label || latest.satellite} (≈375 m)`, kind: "gibs", prefix: latest.satellite, date: latest.date, mode: "photo", when, group });
      out.push({ key: `gibs:${latest.satellite}:${latest.date}:snow`, label: `Daily snow map · ${when} (500 m)`, kind: "gibs", prefix: latest.satellite, date: latest.date, mode: "snow", when, group });
    }
    return out;
  }

  function makeOverlay(opt) {
    if (!opt) return null;
    if (opt.kind === "s2") {
      const q = opt.mode === "snow"
        ? `?collection=sentinel-2-l2a&item=${encodeURIComponent(opt.item)}&assets=B11&assets=B08&assets=B04&nodata=0&rescale=1000,5000`
        : `?collection=sentinel-2-l2a&item=${encodeURIComponent(opt.item)}&assets=visual&asset_bidx=visual%7C1,2,3&nodata=0`;
      return L.tileLayer(PC_TILE + q, {
        bounds: OVERLAY_BOUNDS, minZoom: 8, maxZoom: 18, maxNativeZoom: 14, attribution: PC_ATTR, opacity: st.opacity,
      });
    }
    if (opt.kind === "s1" && opt.mode === "wet") {
      // Our own wet-snow map, computed for exactly the Sentinel-2 view box.
      const b = st.ctx.satellite.s2_box;
      // In its own pane under the trail and flags (image overlays otherwise share the trail's pane).
      return L.imageOverlay(opt.url, [[b.min_lat, b.min_lon], [b.max_lat, b.max_lon]], { attribution: S1_ATTR, opacity: st.opacity, pane: "satPane" });
    }
    if (opt.kind === "s1") {
      const q = `?collection=sentinel-1-rtc&item=${encodeURIComponent(opt.item)}&expression=10*log10(vv)&asset_as_band=true&rescale=-25,5&resampling=average`;
      return L.tileLayer(PC_TILE_PNG + q, {
        bounds: OVERLAY_BOUNDS, minZoom: 8, maxZoom: 18, maxNativeZoom: 14, attribution: S1_ATTR, opacity: st.opacity,
      });
    }
    const photo = opt.mode === "photo";
    return L.tileLayer(GIBS_TILE, {
      layer: `${opt.prefix}_${photo ? "CorrectedReflectance_TrueColor" : "NDSI_Snow_Cover"}`,
      date: opt.date,
      matrix: photo ? "GoogleMapsCompatible_Level9" : "GoogleMapsCompatible_Level8",
      ext: photo ? "jpg" : "png",
      maxZoom: 18, maxNativeZoom: photo ? 9 : 8, bounds: OVERLAY_BOUNDS, attribution: GIBS_ATTR, opacity: st.opacity,
    });
  }

  function setBase(kind) {
    st.base = kind;
    if (st.baseLayer) st.map.removeLayer(st.baseLayer);
    st.baseLayer = makeBase(kind).addTo(st.map);
    st.baseLayer.bringToBack?.();
    if (st.overlayLayer) st.overlayLayer.bringToFront?.();
  }

  function setOverlay(key) {
    st.overlayKey = key;
    if (st.overlayLayer) {
      st.map.removeLayer(st.overlayLayer);
      st.overlayLayer = null;
    }
    const opt = overlayOptions(st.ctx.satellite).find((o) => o.key === key);
    st.overlayLayer = makeOverlay(opt);
    if (st.overlayLayer) st.overlayLayer.addTo(st.map);
    renderLegend();
  }

  const fmtKm = (km) => `${Number(km).toFixed(1)} km`;
  const fmtM = (m) => `${Math.round(m).toLocaleString("en-IN")} m`;

  /** The recorded GPS trek: each track drawn with a dark casing so it shows on any picture. */
  function trailLayer(trail) {
    const group = L.layerGroup();
    for (const t of trail.tracks) {
      const title = `${t.main ? "Main trail" : esc(t.label)} · ${fmtKm(t.length_km)} · ${fmtM(t.min_ele_m)} to ${fmtM(t.max_ele_m)}`;
      for (const line of t.lines || []) {
        const pts = line.filter((p) => Array.isArray(p) && isFinite(p[0]) && isFinite(p[1])).map((p) => [p[0], p[1]]);
        if (pts.length < 2) continue;
        group.addLayer(L.polyline(pts, { color: "#1b1b1b", weight: 6, opacity: 0.55, interactive: false }));
        group.addLayer(L.polyline(pts, { color: "#ffd23f", weight: 3.2, opacity: 1 }).bindTooltip(title, { sticky: true, className: "trail-tip" }));
      }
    }
    return group;
  }

  function pointsLayer(trail) {
    const group = L.layerGroup();
    for (const w of trail.waypoints || []) {
      if (!isFinite(w.lat) || !isFinite(w.lon)) continue;
      const text = `<b>${esc(w.name)}</b>${isFinite(w.ele_m) ? ` <span class="flag-elev">${esc(fmtM(w.ele_m))}</span>` : ""}`;
      group.addLayer(
        L.circleMarker([w.lat, w.lon], { radius: 4, color: "#1b1b1b", weight: 1.5, fillColor: "#ffffff", fillOpacity: 1 })
          .bindTooltip(text, { direction: "top", offset: [0, -4], className: "trail-tip" })
          .bindPopup(`<div class="pop">${text}<div class="pop-sub">Point on the recorded GPS track</div></div>`, { maxWidth: 220 })
      );
    }
    return group;
  }

  function drawFlags() {
    const { camps, selectedId } = st.ctx;
    if (st.flags) st.map.removeLayer(st.flags);
    if (st.route) st.map.removeLayer(st.route);
    if (st.points) st.map.removeLayer(st.points);
    st.flags = L.layerGroup();
    camps.forEach((c) => {
      const sel = c.id === selectedId;
      const m = L.marker([c.lat, c.lon], { icon: flagIcon(sel), title: c.name, zIndexOffset: sel ? 1000 : 0, riseOnHover: true });
      m.bindTooltip(`${esc(c.short)} <span class="flag-elev">${esc(c.elev)}</span>`, {
        permanent: true, direction: "right", className: `flag-label${sel ? " sel" : ""}`, opacity: 1,
      });
      m.bindPopup(c.popupHtml, { maxWidth: 260 });
      st.flags.addLayer(m);
    });
    st.flags.addTo(st.map);
    if (st.ctx.trail) {
      st.route = trailLayer(st.ctx.trail);
      st.points = pointsLayer(st.ctx.trail);
    } else {
      // No GPS track: campsites in itinerary order (straight lines between camps, not the walking trail)
      const order = st.ctx.routeOrder || [];
      const pts = order.map((id) => camps.find((c) => c.id === id)).filter(Boolean).map((c) => [c.lat, c.lon]);
      st.route = L.polyline(pts, { color: "#ffd23f", weight: 2.5, opacity: 0.95, dashArray: "6 6", interactive: false });
      st.points = null;
    }
    if (st.showRoute) st.route.addTo(st.map);
    if (st.points && st.showPoints) st.points.addTo(st.map);
  }

  function renderControls() {
    const box = document.getElementById("mapControls");
    const opts = overlayOptions(st.ctx.satellite);
    // Default: the latest cloud-free Sentinel-2 scene with snow in blue; else the newest Sentinel-2, else anything.
    const preferred = (
      opts.find((o) => o.kind === "s2" && o.mode === "snow" && o.clear) ||
      opts.find((o) => o.kind === "s2" && o.mode === "snow") ||
      opts[0] ||
      {}
    ).key || "";
    if (st.overlayKey === null && opts.length) st.overlayKey = preferred;
    if (st.overlayKey && !opts.find((o) => o.key === st.overlayKey)) st.overlayKey = preferred;
    const loading = !st.ctx.satellite;
    box.innerHTML = `
      <div class="ctl"><span class="ctl-label">Base map</span>
        <div class="seg"><button class="seg-btn ${st.base === "imagery" ? "active" : ""}" data-base="imagery" type="button">Esri satellite</button><button class="seg-btn ${st.base === "topo" ? "active" : ""}" data-base="topo" type="button">Esri topographic</button></div></div>
      <label class="ctl"><span class="ctl-label">Recent satellite picture on top</span>
        <select id="mapOverlay" ${loading ? "disabled" : ""}>
          <option value="">None (base map only)</option>
          ${[...new Set(opts.map((o) => o.group))].map((g) => `<optgroup label="${esc(g)}">${opts.filter((o) => o.group === g)
            .map((o) => `<option value="${esc(o.key)}" ${o.key === st.overlayKey ? "selected" : ""}>${esc(o.label)}</option>`).join("")}</optgroup>`).join("")}
        </select>${loading ? `<span class="fine">Loading satellite pictures…</span>` : ""}</label>
      <label class="ctl"><span class="ctl-label">Picture opacity <b id="mapOpacityVal">${Math.round(st.opacity * 100)}%</b></span>
        <input id="mapOpacity" type="range" min="0" max="100" step="5" value="${Math.round(st.opacity * 100)}"></label>
      <label class="ctl check"><input id="mapRoute" type="checkbox" ${st.showRoute ? "checked" : ""}> ${st.ctx.trail ? "Trek route (GPS)" : "Campsite order"}</label>
      ${st.ctx.trail ? `<label class="ctl check"><input id="mapPoints" type="checkbox" ${st.showPoints ? "checked" : ""}> Trail points</label>` : ""}`;
    box.querySelectorAll("[data-base]").forEach((b) => b.addEventListener("click", () => {
      setBase(b.dataset.base);
      // A fully opaque satellite picture would hide the topographic map: let it show through.
      if (b.dataset.base === "topo" && st.overlayLayer && st.opacity > 0.6) {
        st.opacity = 0.5;
        st.overlayLayer.setOpacity(st.opacity);
      }
      renderControls();
    }));
    const sel = document.getElementById("mapOverlay");
    sel.addEventListener("change", () => setOverlay(sel.value));
    const op = document.getElementById("mapOpacity");
    op.addEventListener("input", () => {
      st.opacity = Number(op.value) / 100;
      document.getElementById("mapOpacityVal").textContent = `${op.value}%`;
      if (st.overlayLayer) st.overlayLayer.setOpacity(st.opacity);
    });
    document.getElementById("mapRoute").addEventListener("change", (e) => {
      st.showRoute = e.target.checked;
      if (st.showRoute) st.route.addTo(st.map);
      else st.map.removeLayer(st.route);
    });
    document.getElementById("mapPoints")?.addEventListener("change", (e) => {
      st.showPoints = e.target.checked;
      if (!st.points) return;
      if (st.showPoints) st.points.addTo(st.map);
      else st.map.removeLayer(st.points);
    });
  }

  /** ", the latest cloud-free picture (newer: Thu 11 Dec, 100% cloud)" or ", 40% cloud over the trek". */
  function s2Sky(opt) {
    if (!opt.clear) return opt.cloud !== null ? `, ${opt.cloud}% cloud over the trek` : "";
    const fmt = (st.ctx && st.ctx.fmtDate) || ((d) => d);
    const newer = ((st.ctx.satellite && st.ctx.satellite.sentinel2) || []).filter((sc) => sc.date > opt.date);
    if (!newer.length) return ", the latest picture and cloud-free";
    if (newer.some((sc) => sc.clear)) return ", cloud-free";
    const cloudy = newer.map((sc) => `${fmt(sc.date)}${sc.region ? `, ${Math.round(sc.region.cloud_pct)}% cloud` : ""}`);
    return `, the latest cloud-free picture (newer: ${esc(cloudy.join("; "))})`;
  }

  function renderLegend() {
    const el = document.getElementById("mapLegend");
    const opt = overlayOptions(st.ctx.satellite).find((o) => o.key === st.overlayKey);
    let what = "Showing the Esri base map only. Esri's satellite base map is a mosaic of older pictures, so it does not show today's snow.";
    if (opt && opt.kind === "s2" && opt.mode === "photo") what = `Showing the real Sentinel-2 picture from <b>${esc(opt.when)}</b> (10 m)${s2Sky(opt)}. Snow and cloud both look white. Slide the opacity down to compare with the older Esri base map.`;
    if (opt && opt.kind === "s2" && opt.mode === "snow") what = `Showing Sentinel-2 from <b>${esc(opt.when)}</b>${s2Sky(opt)}, with <span class="sw-inline" style="background:#22e0ff"></span> snow in bright blue, cloud white, forest green and bare ground brown.`;
    if (opt && opt.kind === "s1" && opt.mode === "wet") what = `Showing <span class="sw-inline" style="background:#2563eb"></span> wet (melting) snow found by Sentinel-1 radar on <b>${esc(opt.when)}</b>${opt.refWhen ? `, compared with a snow-free pass on ${esc(opt.refWhen)}` : ""}. Radar sees through cloud but not dry, powdery snow, so no blue does not mean no snow.`;
    if (opt && opt.kind === "s1" && opt.mode === "radar") what = `Showing the Sentinel-1 radar picture from <b>${esc(opt.when)}</b> (${opt.pass === "morning" ? "early-morning" : "evening"} pass, through any cloud). Bright = rough ground or slopes facing the satellite; dark = smooth ground, water or wet snow.`;
    if (opt && opt.kind === "gibs" && opt.mode === "photo") what = `Showing the daily NASA/NOAA picture from <b>${esc(opt.when)}</b>. It is blurry (about 375 m) but taken every day.`;
    if (opt && opt.kind === "gibs" && opt.mode === "snow") what = `Showing the daily snow map from <b>${esc(opt.when)}</b>: yellow to red squares (500 m) are snow the satellite could see. No colour means no snow <i>or</i> hidden by cloud.`;
    el.innerHTML = `<span><svg width="14" height="18" viewBox="0 0 26 34" aria-hidden="true"><rect x="3" y="2" width="2.2" height="31" fill="#2b2b2b"/><path d="M5.2 3 L23 7.5 L5.2 13.5 Z" fill="#e0221b"/></svg> Campsite (click for details)</span>
      ${st.ctx.trail
        ? `<span><i class="route-key trail"></i> Trek route: recorded GPS track (hover for distance and height)</span>
      <span><i class="point-key"></i> Trail point: water, viewpoints, landmarks (tap for name)</span>`
        : `<span><i class="route-key"></i> Campsite order (straight lines, not the walking trail)</span>`}
      <p class="fine">${what}</p>`;
  }

  function init() {
    st.map = L.map("snowMap", { zoomControl: true, attributionControl: true, scrollWheelZoom: true, worldCopyJump: false });
    L.control.scale({ metric: true, imperial: false }).addTo(st.map);
    st.map.createPane("satPane").style.zIndex = 350; // above base map and tiles, below the trail and flags
    setBase(st.base);
    st.map.on("popupopen", (e) => {
      const el = e.popup.getElement();
      el?.querySelectorAll("[data-select-camp]").forEach((b) =>
        b.addEventListener("click", () => st.ctx.onSelect(b.dataset.selectCamp, b.dataset.tab || null))
      );
    });
  }

  /** ctx: { camps:[{id,name,short,elev,lat,lon,popupHtml}], selectedId, routeOrder:[ids], satellite, onSelect(id, tab) } */
  function render(ctx) {
    if (typeof L === "undefined") {
      document.getElementById("snowMap").innerHTML = `<p class="empty-note">The map library didn't load.</p>`;
      return;
    }
    const firstTime = !st.map;
    st.ctx = ctx;
    if (firstTime) init();
    renderControls();
    drawFlags();
    const wanted = st.overlayKey || "";
    const current = st.overlayLayer ? st.overlayKey : "";
    if (wanted !== current || (wanted && !st.overlayLayer)) setOverlay(wanted);
    else renderLegend();
    st.map.invalidateSize();
    if (!st.fitted) {
      st.map.fitBounds(L.latLngBounds(ctx.camps.map((c) => [c.lat, c.lon])).pad(0.35), { maxZoom: 13 });
      st.fitted = true;
    }
  }

  function focus(lat, lon) {
    if (st.map) st.map.panTo([lat, lon]);
  }

  window.SnowMap = { render, focus, invalidate: () => st.map && st.map.invalidateSize() };
})();
