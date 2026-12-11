/* Kuari Pass Snow Watch — snow forecast page.
 * Turns the multi-model /api/status payload into a Snowiest-style forecast (models x days),
 * recent snowfall (model estimates), hourly charts, conditions and a satellite check. */

const MODEL_META = {
  ecmwf_ifs025: { short: "ECMWF", origin: "European · 25 km", order: 1 },
  ecmwf_ifs: { short: "ECMWF 9 km", origin: "European · sharper", order: 2 },
  ecmwf_aifs025_single: { short: "ECMWF AI", origin: "European · AI model", order: 3 },
  gfs_seamless: { short: "GFS", origin: "American", order: 4 },
  gem_seamless: { short: "GEM", origin: "Canadian", order: 5 },
  jma_seamless: { short: "JMA", origin: "Japanese", order: 6 },
  icon_seamless: { short: "ICON", origin: "German", order: 7 },
  meteofrance_seamless: { short: "Météo-France", origin: "French", order: 8 },
  google_weathernext3_ensemble_mean: { short: "WeatherNext 3", origin: "Google · AI model", order: 9 },
  google_weathernext2_ensemble_mean: { short: "WeatherNext 2", origin: "Google · AI, older", order: 10 },
};
const TABS = ["forecast", "hourly", "conditions", "satellite", "map"];
const ROUTE_ORDER = ["karchi_base", "akhrotghetta_gulling", "khullara", "kuari_pass_summit", "tali", "gorson_auli"];
const FULL_DAY_HOURS = 20; // a model "covers" a day when it has at least 20 of its 24 hours
const IST_OFFSET_MS = 5.5 * 3600 * 1000;
// Hosted copy (GitHub Pages): config.js sets SNOW_WATCH_STATIC and the data are plain files.
const STATIC = window.SNOW_WATCH_STATIC || null;
const API = STATIC
  ? { status: "data/status.json", satellite: "data/satellite.json" }
  : { status: "api/status", satellite: "api/satellite" };

const state = {
  data: null,
  campId: new URLSearchParams(location.search).get("camp") || "khullara",
  tables: { fc: { metric: "snow", rain: false }, past: { metric: "snow", rain: false } },
  view: null,
  satellite: null, // { status, payload } from /api/satellite
  satelliteLoading: false,
};

/* ---------------- helpers ---------------- */
const $ = (id) => document.getElementById(id);
const esc = (s) =>
  String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const isNum = (x) => typeof x === "number" && !Number.isNaN(x);
const mean = (arr) => {
  const v = arr.filter(isNum);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
const sum = (arr) => arr.filter(isNum).reduce((a, b) => a + b, 0);
const minOf = (arr) => {
  const v = arr.filter(isNum);
  return v.length ? Math.min(...v) : null;
};
const maxOf = (arr) => {
  const v = arr.filter(isNum);
  return v.length ? Math.max(...v) : null;
};
const uniqueSorted = (arr) => [...new Set(arr)].sort();
const median = (arr) => {
  const v = arr.filter(isNum).sort((a, b) => a - b);
  if (!v.length) return null;
  const m = Math.floor(v.length / 2);
  return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
};
/** Only http(s) links from data become hrefs; anything else falls back. */
function safeHref(u, fallback = "https://mausam.imd.gov.in/dehradun/") {
  try {
    const x = new URL(String(u || ""), location.href);
    return x.protocol === "https:" || x.protocol === "http:" ? x.href : fallback;
  } catch {
    return fallback;
  }
}
/** Rain vs snow for one day, comparing like with like: snow cm -> water mm (Open-Meteo: 0.7 cm per mm). */
function precipType(a) {
  if (!a || !a.n) return null;
  const rain = a.rain || 0;
  const snowWater = (a.snow || 0) / 0.7;
  const total = rain + snowWater;
  if (total < 1) return "dry";
  if (snowWater >= 0.7 * total) return "snow";
  if (rain >= 0.7 * total) return "rain";
  return "mix";
}
const shortName = (c) => c.name.split(" / ")[0].replace(" Campsite", "").replace(" Forest Camp", "");
const NUM_WORDS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"];
const numWord = (n) => NUM_WORDS[n] || String(n);

function fmtCm(v) {
  if (!isNum(v)) return "—";
  if (v < 0.05) return "0";
  return v < 10 ? v.toFixed(1).replace(/\.0$/, "") : Math.round(v).toString();
}
/** Rain (and IMD's measured water) is in mm, snow in cm, as weather services report them. */
const fmtMm = fmtCm;
const UNITS_NOTE = "Snow in cm, rain in mm (as IMD reports it). The water in 1 mm of rain would make about 0.7 cm of fresh snow.";
function fmtDeg(v) {
  if (!isNum(v)) return "—";
  const r = Math.round(v);
  return `${r < 0 ? "−" : ""}${Math.abs(r)}°`;
}
function istNowKey() {
  // "YYYY-MM-DDTHH" in India time, matching the forecast timestamps.
  return new Date(Date.now() + IST_OFFSET_MS).toISOString().slice(0, 13);
}
const todayKey = () => istNowKey().slice(0, 10);
const addDays = (dateStr, n) => new Date(Date.parse(`${dateStr}T12:00:00Z`) + n * 86400000).toISOString().slice(0, 10);
function dayLabel(dateStr, opts = {}) {
  const d = new Date(`${dateStr}T12:00:00Z`);
  const wd = d.toLocaleDateString("en-IN", { weekday: "short", timeZone: "UTC" });
  const dm = d.toLocaleDateString("en-IN", { day: "numeric", month: "short", timeZone: "UTC" });
  if (opts.todayAware && dateStr === todayKey()) return opts.short ? "Today" : `Today, ${dm}`;
  if (opts.dateOnly) return dm;
  return opts.short ? wd : `${wd} ${dm}`;
}
function longDate(dateStr) {
  const d = new Date(`${dateStr}T12:00:00Z`);
  return d.toLocaleDateString("en-IN", { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });
}
function daysAgo(dateStr) {
  const diff = Math.round((Date.parse(`${todayKey()}T00:00:00Z`) - Date.parse(`${dateStr}T00:00:00Z`)) / 86400000);
  if (diff === 0) return "today";
  if (diff === 1) return "yesterday";
  return `${diff} days ago`;
}
function snowWords(cm) {
  if (cm < 0.05) return "no snow";
  if (cm < 0.5) return "a dusting";
  if (cm < 5) return "light snow";
  if (cm < 15) return "moderate snow";
  return "heavy snow";
}
function weatherIcon(code, snowCm, rainMm = 0) {
  // Decide by the amounts (snow converted to water), not by the "worst" weather code across models.
  const kind = precipType({ n: 1, snow: snowCm, rain: rainMm });
  if (kind === "rain") return "🌧️";
  if (kind === "mix") return "🌨️🌧️";
  if (kind === "snow" || snowCm >= 0.5) return "🌨️";
  if (!isNum(code)) return "·";
  if (code >= 51) return "☁️"; // a model hints at a shower; the average is ~nothing
  if (code === 0) return "☀️";
  if (code <= 2) return "🌤️";
  if (code === 3) return "☁️";
  if (code === 45 || code === 48) return "🌫️";
  if ((code >= 71 && code <= 77) || code === 85 || code === 86) return "🌨️";
  if (code >= 95) return "⛈️";
  if (code >= 51) return "🌧️";
  return "⛅";
}
function roundedTopBar(x, y, w, h, r = 4) {
  if (h <= 0) return "";
  const rr = Math.min(r, h, w / 2);
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`;
}
function niceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}
/** Chart width: the container's real pixel width (text never shrinks), widened so each column gets `minCol` px. */
function chartWidth(el, cols = 0, minCol = 0, pad = 60) {
  const box = el.closest(".chart-scroll") || el;
  const w = Math.round(box.clientWidth || 900);
  return Math.max(240, w, cols * minCol + pad);
}
const svgOpen = (W, H, label) =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(label)}">`;

/* ---------------- tooltip ---------------- */
const tip = $("tooltip");
function showTip(html, ev) {
  tip.innerHTML = html;
  tip.hidden = false;
  const pad = 14;
  const rect = tip.getBoundingClientRect();
  let x = ev.clientX + pad;
  let y = ev.clientY + pad;
  if (x + rect.width > window.innerWidth - 8) x = ev.clientX - rect.width - pad;
  if (y + rect.height > window.innerHeight - 8) y = ev.clientY - rect.height - pad;
  tip.style.left = `${Math.max(8, x)}px`;
  tip.style.top = `${Math.max(8, y)}px`;
}
function hideTip() {
  tip.hidden = true;
}
const tipRows = (rows) =>
  rows.map((r) => `<div class="tt-r${r.strong ? " strong" : ""}"><span>${esc(r.label)}</span><b>${esc(r.value)}</b></div>`).join("");
function bindTip(el, htmlFn) {
  const h = (ev) => showTip(htmlFn(), ev);
  el.addEventListener("pointermove", h);
  el.addEventListener("pointerdown", h);
  // On touch screens the pointer "leaves" as soon as the finger lifts: keep the tip until the next tap elsewhere.
  el.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") hideTip(); });
}
document.addEventListener("pointerdown", (ev) => {
  if (!ev.target.closest?.(".hit, .overlay")) hideTip();
});

/* ---------------- derive ---------------- */
function isComplete(day, idx, key) {
  if (!day) return false;
  if (day.hours_covered === undefined) return isNum(day.snowfall_sum_cm); // snapshots saved before this field existed
  if (day.hours_covered >= FULL_DAY_HOURS) return true;
  // Practice scenarios start at the current hour, so today is partial by design.
  return key === "daily" && idx === 0 && day.hours_covered > 0;
}

function buildTable(models, dates, key) {
  const rows = models.map((m) => {
    const byDate = Object.fromEntries((m.mf[key] || []).map((d) => [d.date, d]));
    const cells = dates.map((d, i) => (isComplete(byDate[d], i, key) ? byDate[d] : null));
    const got = cells.filter(Boolean);
    return {
      m,
      cells,
      days: got.length,
      snow: sum(got.map((c) => c.snowfall_sum_cm)),
      rain: sum(got.map((c) => c.rain_sum_mm)),
      tmin: minOf(got.map((c) => c.temp_min_c)),
      tmax: maxOf(got.map((c) => c.temp_max_c)),
    };
  });
  const avg = dates.map((date, i) => {
    const per = rows.map((r) => ({ m: r.m, v: r.cells[i] }));
    const have = per.filter((p) => p.v);
    if (!have.length) return { date, n: 0, per };
    const snows = have.map((p) => p.v.snowfall_sum_cm ?? 0);
    // Snow depth: use the median and leave out a model far above the others (e.g. a grid square
    // that sits on a glacier reports metres of permanent snow), so one model can't drive the answer.
    const depthPer = have.filter((p) => isNum(p.v.snow_depth_end_cm)).map((p) => ({ m: p.m, d: p.v.snow_depth_end_cm }));
    const mid = median(depthPer.map((x) => x.d));
    const keep = depthPer.filter((x) => mid === null || x.d <= mid * 3 + 30);
    const depths = keep.map((x) => x.d);
    const codes = have.map((p) => p.v.weather_code).filter(isNum);
    return {
      date,
      n: have.length,
      per,
      snow: mean(snows) ?? 0,
      lo: Math.min(...snows),
      hi: Math.max(...snows),
      rain: mean(have.map((p) => p.v.rain_sum_mm)),
      tmin: mean(have.map((p) => p.v.temp_min_c)),
      tmax: mean(have.map((p) => p.v.temp_max_c)),
      feelsMin: mean(have.map((p) => p.v.apparent_temp_min_c)),
      depth: median(depths),
      depthLo: minOf(depths),
      depthHi: maxOf(depths),
      depthModels: depths.length,
      depthOutliers: depthPer.filter((x) => !keep.includes(x)),
      freezeMin: mean(have.map((p) => p.v.freezing_level_min_m)),
      code: codes.length ? Math.max(...codes) : null,
    };
  });
  const avail = avg.filter((a) => a.n > 0);
  return { key, dates, rows, avg, total: sum(avail.map((a) => a.snow)), days: avail.length };
}

function buildHours(models) {
  const maps = models.map((m) => ({ m, map: new Map((m.mf.hourly || []).map((p) => [p.timestamp.slice(0, 13), p])) }));
  const keys = uniqueSorted(maps.flatMap((x) => [...x.map.keys()]));
  let start = keys.findIndex((k) => k >= istNowKey());
  if (start < 0) start = 0;
  return keys.slice(start, start + 72).map((k) => {
    const per = maps.map((x) => ({ m: x.m, p: x.map.get(k) || null }));
    const snows = per.map((x) => x.p?.snowfall_cm);
    const temps = per.map((x) => x.p?.temperature_c).filter(isNum);
    return {
      key: k,
      snow: mean(snows) ?? 0,
      temp: mean(temps),
      tlo: minOf(temps),
      thi: maxOf(temps),
      feels: mean(per.map((x) => x.p?.apparent_temperature_c)),
      per,
    };
  });
}

function deriveView(report) {
  const models = Object.entries(report.models || {})
    .filter(([, m]) => m.status === "ok" || m.status === "simulated")
    .map(([id, m]) => ({ id, meta: MODEL_META[id] || { short: m.model_label || id, origin: "", order: 9 }, mf: m }))
    .sort((a, b) => a.meta.order - b.meta.order);
  const fcDates = uniqueSorted(models.flatMap((m) => (m.mf.daily || []).map((d) => d.date))).slice(0, 15);
  const pastDates = uniqueSorted(models.flatMap((m) => (m.mf.past_daily || []).map((d) => d.date))).slice(-7);
  return {
    site: report.campsite,
    report,
    models,
    fc: buildTable(models, fcDates, "daily"),
    past: buildTable(models, pastDates, "past_daily"),
    hours: buildHours(models),
  };
}

/* ---------------- header ---------------- */
function renderHeader(v) {
  const c = v.site;
  const exposure = { valley: "valley", forest: "forest camp", meadow: "alpine meadow", ridge: "exposed ridge" }[c.exposure] || c.exposure;
  $("campTitle").textContent = shortName(c);
  $("campSub").textContent = `${c.itinerary_day} of the Kuari Pass trek · ${c.elevation_m.toLocaleString("en-IN")} m (${c.elevation_ft.toLocaleString("en-IN")} ft) · ${exposure}`;
  document.title = `${shortName(c)} snow forecast · Kuari Pass Snow Watch`;
  $("readTitle").textContent = `Reading ${shortName(c)}'s snow forecast`;

  const reports = state.data?.campsites || [];
  $("campPicker").innerHTML = reports
    .map((r) => {
      const s = r.campsite;
      return `<button class="camp-btn ${s.id === c.id ? "active" : ""}" data-id="${esc(s.id)}" type="button" aria-pressed="${s.id === c.id}">
        <span class="cn">${esc(shortName(s))}</span>
        <span class="ce">${esc(s.itinerary_day)} · ${s.elevation_m.toLocaleString("en-IN")} m</span>
      </button>`;
    })
    .join("");
  $("campPicker").querySelectorAll(".camp-btn").forEach((b) =>
    b.addEventListener("click", () => {
      state.campId = b.dataset.id;
      const url = new URL(location.href);
      url.searchParams.set("camp", state.campId);
      history.replaceState(null, "", url);
      render();
    })
  );

  const d = state.data;
  const sim = String(d.mode || "").startsWith("simulated");
  $("modePill").textContent = sim ? "Practice scenario" : STATIC ? `Updated every ${STATIC.refresh_hours || 3} h` : "Live forecast";
  $("modePill").className = `pill ${sim ? "" : "live"}`;
  $("previewBanner").hidden = !sim;
  const ageH = (Date.now() - Date.parse(d.fetched_at)) / 3600000;
  const limitH = STATIC ? (STATIC.refresh_hours || 3) * 2 + 1 : 3;
  $("staleBanner").hidden = sim || !(ageH > limitH);
  $("staleText").textContent = `This forecast is ${ageH >= 36 ? `${Math.round(ageH / 24)} days` : `${Math.round(ageH)} hours`} old.`;
  $("staleHint").textContent = STATIC
    ? "The hosted copy normally updates every few hours; press Reload (top right) to check for a newer one."
    : "Press Refresh (top right) for the latest.";
  const when = new Date(d.fetched_at).toLocaleString("en-IN", {
    weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata",
  });
  $("footUpdated").textContent = STATIC
    ? `Last updated ${when} IST · this copy refreshes automatically every ${STATIC.refresh_hours || 3} hours`
    : `Last checked ${when} IST`;
  $("aboutChecked").textContent = `Last checked ${when} IST · data from Open-Meteo.`;
  $("pastChecked").innerHTML = `Last checked ${esc(when)} IST · <a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">Open-Meteo</a>`;
}

/* ---------------- hero ---------------- */
const IMD_LEVELS = {
  GREEN: { icon: "🟢", word: "Green", meaning: "no warning" },
  YELLOW: { icon: "🟡", word: "Yellow", meaning: "be aware" },
  ORANGE: { icon: "🟠", word: "Orange", meaning: "be prepared" },
  RED: { icon: "🔴", word: "Red", meaning: "take action" },
  UNKNOWN: { icon: "⚪", word: "Unavailable", meaning: "couldn't reach IMD" },
};

const IMD_RANK = { GREEN: 0, YELLOW: 1, ORANGE: 2, RED: 3 };

// The most serious colour in IMD's 5-day district outlook from today on, so a warning for tomorrow
// or later shows at the top of the page, not only on the Conditions tab.
function imdOutlook() {
  const d = state.data || {};
  const imd = d.imd || {};
  const district = imd.district || "Chamoli";
  const today = todayKey();
  // Days before today drop out: a copy built yesterday still lists yesterday as IMD's Day 1.
  const days = (Array.isArray(d.imd_extras?.warnings) ? d.imd_extras.warnings : []).filter(
    (w) => w && w.date && w.date >= today && w.color in IMD_RANK
  );
  if (!days.length) {
    // No outlook (simulated mode, or IMD's warning pages unreachable): today's colour only.
    const L = IMD_LEVELS[imd.alert_color] || IMD_LEVELS.UNKNOWN;
    const color = imd.alert_color in IMD_LEVELS ? imd.alert_color : "UNKNOWN";
    return { color, text: `${L.icon} IMD ${L.word}: ${color === "GREEN" ? `no warning for ${district}` : L.meaning}`, title: "" };
  }
  const when = (date, first = true) =>
    date === today ? "today" : date === addDays(today, 1) ? `tomorrow (${dayLabel(date)})` : `${first ? "on " : ""}${dayLabel(date)}`;
  const title = days
    .map((w) => `${dayLabel(w.date)}: ${IMD_LEVELS[w.color].word}${w.hazards?.length ? `, ${w.hazards.join(", ")}` : ""}`)
    .join("\n");
  const worst = Math.max(...days.map((w) => IMD_RANK[w.color]));
  if (worst === 0) return { color: "GREEN", text: `🟢 IMD: no warnings for ${district} in the next ${days.length} days`, title };
  const top = days.filter((w) => IMD_RANK[w.color] === worst);
  const color = top[0].color;
  const L = IMD_LEVELS[color];
  const hazards = [...new Set(top.flatMap((w) => w.hazards || []))].join(", ");
  const dates = top.length <= 2 ? top.map((w, i) => when(w.date, i === 0)).join(" and ") : `${when(top[0].date)} and ${top.length - 1} more days`;
  return { color, text: hazards ? `${L.icon} IMD ${L.word}: ${hazards} ${dates}` : `${L.icon} IMD ${L.word} alert ${dates}`, title };
}

function depthWords(cm) {
  // Same thresholds as the alert engine's wording (snow_watch/alerts.py describe_snow_depth_plain)
  if (cm < 2) return "little or no snow";
  if (cm < 10) return "dusting, boot-sole deep";
  if (cm < 25) return "ankle-deep";
  if (cm < 50) return "shin-to-knee deep";
  return "deep snow";
}

function renderHero(v) {
  const name = shortName(v.site);
  const ti = v.fc.dates.indexOf(todayKey());
  const week = ti >= 0 ? v.fc.avg.slice(ti, ti + 7) : [];
  const have = week.filter((a) => a.n > 0);
  if (!have.length) {
    const old = v.fc.dates.length && v.fc.dates[v.fc.dates.length - 1] < todayKey();
    $("heroEyebrow").textContent = `New snow at ${name}`;
    $("heroValue").textContent = "—";
    $("heroSentence").textContent = old ? "This forecast is out of date." : "Forecast unavailable right now.";
    $("heroDetail").textContent = `Press ${STATIC ? "Reload" : "Refresh"} to get the latest forecast.`;
    $("agreeChip").textContent = "";
    $("imdChip").hidden = true;
    $("heroTiles").innerHTML = "";
    return;
  }

  // Today counts only the hours still to come (the grid below shows whole days).
  const restHours = v.hours.filter((h) => h.key.slice(0, 10) === todayKey());
  const todayRest = restHours.length ? sum(restHours.map((h) => h.snow)) : week[0].n ? week[0].snow : 0;
  const restByModel = v.fc.rows.map((r, j) =>
    restHours.length ? sum(restHours.map((h) => h.per[j]?.p?.snowfall_cm)) : r.cells[ti]?.snowfall_sum_cm ?? 0
  );
  const ahead = week.map((a, i) => (i === 0 ? todayRest : a.snow));
  const total = sum(week.map((a, i) => (a.n ? ahead[i] : 0)));
  $("heroEyebrow").textContent = `New snow at ${name} · rest of today + next ${week.length - 1} days`;
  $("heroValue").textContent = total < 0.5 ? "0" : fmtCm(total);

  // Days on which at least one model shows a third of a centimetre or more
  const hinting = week.map((a, i) =>
    i === 0
      ? restByModel.filter((x) => x >= 0.3).length
      : a.n ? a.per.filter((p) => (p.v?.snowfall_sum_cm ?? 0) >= 0.3).length : 0
  );
  const ws = hinting.findIndex((k) => k > 0);
  let we = ws;
  while (ws >= 0 && we + 1 < hinting.length && hinting[we + 1] > 0) we++;
  const snowiestIdx = ahead.reduce((b, x, i) => (week[i].n && x > ahead[b] ? i : b), 0);
  const snowiest = { date: week[snowiestIdx].date, snow: ahead[snowiestIdx] };
  const dayName = (i) => (i === 0 ? "the rest of today" : dayLabel(week[i].date));
  if (total < 0.5) {
    $("heroSentence").textContent = `No meaningful new snow is expected at ${name} this week.`;
    $("heroDetail").textContent = ws >= 0
      ? `${hinting[ws] === 1 ? "One model hints" : `${numWord(hinting[ws])[0].toUpperCase()}${numWord(hinting[ws]).slice(1)} models hint`} at a dusting on ${dayName(ws)}, but the average stays under half a centimetre.`
      : "Expect no fresh snowfall. Ice from older snow can still linger in shade.";
  } else {
    $("heroSentence").textContent = `About ${fmtCm(total)} cm of fresh snow is expected at ${name}.`;
    const range = ws < 0 ? null : ws === we ? dayName(ws) : `${dayName(ws)} – ${dayLabel(week[we].date)}`;
    $("heroDetail").textContent = range
      ? `Snow shows up in the forecasts for ${range}. Snowiest day: ${snowiestIdx === 0 ? "today" : dayLabel(snowiest.date)} (about ${fmtCm(snowiest.snow)} cm, ${snowWords(snowiest.snow)}).`
      : "It comes as light flurries spread over several days, with no single day above a dusting.";
  }

  // Agreement among the models that cover the whole week (Météo-France stops after ~4 days),
  // using the same "half a centimetre" threshold as the headline.
  let pool = v.fc.rows.map((r, j) => ({ r, j })).filter(({ r }) => r.cells.slice(ti, ti + 7).every(Boolean));
  if (pool.length < 2) pool = v.fc.rows.map((r, j) => ({ r, j })).filter(({ r }) => r.cells.slice(ti, ti + 7).some(Boolean));
  const totals = pool.map(({ r, j }) => restByModel[j] + sum(r.cells.slice(ti + 1, ti + 7).map((c) => c?.snowfall_sum_cm)));
  const n = pool.length;
  const k = totals.filter((t) => t >= 0.5).length;
  const lo = Math.min(...totals);
  const hi = Math.max(...totals);
  const chip = $("agreeChip");
  chip.title = `Compares the ${n} models that cover the whole week`;
  if (k === 0) {
    chip.className = "agree-chip good";
    chip.textContent = `✓ All ${n} models agree: a dry week`;
  } else if (k === n && hi - lo <= Math.max(3, hi * 0.5)) {
    chip.className = "agree-chip good";
    chip.textContent = `✓ All ${n} models expect snow (${fmtCm(lo)}–${fmtCm(hi)} cm)`;
  } else if (k === n) {
    chip.className = "agree-chip warn";
    chip.textContent = `⚠ All ${n} models expect snow, but amounts differ: ${fmtCm(lo)}–${fmtCm(hi)} cm`;
  } else {
    chip.className = "agree-chip warn";
    chip.textContent = `⚠ Only ${k} of ${n} models ${k === 1 ? "expects" : "expect"} snow, so it's uncertain`;
  }

  // IMD status chip (details on the Conditions tab)
  const outlook = imdOutlook();
  const imdChip = $("imdChip");
  imdChip.hidden = false;
  imdChip.className = `imd-chip ${outlook.color}`;
  imdChip.textContent = `${outlook.text} ›`;
  imdChip.title = outlook.title;

  const m = v.report.metrics || {};
  const coldest = have.reduce((b, a) => (isNum(a.tmin) && (!b || a.tmin < b.tmin) ? a : b), null);
  const depth = m.current_snow_depth_cm ?? 0;
  const gust = m.max_wind_gust_72h_kmh;
  const tiles = [
    {
      label: "Snowiest day",
      value: snowiest.snow >= 0.5 ? `${fmtCm(snowiest.snow)} cm` : "None",
      sub: snowiest.snow >= 0.5 ? (snowiestIdx === 0 ? "Rest of today" : dayLabel(snowiest.date)) : "No big snow day",
    },
    {
      label: "Coldest night",
      value: coldest ? `${fmtDeg(coldest.tmin)}C` : "—",
      sub: coldest
        ? `${dayLabel(coldest.date, { todayAware: true })}${isNum(coldest.feelsMin) && coldest.feelsMin < coldest.tmin - 0.5 ? ` · feels like ${fmtDeg(coldest.feelsMin)} in the wind` : ""}`
        : "",
    },
    {
      label: "Snow on the ground (estimate)",
      value: depth < 2 ? "Bare" : `${Math.round(depth)} cm`,
      sub: `${depthWords(depth)} · middle of 3 models, now`,
    },
    {
      label: "Strongest wind (next 3 days)",
      value: isNum(gust) ? `${Math.round(gust)} km/h` : "—",
      sub: !isNum(gust) ? "" : gust < 25 ? "Calm" : gust < 45 ? "Breezy" : gust < 70 ? "Strong, hard to walk" : "Dangerous",
    },
  ];
  $("heroTiles").innerHTML = tiles
    .map((t) => `<div class="tile"><div class="tile-label">${esc(t.label)}</div><div class="tile-value">${esc(t.value)}</div><div class="tile-sub">${esc(t.sub)}</div></div>`)
    .join("");
}

/* ---------------- day charts (forecast + recent) ---------------- */
function renderDayChart(el, t, metric, kind) {
  if (!t.dates.length) {
    el.innerHTML = `<p class="empty-note">${kind === "past" ? "Recent snowfall isn't loaded yet. Press Refresh to fetch it." : "No forecast data."}</p>`;
    return;
  }
  const n = t.dates.length;
  const padL = 44, padR = 8, padT = 18, padB = 82;
  const W = chartWidth(el, n, 46, padL + padR);
  const H = 300;
  const colW = (W - padL - padR) / n;
  const plotH = H - padT - padB;
  const baseY = padT + plotH;
  const tk = todayKey();
  let body = "";

  const labels = t.avg
    .map((a, i) => {
      const cx = padL + colW * (i + 0.5);
      const isToday = a.date === tk;
      let valRow = "";
      if (metric === "snow") {
        const anyTrace = a.n > 0 && a.per.some((p) => (p.v?.snowfall_sum_cm ?? 0) >= 0.05);
        // Always a unit; the words "snow" / "rain" only where the column has room for them.
        const rainy = a.n > 0 && a.snow < 0.5 && ["rain", "mix"].includes(precipType(a));
        const txt = a.n === 0 ? "—"
          : a.snow >= 0.5 ? `${colW >= 84 ? "snow " : ""}${fmtCm(a.snow)} cm`
          : rainy ? `${colW >= 62 ? "rain " : ""}${fmtMm(a.rain)} mm`
          : anyTrace ? "trace" : "Dry";
        valRow = `<text x="${cx}" y="${baseY + 17}" text-anchor="middle" class="${a.n && a.snow >= 0.5 ? "val" : "ax"}"${rainy ? ' style="fill:var(--rain-ink);font-weight:600"' : ""}>${txt}</text>`;
      }
      const icon = a.n ? weatherIcon(a.code, a.snow, a.rain) : "";
      return `${valRow}<text x="${cx}" y="${baseY + 42}" text-anchor="middle" font-size="17">${icon}</text>
        <text x="${cx}" y="${baseY + 62}" text-anchor="middle" class="ax-strong" ${isToday ? 'style="fill:var(--accent)"' : ""}>${isToday ? "Today" : dayLabel(a.date, { short: true })}</text>
        <text x="${cx}" y="${baseY + 77}" text-anchor="middle" class="ax">${dayLabel(a.date, { dateOnly: true })}</text>`;
    })
    .join("");

  if (metric === "snow") {
    const yMax = niceMax(Math.max(5, ...t.avg.filter((a) => a.n).map((a) => a.hi)));
    const y = (val) => baseY - (val / yMax) * plotH;
    [0, yMax / 2, yMax].forEach((tv) => {
      body += `<line x1="${padL}" x2="${W - padR}" y1="${y(tv)}" y2="${y(tv)}" class="${tv === 0 ? "baseline" : "gridline"}"/>
        <text x="${padL - 8}" y="${y(tv) + 4}" text-anchor="end" class="ax">${tv}${tv === yMax ? " cm" : ""}</text>`;
    });
    t.avg.forEach((a, i) => {
      const x0 = padL + colW * i;
      const cx = x0 + colW / 2;
      const bw = Math.min(40, colW * 0.5);
      let col = `<rect class="hover-bg" x="${x0 + 2}" y="${padT - 14}" width="${colW - 4}" height="${plotH + 14}" rx="8"/>`;
      if (a.n) {
        col += `<path d="${roundedTopBar(cx - bw / 2, y(a.snow), bw, baseY - y(a.snow))}" fill="var(--snow-bar)"/>`;
        if (a.n > 1 && a.hi - a.lo >= 0.3) {
          // whisker: lowest to highest model
          col += `<line x1="${cx}" x2="${cx}" y1="${y(a.lo)}" y2="${y(a.hi)}" stroke="var(--snow-range)" stroke-width="1.5"/>
            <line x1="${cx - 5}" x2="${cx + 5}" y1="${y(a.hi)}" y2="${y(a.hi)}" stroke="var(--snow-range)" stroke-width="1.5"/>
            <line x1="${cx - 5}" x2="${cx + 5}" y1="${y(a.lo)}" y2="${y(a.lo)}" stroke="var(--snow-range)" stroke-width="1.5"/>`;
        }
      }
      col += `<rect class="hit" x="${x0}" y="${padT - 14}" width="${colW}" height="${plotH + padB + 14}" data-i="${i}"/>`;
      body += `<g class="col">${col}</g>`;
    });
  } else {
    const lows = t.avg.filter((a) => a.n).map((a) => a.tmin);
    const highs = t.avg.filter((a) => a.n).map((a) => a.tmax);
    const lo = Math.floor(Math.min(0, ...lows.filter(isNum)) / 5) * 5 - 5;
    const hi = Math.ceil(Math.max(0, ...highs.filter(isNum)) / 5) * 5 + 5;
    const y = (tv) => padT + ((hi - tv) / (hi - lo)) * plotH;
    for (let tv = lo; tv <= hi; tv += 5) {
      if (tv === 0) continue;
      body += `<line x1="${padL}" x2="${W - padR}" y1="${y(tv)}" y2="${y(tv)}" class="gridline"/>
        <text x="${padL - 8}" y="${y(tv) + 4}" text-anchor="end" class="ax">${fmtDeg(tv)}</text>`;
    }
    body += `<line x1="${padL}" x2="${W - padR}" y1="${y(0)}" y2="${y(0)}" stroke="var(--freeze)" stroke-width="1.5" stroke-dasharray="5 4"/>
      <text x="${padL - 8}" y="${y(0) + 4}" text-anchor="end" class="ax" style="fill:var(--freeze);font-weight:600">0°</text>
      <defs><linearGradient id="tgrad-${kind}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--temp-warm)"/><stop offset="1" stop-color="var(--temp-cold)"/></linearGradient></defs>`;
    t.avg.forEach((a, i) => {
      const x0 = padL + colW * i;
      const cx = x0 + colW / 2;
      let col = `<rect class="hover-bg" x="${x0 + 2}" y="${padT - 14}" width="${colW - 4}" height="${plotH + 14}" rx="8"/>`;
      if (a.n && isNum(a.tmin) && isNum(a.tmax)) {
        const top = y(a.tmax);
        const h = Math.max(4, y(a.tmin) - top);
        col += `<rect x="${cx - 7}" y="${top}" width="14" height="${h}" rx="7" fill="url(#tgrad-${kind})"/>
          <text x="${cx}" y="${top - 7}" text-anchor="middle" class="val">${fmtDeg(a.tmax)}</text>
          <text x="${cx}" y="${top + h + 15}" text-anchor="middle" class="val">${fmtDeg(a.tmin)}</text>`;
      }
      col += `<rect class="hit" x="${x0}" y="${padT - 14}" width="${colW}" height="${plotH + padB + 14}" data-i="${i}"/>`;
      body += `<g class="col">${col}</g>`;
    });
  }
  el.innerHTML = `${svgOpen(W, H, kind === "past" ? "Recent days" : "Daily forecast")}${body}${labels}</svg>`;

  el.querySelectorAll(".hit").forEach((hit) => {
    const a = t.avg[Number(hit.dataset.i)];
    bindTip(hit, () => {
      const head = `<div class="tt-h">${esc(longDate(a.date))}</div>`;
      if (!a.n) return `${head}<div class="tt-r"><span>No model covers this day</span></div>`;
      const rows = metric === "temp"
        ? [{ label: "Average low / high", value: `${fmtDeg(a.tmin)} / ${fmtDeg(a.tmax)}`, strong: true },
           ...a.per.map((p) => ({ label: `${p.m.meta.short}`, value: p.v ? `${fmtDeg(p.v.temp_min_c)} / ${fmtDeg(p.v.temp_max_c)}` : "—" }))]
        : [{ label: "Average snow", value: `${fmtCm(a.snow)} cm`, strong: true },
           ...(isNum(a.rain) && a.rain >= 0.5 ? [{ label: "Average rain", value: `${fmtMm(a.rain)} mm`, strong: true }] : []),
           ...a.per.map((p) => ({
             label: p.m.meta.short,
             value: p.v ? `snow ${fmtCm(p.v.snowfall_sum_cm)} cm${(p.v.rain_sum_mm ?? 0) >= 0.5 ? ` · rain ${fmtMm(p.v.rain_sum_mm)} mm` : ""}` : "—",
           }))];
      return head + tipRows(rows);
    });
  });
}

/* ---------------- models x days grid ---------------- */
function renderGrid(el, t, metric, rain, kind) {
  if (!t.dates.length) {
    el.innerHTML = "";
    return;
  }
  const heavy = Number(state.data?.rules?.heavy_snow_24h_cm) || 15;
  const tk = todayKey();
  const head = `<thead><tr><th class="rowh">Weather model<small>${metric === "temp" ? "Low / high · °C" : `Snow in cm${rain ? " · (rain in mm)" : ""}`}</small></th>${t.dates
    .map((d) => `<th class="${d === tk ? "today" : ""}">${d === tk ? "Today" : dayLabel(d, { short: true })}<b>${esc(dayLabel(d, { dateOnly: true }))}</b></th>`)
    .join("")}<th class="total">Total<small>Available days</small></th></tr></thead>`;

  const cell = (snow, rainMm, tmin, tmax, present) => {
    if (!present) return `<td><span class="na">—</span></td>`;
    if (metric === "temp") return `<td><span class="v has">${fmtDeg(tmin)} / ${fmtDeg(tmax)}</span></td>`;
    const shown = isNum(snow) ? Number(fmtCm(snow)) : 0; // classify the number people see
    const cls = shown <= 0 ? "" : shown >= heavy ? "heavy" : shown >= 5 ? "moderate" : "light";
    const r = rain && isNum(rainMm) && rainMm >= 0.1 ? `<span class="r">(${fmtMm(rainMm)} mm)</span>` : "";
    return `<td><span class="v ${cls}">${fmtCm(snow)}</span>${r}</td>`;
  };
  const totalCell = (snowTotal, rainTotal, tmin, tmax, days) => {
    if (!days) return `<td class="total"><b>—</b><small>0 days</small></td>`;
    const main = metric === "temp" ? `${fmtDeg(tmin)} / ${fmtDeg(tmax)}` : fmtCm(snowTotal);
    const r = metric !== "temp" && rain && rainTotal >= 0.1 ? ` <span class="r">(${fmtMm(rainTotal)} mm)</span>` : "";
    return `<td class="total"><b>${main}${r}</b><small>${days} day${days === 1 ? "" : "s"}</small></td>`;
  };
  const rows = t.rows
    .map((r) => `<tr><th class="rowh"><b>${esc(r.m.meta.short)}</b><small>${esc(r.m.meta.origin)}</small></th>${r.cells
      .map((c) => cell(c?.snowfall_sum_cm, c?.rain_sum_mm, c?.temp_min_c, c?.temp_max_c, Boolean(c)))
      .join("")}${totalCell(r.snow, r.rain, r.tmin, r.tmax, r.days)}</tr>`)
    .join("");
  const avgRain = sum(t.avg.filter((a) => a.n).map((a) => a.rain));
  const avgRow = `<tr class="avg"><th class="rowh"><b>Average</b><small>Available models</small></th>${t.avg
    .map((a) => cell(a.snow, a.rain, a.tmin, a.tmax, a.n > 0))
    .join("")}${totalCell(t.total, avgRain, minOf(t.avg.map((a) => a.tmin)), maxOf(t.avg.map((a) => a.tmax)), t.days)}</tr>`;
  el.innerHTML = `${head}<tbody>${rows}${avgRow}</tbody>`;
}

function renderLegend(el, metric, rain) {
  const heavy = Number(state.data?.rules?.heavy_snow_24h_cm) || 15;
  el.innerHTML = metric === "temp"
    ? `<span>Coldest night / warmest afternoon, °C</span><span class="push">— Data unavailable</span>`
    : `<span><i class="sw light"></i>Light snow · under 5 cm</span><span><i class="sw moderate"></i>Moderate · 5–${fmtCm(heavy)} cm</span><span><i class="sw heavy"></i>Heavy snow · ${fmtCm(heavy)}+ cm</span>${rain ? "<span>Rain in brackets, in mm</span>" : ""}<span class="push">— Data unavailable</span><span class="units-note">${UNITS_NOTE}</span>`;
}

/* ---------------- plain-language sentences ---------------- */
function listModels(vals) {
  // vals: [{name, v}] sorted ascending -> "GFS forecasts no snow, GEM forecasts 7 cm, and ECMWF forecasts 14.1 cm"
  const pick = vals.length <= 3 ? vals : [vals[0], vals[Math.floor(vals.length / 2)], vals[vals.length - 1]];
  const parts = pick.map((x) => `${x.name} forecasts ${x.v < 0.05 ? "no snow" : `${fmtCm(x.v)} cm`}`);
  return parts.length > 1 ? `${parts.slice(0, -1).join(", ")}, and ${parts[parts.length - 1]}` : parts[0];
}

function forecastSentences(t, name) {
  if (!t.days) return ["The forecast for this campsite is unavailable right now. Press Refresh to try again."];
  const out = [];
  const ti = Math.max(0, t.dates.indexOf(todayKey()));
  const tm = t.avg[t.dates.indexOf(addDays(todayKey(), 1))];
  if (tm && tm.n) {
    const k = tm.per.filter((p) => p.v && (p.v.snowfall_sum_cm ?? 0) >= 0.1).length;
    out.push(k === 0
      ? `At ${esc(name)}, ${tm.n === t.rows.length ? `all ${numWord(tm.n)}` : numWord(tm.n)} models predict no new snow for <strong>${esc(longDate(tm.date))}</strong> (tomorrow).`
      : `For <strong>${esc(longDate(tm.date))}</strong> (tomorrow), ${k} of ${tm.n} models predict snow at ${esc(name)}, averaging ${fmtCm(tm.snow)} cm.`);
  }
  const wet = t.avg.map((a, i) => i >= ti && a.n > 0 && a.per.some((p) => (p.v?.snowfall_sum_cm ?? 0) >= 0.3));
  const ws = wet.indexOf(true);
  if (ws < 0) {
    out.push(`No model shows meaningful snow at ${esc(name)} in the next ${t.days - ti} days.`);
    return out;
  }
  let we = ws;
  while (we + 1 < wet.length && wet[we + 1]) we++;
  const range = ws === we ? dayLabel(t.dates[ws], { todayAware: true }) : `${dayLabel(t.dates[ws], { todayAware: true })} – ${dayLabel(t.dates[we])}`;
  let s = `Snow is showing up in ${esc(name)}'s forecasts for <strong>${esc(range)}</strong>.`;
  let worst = null;
  for (let i = ws; i <= we; i++) {
    const a = t.avg[i];
    if (a.n > 1 && (!worst || a.hi - a.lo > worst.hi - worst.lo)) worst = a;
  }
  if (worst && worst.hi - worst.lo >= 1) {
    const vals = worst.per.filter((p) => p.v).map((p) => ({ name: p.m.meta.short, v: p.v.snowfall_sum_cm ?? 0 })).sort((a, b) => a.v - b.v);
    s += ` Models differ most on <strong>${esc(dayLabel(worst.date, { todayAware: true }))}</strong>: ${esc(listModels(vals))}. Plan for the higher number.`;
  }
  out.push(s);
  out.push("These totals cover the whole local day, midnight to midnight IST.");
  return out;
}

function pastSentences(t, name) {
  if (!t.dates.length) return ["Recent snowfall isn't loaded yet. Press <strong>Refresh</strong> to fetch the last 7 days."];
  const out = [];
  const asOf = longDate(todayKey());
  let li = -1;
  for (let i = t.avg.length - 1; i >= 0; i--) {
    if (t.avg[i].n && t.avg[i].per.some((p) => (p.v?.snowfall_sum_cm ?? 0) >= 0.1)) {
      li = i;
      break;
    }
  }
  if (li < 0) {
    out.push(`As of ${esc(asOf)}, no model estimates any new snow at ${esc(name)} in the last ${t.dates.length} days.`);
  } else {
    const a = t.avg[li];
    const vals = a.per.filter((p) => p.v).map((p) => ({ name: p.m.meta.short, v: p.v.snowfall_sum_cm ?? 0 })).sort((x, y) => y.v - x.v);
    const top = vals[0];
    const low = vals[vals.length - 1];
    let s = `As of ${esc(asOf)}, the latest snow in ${esc(name)}'s model history is <strong>${esc(longDate(a.date))}</strong> (${daysAgo(a.date)}). ${esc(top.name)} estimates about ${fmtCm(top.v)} cm for that day`;
    if (vals.length > 1) s += low.v < 0.05 ? `; ${esc(low.name)} estimates no snow.` : `; ${esc(low.name)} estimates ${fmtCm(low.v)} cm.`;
    else s += ".";
    out.push(s);
    const withData = t.rows.filter((r) => r.days > 0).sort((x, y) => x.snow - y.snow);
    if (withData.length > 1) {
      const lo = withData[0];
      const hi = withData[withData.length - 1];
      out.push(`Over the last ${t.dates.length} days the models average about <strong>${fmtCm(t.total)} cm</strong> in total, from ${fmtCm(lo.snow)} cm (${esc(lo.m.meta.short)}) to ${fmtCm(hi.snow)} cm (${esc(hi.m.meta.short)}).`);
    }
  }
  out.push(`<span class="muted">Past weather is estimated by the models. It is not measured at the campsite. Check the <a href="#satellite">satellite images</a> to see whether snow really fell.</span>`);
  return out;
}

function renderForecastTab(v) {
  renderHero(v);
  const name = shortName(v.site);
  const fc = v.fc;
  const f = state.tables.fc;
  $("fcRange").textContent = fc.dates.length
    ? `${dayLabel(fc.dates[0], { dateOnly: true })} – ${dayLabel(fc.dates[fc.dates.length - 1], { dateOnly: true })} · ${fc.dates.length} days`
    : "";
  renderDayChart($("fcChart"), fc, f.metric, "fc");
  $("fcChartNote").textContent = f.metric === "temp"
    ? "Bars run from the average coldest night to the warmest afternoon."
    : "Bar = average snow of the models covering that day, in cm · thin line = lowest to highest model · days with rain instead are labelled in mm.";
  renderGrid($("fcGrid"), fc, f.metric, f.rain, "fc");
  renderLegend($("fcLegend"), f.metric, f.rain);
  $("fcSentences").innerHTML = forecastSentences(fc, name).map((s) => `<p>${s}</p>`).join("");

  const p = state.tables.past;
  renderDayChart($("pastChart"), v.past, p.metric, "past");
  renderGrid($("pastGrid"), v.past, p.metric, p.rain, "past");
  renderLegend($("pastLegend"), p.metric, p.rain);
  $("pastSentences").innerHTML = pastSentences(v.past, name).map((s) => `<p>${s}</p>`).join("");
}

/* ---------------- hourly tab ---------------- */
function renderHourly(v) {
  const hs = v.hours;
  const snowWrap = $("hourlySnow");
  const tempWrap = $("hourlyTemp");
  if (!hs.length) {
    snowWrap.innerHTML = tempWrap.innerHTML = `<p class="empty-note">No hourly data.</p>`;
    renderSnowline(v); // also clears the previous campsite's card
    return;
  }
  const W = chartWidth(snowWrap);
  const padL = 44, padR = 8;
  const n = hs.length;
  const step = (W - padL - padR) / n;
  const xOf = (i) => padL + step * i;
  const cx = (i) => xOf(i) + step / 2;
  const hourOf = (h) => Number(h.key.slice(11, 13));

  const nightBands = (top, bottom) =>
    hs.map((h, i) => (hourOf(h) >= 18 || hourOf(h) < 6 ? `<rect x="${xOf(i)}" y="${top}" width="${step + 0.5}" height="${bottom - top}" fill="var(--night)"/>` : "")).join("");
  const xLabels = (yy) =>
    hs.map((h, i) => {
      const hr = hourOf(h);
      if (hr === 0) return `<text x="${xOf(i)}" y="${yy}" class="ax-strong">${dayLabel(h.key.slice(0, 10), { short: true })}</text>`;
      if (hr === 12 && step * 12 > 70) return `<text x="${xOf(i)}" y="${yy}" text-anchor="middle" class="ax">noon</text>`;
      return "";
    }).join("");

  const sH = 170, sT = 12, sB = 30, sBase = sH - sB;
  const sMax = niceMax(Math.max(0.5, ...hs.map((h) => maxOf(h.per.map((p) => p.p?.snowfall_cm)) ?? 0)));
  const sy = (val) => sBase - (val / sMax) * (sBase - sT);
  let sBody = nightBands(sT, sBase);
  [0, sMax / 2, sMax].forEach((tv) => {
    sBody += `<line x1="${padL}" x2="${W - padR}" y1="${sy(tv)}" y2="${sy(tv)}" class="${tv === 0 ? "baseline" : "gridline"}"/>
      <text x="${padL - 8}" y="${sy(tv) + 4}" text-anchor="end" class="ax">${+tv.toFixed(2)}</text>`;
  });
  hs.forEach((h, i) => {
    if (h.snow >= 0.01) sBody += `<path d="${roundedTopBar(xOf(i) + 1, sy(h.snow), Math.max(1, step - 2), sBase - sy(h.snow), 2)}" fill="var(--snow-bar)"/>`;
  });
  if (hs.every((h) => h.snow < 0.01)) sBody += `<text x="${(padL + W - padR) / 2}" y="${(sT + sBase) / 2}" text-anchor="middle" class="ax-strong">No snow expected in the next 72 hours</text>`;
  sBody += xLabels(sH - 8);

  const tH = 190, tT = 12, tB = 30, tBase = tH - tB;
  const tVals = hs.flatMap((h) => [h.tlo, h.thi]).filter(isNum);
  const tLo = Math.floor(Math.min(0, ...tVals) / 5) * 5;
  const tHi = Math.ceil(Math.max(0, ...tVals) / 5) * 5 || 5;
  const ty = (tv) => tT + ((tHi - tv) / (tHi - tLo)) * (tBase - tT);
  let tBody = nightBands(tT, tBase);
  for (let tv = tLo; tv <= tHi; tv += 5) {
    if (tv === 0) continue;
    tBody += `<line x1="${padL}" x2="${W - padR}" y1="${ty(tv)}" y2="${ty(tv)}" class="gridline"/><text x="${padL - 8}" y="${ty(tv) + 4}" text-anchor="end" class="ax">${fmtDeg(tv)}</text>`;
  }
  tBody += `<line x1="${padL}" x2="${W - padR}" y1="${ty(0)}" y2="${ty(0)}" stroke="var(--freeze)" stroke-width="1.5" stroke-dasharray="5 4"/>
    <text x="${padL - 8}" y="${ty(0) + 4}" text-anchor="end" class="ax" style="fill:var(--freeze);font-weight:600">0°</text>`;
  const ok = hs.map((h, i) => ({ h, i })).filter(({ h }) => isNum(h.temp));
  if (ok.length) {
    const band = ok.map(({ h, i }) => `${cx(i)},${ty(h.thi)}`).join(" ") + " " + ok.map(({ h, i }) => `${cx(i)},${ty(h.tlo)}`).reverse().join(" ");
    tBody += `<polygon points="${band}" fill="var(--temp-cold)" opacity="0.14"/>
      <polyline points="${ok.map(({ h, i }) => `${cx(i)},${ty(h.temp)}`).join(" ")}" fill="none" stroke="var(--temp-cold)" stroke-width="2" stroke-linejoin="round"/>`;
  }
  tBody += xLabels(tH - 8);

  const crosshair = (top, bottom) => `<line class="xh" x1="0" x2="0" y1="${top}" y2="${bottom}" stroke="var(--text-2)" stroke-width="1" visibility="hidden"/>`;
  const overlay = (top, bottom) => `<rect class="overlay" x="${padL}" y="${top}" width="${W - padL - padR}" height="${bottom - top}" fill="transparent"/>`;
  snowWrap.innerHTML = `${svgOpen(W, sH, "Hourly snowfall, next 72 hours")}${sBody}${crosshair(sT, sBase)}${overlay(sT, sBase)}</svg>`;
  tempWrap.innerHTML = `${svgOpen(W, tH, "Hourly temperature, next 72 hours")}${tBody}<circle class="xdot" r="4.5" fill="var(--temp-cold)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>${crosshair(tT, tBase)}${overlay(tT, tBase)}</svg>`;

  const svgs = [snowWrap.querySelector("svg"), tempWrap.querySelector("svg")];
  const setX = (i) => {
    svgs.forEach((svg) => {
      const l = svg.querySelector(".xh");
      if (i === null) return l.setAttribute("visibility", "hidden");
      l.setAttribute("x1", cx(i));
      l.setAttribute("x2", cx(i));
      l.setAttribute("visibility", "visible");
    });
    const dot = svgs[1].querySelector(".xdot");
    if (i === null || !isNum(hs[i].temp)) dot.setAttribute("visibility", "hidden");
    else {
      dot.setAttribute("cx", cx(i));
      dot.setAttribute("cy", ty(hs[i].temp));
      dot.setAttribute("visibility", "visible");
    }
  };
  svgs.forEach((svg) => {
    const ov = svg.querySelector(".overlay");
    const handler = (ev) => {
      const r = svg.getBoundingClientRect();
      const vx = ((ev.clientX - r.left) / r.width) * W;
      const i = Math.max(0, Math.min(n - 1, Math.floor((vx - padL) / step)));
      setX(i);
      const h = hs[i];
      const when = new Date(`${h.key}:00:00Z`).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", hour: "numeric", timeZone: "UTC" });
      showTip(
        `<div class="tt-h">${esc(when)}</div>${tipRows([
          { label: "Snow (average)", value: `${h.snow.toFixed(2)} cm`, strong: true },
          ...h.per.map((p) => ({ label: p.m.meta.short, value: isNum(p.p?.snowfall_cm) ? `${p.p.snowfall_cm.toFixed(2)} cm` : "—" })),
          { label: "Temperature", value: `${fmtDeg(h.temp)}C` },
          { label: "Feels like", value: `${fmtDeg(h.feels)}C` },
        ])}`,
        ev
      );
    };
    ov.addEventListener("pointermove", handler);
    ov.addEventListener("pointerdown", handler);
    ov.addEventListener("pointerleave", (ev) => {
      if (ev.pointerType !== "mouse") return; // touch: keep the reading until the next tap elsewhere
      setX(null);
      hideTip();
    });
  });
  renderSnowline(v);
}

function renderSnowline(v) {
  const wrap = $("snowlineChart");
  const elev = v.site.elevation_m;
  const name = shortName(v.site);
  const ti = Math.max(0, v.fc.dates.indexOf(todayKey()));
  const days = v.fc.avg.slice(ti, ti + 7);
  const pts = days.map((a, i) => ({ i, a, f: a.n ? a.freezeMin : null })).filter((p) => isNum(p.f));
  $("snowlineSub").textContent = `Rain or snow at ${name} (${elev.toLocaleString("en-IN")} m), from the models' own rain and snow amounts`;
  if (!days.some((a) => a.n)) {
    wrap.innerHTML = `<p class="empty-note">No forecast for this campsite right now.</p>`;
    $("snowlineSentence").textContent = "";
    return;
  }
  const W = chartWidth(wrap), H = 250, padL = 56, padR = 8, padT = 16, padB = 62;
  const n = days.length;
  const colW = (W - padL - padR) / n;
  const fs = pts.map((p) => p.f);
  const lo = Math.floor((Math.min(elev, ...(fs.length ? fs : [elev])) - 400) / 500) * 500;
  const hi = Math.ceil((Math.max(elev, ...(fs.length ? fs : [elev])) + 400) / 500) * 500;
  const y = (m) => padT + ((hi - m) / (hi - lo)) * (H - padT - padB);
  const x = (i) => padL + colW * (i + 0.5);
  const TYPE = { snow: ["🌨️", "snow"], rain: ["🌧️", "rain"], mix: ["🌨️🌧️", "rain + snow"], dry: ["·", "dry"] };
  let body = `<rect x="${padL}" y="${y(elev)}" width="${W - padL - padR}" height="${H - padB - y(elev)}" fill="var(--light-bg)" opacity="0.7"/>`;
  for (let m = lo; m <= hi; m += 500) {
    body += `<line x1="${padL}" x2="${W - padR}" y1="${y(m)}" y2="${y(m)}" class="gridline"/><text x="${padL - 8}" y="${y(m) + 4}" text-anchor="end" class="ax">${m.toLocaleString("en-IN")} m</text>`;
  }
  body += `<line x1="${padL}" x2="${W - padR}" y1="${y(elev)}" y2="${y(elev)}" stroke="var(--text-2)" stroke-width="1.5" stroke-dasharray="6 4"/>
    <text x="${W - padR - 6}" y="${y(elev) - 7}" text-anchor="end" class="ax-strong">⛺ ${esc(name)} ${elev.toLocaleString("en-IN")} m</text>`;
  if (pts.length) {
    body += `<polyline points="${pts.map((p) => `${x(p.i)},${y(p.f)}`).join(" ")}" fill="none" stroke="var(--freeze)" stroke-width="2" stroke-linejoin="round"/>`;
  }
  pts.forEach((p) => {
    body += `<circle cx="${x(p.i)}" cy="${y(p.f)}" r="5" fill="var(--freeze)" stroke="var(--surface)" stroke-width="2"/>`;
  });
  days.forEach((a, i) => {
    const kind = precipType(a);
    const [icon, word] = TYPE[kind] || ["", ""];
    body += `<g class="col"><rect class="hover-bg" x="${x(i) - colW / 2 + 2}" y="${padT}" width="${colW - 4}" height="${H - padT - padB}" rx="8"/>
      <text x="${x(i)}" y="${H - 40}" text-anchor="middle" font-size="15">${icon}</text>
      <text x="${x(i)}" y="${H - 22}" text-anchor="middle" class="ax-strong">${a.date === todayKey() ? "Today" : dayLabel(a.date, { short: true })}</text>
      <text x="${x(i)}" y="${H - 8}" text-anchor="middle" class="ax">${esc(word)}</text>
      <rect class="hit" x="${x(i) - colW / 2}" y="${padT}" width="${colW}" height="${H - padT}" data-i="${i}"/></g>`;
  });
  wrap.innerHTML = `${svgOpen(W, H, "Rain or snow at the campsite each day")}${body}</svg>`;
  wrap.querySelectorAll(".hit").forEach((el) => {
    const a = days[Number(el.dataset.i)];
    bindTip(el, () => `<div class="tt-h">${esc(longDate(a.date))}</div>${tipRows([
      { label: "Snow (average)", value: `${fmtCm(a.snow)} cm`, strong: true },
      { label: "Rain (average)", value: isNum(a.rain) ? `${a.rain.toFixed(1)} mm` : "—" },
      { label: "Lowest freezing line", value: isNum(a.freezeMin) ? `${Math.round(a.freezeMin).toLocaleString("en-IN")} m (estimate)` : "—" },
    ])}`);
  });

  const byKind = { snow: [], rain: [], mix: [] };
  days.forEach((a) => { const k = precipType(a); if (byKind[k]) byKind[k].push(a.date === todayKey() ? "today" : dayLabel(a.date, { short: true })); });
  const parts = [];
  if (byKind.snow.length) parts.push(`mostly snow on ${byKind.snow.join(", ")}`);
  if (byKind.mix.length) parts.push(`a rain–snow mix on ${byKind.mix.join(", ")}`);
  if (byKind.rain.length) parts.push(`mostly rain on ${byKind.rain.join(", ")}`);
  const freezeNights = pts.filter((p) => p.f < elev).length;
  $("snowlineSentence").textContent = (parts.length
    ? `At ${name} the models expect ${parts.join("; ")}. Other days look dry.`
    : `The models expect no rain or snow at ${name} this week.`)
    + (freezeNights ? ` It drops below freezing at the campsite on ${freezeNights} of ${pts.length} days (usually before dawn), so expect frozen water bottles and icy patches in the mornings.` : "");
}

/* ---------------- conditions tab ---------------- */
const ALERT_LEVELS = {
  WATCH: { icon: "ℹ️", word: "Heads-up", rank: 1 },
  ADVISORY: { icon: "⚠️", word: "Caution", rank: 2 },
  WARNING: { icon: "⛔", word: "Danger", rank: 3 },
};
function cleanImdText(text, district) {
  // "CHAMOLI : No warning Updated on:2026-12-07" -> { text: "No warning", updated: "2026-12-07" }
  let s = String(text || "");
  let updated = null;
  const m = s.match(/Updated on\s*:?\s*([0-9]{4}-[0-9]{2}-[0-9]{2}\S*)/i);
  if (m) {
    updated = m[1];
    s = s.replace(m[0], "");
  }
  s = s.replace(new RegExp(`^\\s*${district}\\s*:\\s*`, "i"), "").trim();
  return { text: s, updated };
}
function renderSafety(v) {
  const d = state.data;
  const imd = d.imd || {};
  const district = imd.district || "Chamoli";
  const color = IMD_LEVELS[imd.alert_color] ? imd.alert_color : "UNKNOWN";
  const L = IMD_LEVELS[color];
  const { text, updated } = cleanImdText(imd.details, district);
  const sim = String(d.mode || "").startsWith("simulated");
  let head;
  if (color === "GREEN") head = `No weather warning for ${district} district`;
  else if (color === "UNKNOWN") head = "IMD warning unavailable right now";
  else head = `${L.word} warning for ${district}: ${text || imd.headline || ""}`;
  const meta = [`${L.icon} IMD ${L.word} = ${L.meaning}`];
  if (updated) meta.push(`issued ${dayLabel(updated.slice(0, 10))}`);
  meta.push(sim ? "practice scenario" : imd.source || "IMD");
  const box = $("imdBox");
  box.className = `imd-box ${color}`;
  box.innerHTML = `<div>
      <div class="imd-tag">Official · India Meteorological Department</div>
      <div class="imd-head">${esc(head)}</div>
      <div class="imd-meta">${esc(meta.join(" · "))}</div>
      ${color === "UNKNOWN" && imd.details ? `<div class="imd-meta">${esc(imd.details)}</div>` : ""}
    </div>
    <a class="imd-link" href="${esc(safeHref(imd.url))}" target="_blank" rel="noopener noreferrer">IMD Dehradun ↗</a>`;

  const alerts = [...(v.report.alerts || [])].sort((a, b) => (ALERT_LEVELS[b.severity]?.rank || 0) - (ALERT_LEVELS[a.severity]?.rank || 0));
  $("alertList").innerHTML = alerts.length
    ? alerts.map((a) => {
        const A = ALERT_LEVELS[a.severity] || ALERT_LEVELS.WATCH;
        return `<li class="alert-item"><span class="ico" aria-hidden="true">${A.icon}</span>
          <div class="a-title">${esc(a.title)}<span class="lvl ${esc(a.severity)}">${esc(A.word)}</span></div>
          <div class="a-msg">${esc(a.message)}</div>
          <div class="a-do"><b>What to do:</b> ${esc(a.gear_advice)}</div></li>`;
      }).join("")
    : `<li class="alert-none">✓ No snow, cold or wind warnings from our checks for ${esc(shortName(v.site))} in the next 3 days.</li>`;

  const gear = v.report.readiness?.gear_checklist || [];
  $("packList").innerHTML = gear.length ? gear.map((g) => `<span class="chip">✓ ${esc(g)}</span>`).join("") : `<span class="sub">Standard trekking layers.</span>`;
}

function renderDepth(v) {
  const wrap = $("depthChart");
  const name = shortName(v.site);
  const ti = Math.max(0, v.fc.dates.indexOf(todayKey()));
  const series = [...v.past.avg.map((a) => ({ ...a, past: true })), ...v.fc.avg.slice(ti, ti + 7).map((a) => ({ ...a, past: false }))];
  const pts = series.map((a, i) => ({ a, i })).filter(({ a }) => a.n && isNum(a.depth));
  if (!pts.length) {
    wrap.innerHTML = `<p class="empty-note">No snow-depth estimates are available yet. Press Refresh.</p>`;
    $("depthSentence").textContent = "";
    return;
  }
  const n = series.length;
  const padL = 44, padR = 8, padT = 14, padB = 46;
  const W = chartWidth(wrap, n, 40, padL + padR);
  const H = 220;
  const colW = (W - padL - padR) / n;
  const x = (i) => padL + colW * (i + 0.5);
  const yMax = niceMax(Math.max(5, ...pts.map(({ a }) => a.depthHi ?? a.depth)));
  const y = (val) => padT + (1 - val / yMax) * (H - padT - padB);
  let body = "";
  [0, yMax / 2, yMax].forEach((tv) => {
    body += `<line x1="${padL}" x2="${W - padR}" y1="${y(tv)}" y2="${y(tv)}" class="${tv === 0 ? "baseline" : "gridline"}"/><text x="${padL - 8}" y="${y(tv) + 4}" text-anchor="end" class="ax">${tv}${tv === yMax ? " cm" : ""}</text>`;
  });
  const todayIdx = series.findIndex((a) => !a.past);
  if (todayIdx > 0) {
    const tx = padL + colW * todayIdx;
    body += `<line x1="${tx}" x2="${tx}" y1="${padT}" y2="${H - padB}" stroke="var(--text-2)" stroke-dasharray="3 3"/>
      <text x="${tx + 4}" y="${padT + 10}" class="ax">forecast →</text><text x="${tx - 4}" y="${padT + 10}" text-anchor="end" class="ax">← estimated</text>`;
  }
  const band = pts.filter(({ a }) => isNum(a.depthLo) && isNum(a.depthHi));
  if (band.length > 1) {
    body += `<polygon points="${band.map(({ a, i }) => `${x(i)},${y(a.depthHi)}`).join(" ")} ${band.map(({ a, i }) => `${x(i)},${y(a.depthLo)}`).reverse().join(" ")}" fill="var(--depth)" opacity="0.14"/>`;
  }
  body += `<polyline points="${pts.map(({ a, i }) => `${x(i)},${y(a.depth)}`).join(" ")}" fill="none" stroke="var(--depth)" stroke-width="2" stroke-linejoin="round"/>`;
  pts.forEach(({ a, i }) => {
    body += `<g class="col"><circle cx="${x(i)}" cy="${y(a.depth)}" r="4" fill="var(--depth)" stroke="var(--surface)" stroke-width="2"/>
      <rect class="hit" x="${x(i) - colW / 2}" y="${padT}" width="${colW}" height="${H - padT}" data-i="${i}"/></g>`;
  });
  series.forEach((a, i) => {
    const isToday = a.date === todayKey();
    body += `<text x="${x(i)}" y="${H - 26}" text-anchor="middle" class="ax-strong" ${isToday ? 'style="fill:var(--accent)"' : ""}>${isToday ? "Today" : dayLabel(a.date, { short: true })}</text>
      <text x="${x(i)}" y="${H - 11}" text-anchor="middle" class="ax">${dayLabel(a.date, { dateOnly: true })}</text>`;
  });
  wrap.innerHTML = `${svgOpen(W, H, "Estimated snow on the ground")}${body}</svg>`;
  wrap.querySelectorAll(".hit").forEach((el) => {
    const a = series[Number(el.dataset.i)];
    const out = new Set((a.depthOutliers || []).map((x) => x.m.id));
    bindTip(el, () => `<div class="tt-h">${esc(longDate(a.date))} · end of day</div>${tipRows([
      { label: `Middle of ${a.depthModels} models`, value: `${fmtCm(a.depth)} cm`, strong: true },
      ...a.per.filter((p) => p.v && isNum(p.v.snow_depth_end_cm)).map((p) => ({
        label: `${p.m.meta.short}${out.has(p.m.id) ? " (left out)" : ""}`,
        value: `${fmtCm(p.v.snow_depth_end_cm)} cm`,
      })),
    ])}`);
  });
  const lastPast = [...pts].reverse().find(({ a }) => a.past);
  const future = pts.filter(({ a }) => !a.past && a.date > todayKey());
  let s = "";
  if (lastPast) {
    const a = lastPast.a;
    const range = isNum(a.depthLo) && a.depthHi - a.depthLo >= 1 ? ` (the models range from ${fmtCm(a.depthLo)} to ${fmtCm(a.depthHi)} cm)` : "";
    s = `At the end of ${dayLabel(a.date)}, the middle estimate was about ${fmtCm(a.depth)} cm of snow on the ground at ${name}${range}.`;
    const left = (a.depthOutliers || []).map((x) => `${x.m.meta.short}'s ${fmtCm(x.d)} cm`);
    if (left.length) s += ` ${left.join(" and ")} ${left.length === 1 ? "is" : "are"} left out: far above the other models, probably because its grid square sits on a glacier.`;
  }
  if (future.length) {
    const base = lastPast ? lastPast.a.depth : future[0].a.depth;
    const peak = future.reduce((b, p) => (p.a.depth > b.a.depth ? p : b), future[0]);
    const end = future[future.length - 1];
    if (peak.a.depth >= base + 1) s += ` In the coming week it may build to about ${fmtCm(peak.a.depth)} cm (${dayLabel(peak.a.date)}).`;
    else if (end.a.depth <= base - 1) s += ` With little new snow it should settle or melt to about ${fmtCm(end.a.depth)} cm by ${dayLabel(end.a.date)}.`;
    else if (base >= 1) s += " It should stay about the same over the coming week.";
  }
  $("depthSentence").textContent = s.trim();
}

const IMD_SHORT = { GREEN: "No warning", YELLOW: "Be aware", ORANGE: "Be prepared", RED: "Take action", UNKNOWN: "—" };

function renderImdExtras(v) {
  const box = $("imdExtra");
  const card = $("imdObsCard");
  const x = state.data?.imd_extras;
  const sim = String(state.data?.mode || "").startsWith("simulated");
  if (sim || !x || x.error) {
    box.innerHTML = sim ? "" : `<p class="fine">More IMD details (5-day outlook, Joshimath forecast, measured rain) appear after the next live check.</p>`;
    card.innerHTML = "";
    return;
  }
  const name = shortName(v.site);
  let html = "";

  // 5-day district outlook + nowcast
  if (Array.isArray(x.warnings) && x.warnings.length) {
    html += `<h3 class="chart-title">IMD outlook for Chamoli district, next ${x.warnings.length} days</h3><div class="imd-days">${x.warnings
      .map((w) => {
        const L = IMD_LEVELS[w.color] || IMD_LEVELS.UNKNOWN;
        const what = w.hazards && w.hazards.length ? w.hazards.join(", ") : IMD_SHORT[w.color] || w.summary;
        return `<div class="imd-day ${esc(w.color)}"><span class="d">${w.date ? esc(dayLabel(w.date, { todayAware: true })) : esc(w.day)}</span><span class="w">${L.icon} ${esc(what)}</span></div>`;
      })
      .join("")}</div>`;
    const issued = x.warnings[0]?.issued;
    html += `<p class="fine">Each day runs 08:30 to 08:30 IST${issued ? ` · issued ${esc(dayLabel(issued))}` : ""} · <a href="${esc(safeHref(x.links?.district_forecast_pdf, "https://mausam.imd.gov.in/dehradun/"))}" target="_blank" rel="noopener noreferrer">IMD Dehradun 7-day district forecast (PDF) ↗</a></p>`;
  }
  const nc = x.nowcast;
  const nowHM = new Date(Date.now() + IST_OFFSET_MS).toISOString().slice(11, 16);
  if (nc && !nc.error && nc.issue_date === todayKey() && (!nc.valid_until || nc.valid_until > nowHM)) {
    const L = IMD_LEVELS[nc.color] || IMD_LEVELS.UNKNOWN;
    html += `<p class="nowcast">${L.icon} <b>Next few hours (IMD nowcast):</b> ${esc(nc.summary)}${nc.issued_at ? ` · issued ${esc(nc.issued_at)}, valid until ${esc(nc.valid_until)} IST` : ""}</p>`;
  }
  box.innerHTML = html;

  // Joshimath forecast + measured rain + recent alerts
  let cards = "";
  const jf = Array.isArray(x.joshimath_forecast) ? x.joshimath_forecast : [];
  if (jf.length) {
    const diff = v.site.elevation_m - 1875;
    const colder = Math.round((diff / 1000) * 6.5);
    cards += `<div class="card"><div class="card-head"><div><h2>IMD forecast for Joshimath town</h2>
      <p class="sub">Official IMD forecast for the town at about 1,875 m, the nearest IMD forecast point</p></div></div>
      <div class="table-wrap"><table class="simple"><thead><tr><th>Day</th><th>Low / high</th><th>IMD says</th></tr></thead><tbody>${jf
        .map((r) => `<tr><td>${esc(dayLabel(r.date, { todayAware: true }))}</td><td class="num">${fmtDeg(r.min_c)} / ${fmtDeg(r.max_c)}</td><td>${esc(r.remarks)}</td></tr>`)
        .join("")}</tbody></table></div>
      ${colder > 0 ? `<p class="sentence">${esc(name)} is ${diff.toLocaleString("en-IN")} m higher than Joshimath, so expect it to be roughly <strong>${colder} °C colder</strong> than these numbers.</p>` : ""}</div>`;
  }
  const hist = Array.isArray(x.rainfall_history) ? x.rainfall_history : [];
  if (hist.length) {
    const latest = hist[hist.length - 1];
    cards += `<div class="card"><div class="card-head"><div><h2>Measured by IMD: rain and melted snow</h2>
      <p class="sub">Chamoli district average of IMD rain gauges (mostly valley towns), 24 hours to 08:30 IST</p></div></div>
      <div class="rain-row">${hist
        .map((r) => `<div class="rain-day"><b>${isNum(r.actual_mm) ? `${r.actual_mm} mm` : "—"}</b><span>${esc(dayLabel(r.date))}</span></div>`)
        .join("")}</div>
      <p class="sentence">Latest: <strong>${isNum(latest.actual_mm) ? `${latest.actual_mm} mm of water` : "no value"}</strong> for the 24 hours to 08:30 IST on ${esc(dayLabel(latest.date))}${isNum(latest.normal_mm) ? ` (normal for the date: ${latest.normal_mm} mm)` : ""}.
      ${hist.length < 7 ? "IMD only publishes the latest day, so this list grows as the app keeps checking." : ""}</p>
      <p class="fine">This is water in mm (rain plus melted snow) measured in the valleys, not snow depth at the campsites. The water in 1 mm would make about 0.7 cm of fresh snow. Source: IMD district-wise rainfall.</p></div>`;
  }
  // Judged against the viewer's clock, so a hosted copy built hours ago still shows the right state.
  const nowMs = Date.now();
  const fmtIST = (iso) => new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit", timeZone: "Asia/Kolkata" });
  const ALERT_STATES = {
    active: { rank: 0, tag: "Active now" },
    upcoming: { rank: 1, tag: "Coming up" },
    unknown: { rank: 2, tag: "" }, // no end time given
    expired: { rank: 3, tag: "Expired" },
  };
  const alertState = (a) => {
    const start = Date.parse(a.effective || ""), end = Date.parse(a.expires || "");
    if (Number.isFinite(end) && end <= nowMs) return "expired";
    if (Number.isFinite(start) && start > nowMs) return "upcoming";
    return Number.isFinite(end) ? "active" : "unknown";
  };
  const alerts = (Array.isArray(x.alerts) ? x.alerts : [])
    .map((a) => ({ ...a, state: alertState(a) }))
    .sort((a, b) => ALERT_STATES[a.state].rank - ALERT_STATES[b.state].rank); // stable: newest first within each group
  const inForce = alerts.filter((a) => a.state === "active").length;
  const comingUp = alerts.filter((a) => a.state === "upcoming").length;
  const alertSummary = inForce
    ? `<strong>${inForce === 1 ? "1 official alert is" : `${inForce} official alerts are`} in force now</strong> for the trek area.`
    : comingUp
      ? `No alert is in force right now, but <strong>${comingUp === 1 ? "1 alert starts" : `${comingUp} alerts start`} soon</strong>.`
      : alerts.some((a) => a.state === "expired") && alerts.every((a) => a.state === "expired")
        ? "No official alert is in force right now. The ones below have ended and are kept for reference."
        : "";
  cards += `<div class="card"><div class="card-head"><div><h2>Official alerts covering the trek, last 7 days</h2>
    <p class="sub">IMD / Uttarakhand SDMA alerts from NDMA SACHET whose area includes the campsites</p></div></div>${alerts.length
      ? `${alertSummary ? `<p class="sentence">${alertSummary}</p>` : ""}<ul class="alert-list">${alerts
          .map((a) => {
            const tag = ALERT_STATES[a.state].tag;
            const when = a.effective && a.expires
              ? `Valid ${esc(fmtIST(a.effective))} → ${esc(fmtIST(a.expires))} IST`
              : a.effective ? `From ${esc(fmtIST(a.effective))} IST` : "";
            return `<li class="alert-item ${a.state}"><span class="ico" aria-hidden="true">📣</span>
            <div class="a-title">${esc(a.event || "Weather alert")}${tag ? `<span class="lvl st-${a.state}">${tag}</span>` : ""}${a.severity ? `<span class="lvl ADVISORY">${esc(a.severity)}</span>` : ""}</div>
            <div class="a-msg">${esc(a.title)}</div>
            <div class="a-do">${when}${a.sender ? `${when ? " · " : ""}${esc(a.sender)}` : ""} · <a href="${esc(safeHref(a.url, "https://sachet.ndma.gov.in/"))}" target="_blank" rel="noopener noreferrer">official alert ↗</a></div></li>`;
          })
          .join("")}</ul>`
      : `<p class="alert-none">${x.alerts?.error ? "Couldn't reach NDMA SACHET right now." : "No official alerts for this area in the last 7 days."}</p>`}</div>`;
  card.innerHTML = cards;
}

function renderConditionsTab(v) {
  renderSafety(v);
  renderImdExtras(v);
  renderDepth(v);
}

/* ---------------- satellite tab ---------------- */
async function loadSatellite(force = false) {
  if (state.satelliteLoading || (state.satellite && !force)) return;
  if (!force && state.satelliteError && Date.now() - state.satelliteError.at < 30000) return; // brief back-off
  state.satelliteLoading = true;
  try {
    const res = await fetch(STATIC ? `${API.satellite}?t=${Date.now()}` : API.satellite);
    const payload = res.ok ? await res.json() : null;
    if (!res.ok || payload?.error) throw new Error(payload?.error || `HTTP ${res.status}`);
    state.satellite = { ok: true, payload };
    state.satelliteError = null;
  } catch (err) {
    state.satelliteError = { message: err.message, at: Date.now() }; // not cached as data: the next visit retries
  } finally {
    state.satelliteLoading = false;
  }
  const tab = currentTab();
  if (state.view && (tab === "satellite" || tab === "map")) renderTab(tab);
}
const SAT_STATUS = {
  clear: { word: "Clear view", cls: "good" },
  partly_cloudy: { word: "Partly cloudy", cls: "warn" },
  cloudy: { word: "Cloudy: ground hidden", cls: "muted" },
  no_image: { word: "No picture", cls: "muted" },
  not_yet: { word: "Not processed yet", cls: "muted" },
};
const CAMP_WORDS = { snow: "snow seen", no_snow: "no snow seen", cloud: "hidden by cloud", unknown: "no reading" };

function markersSvg(camps, box, selectedId) {
  const w = box.max_lon - box.min_lon;
  const h = box.max_lat - box.min_lat;
  return `<svg class="sat-marks" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${camps
    .filter((c) => c.lon >= box.min_lon && c.lon <= box.max_lon && c.lat >= box.min_lat && c.lat <= box.max_lat)
    .map((c) => {
      const x = ((c.lon - box.min_lon) / w) * 100;
      const y = ((box.max_lat - c.lat) / h) * 100;
      return `<circle cx="${x.toFixed(2)}" cy="${y.toFixed(2)}" r="${c.id === selectedId ? 1.9 : 1.3}" class="${c.id === selectedId ? "sel" : ""}"/>`;
    })
    .join("")}</svg>`;
}
function markerLabels(camps, box, selectedId, onlySelected = false) {
  const w = box.max_lon - box.min_lon;
  const h = box.max_lat - box.min_lat;
  return camps
    .filter((c) => c.lon >= box.min_lon && c.lon <= box.max_lon && c.lat >= box.min_lat && c.lat <= box.max_lat)
    .filter((c) => !onlySelected || c.id === selectedId)
    .map((c) => `<span class="sat-label ${c.id === selectedId ? "sel" : ""}" style="left:${(((c.lon - box.min_lon) / w) * 100).toFixed(2)}%;top:${(((box.max_lat - c.lat) / h) * 100).toFixed(2)}%">${esc(shortName(c))}</span>`)
    .join("");
}

const S2_WORDS = { snow: "snow", patchy: "patchy snow", no_snow: "no snow", cloud: "cloud", unknown: "can't tell (deep shadow)" };
const S2_ICONS = { snow: "❄️", patchy: "🌨️", no_snow: "🟫", cloud: "☁️", unknown: "·" };
// Sentinel-1 radar sees wet (melting) snow only; dry, cold snow is nearly invisible to it.
const S1_WORDS = { wet: "wet snow", some_wet: "some wet snow", no_wet: "no wet snow", unknown: "can't tell (steep slopes)" };
const S1_ICONS = { wet: "💧", some_wet: "💧", no_wet: "◦", unknown: "·" };
const S1_PASS = { morning: "early-morning pass", evening: "evening pass" };
const s1Pct = (cv) => (cv.status === "wet" || cv.status === "some_wet" ? ` (${Math.round(cv.wet_pct)}%)` : "");

function satelliteSummary(p, campId, name) {
  const parts = [];
  const s2 = (p.sentinel2 || []).find((sc) => sc.camps?.[campId] && !["cloud", "unknown"].includes(sc.camps[campId].status));
  if (s2) {
    const c = s2.camps[campId];
    parts.push(c.status === "no_snow"
      ? `Sentinel-2's sharp picture from <strong>${esc(longDate(s2.date))}</strong> shows <strong>no snow</strong> around ${esc(name)}.`
      : `Sentinel-2's sharp picture from <strong>${esc(longDate(s2.date))}</strong> shows <strong>${esc(S2_WORDS[c.status])}</strong> around ${esc(name)} (about ${Math.round(c.snow_pct)}% of the ground it could see within about half a kilometre).`);
  }
  const got = (p.daily || []).filter((d) => d.available);
  const lastSeen = [...got].reverse().find((d) => d.camps?.[campId] && !["cloud", "unknown"].includes(d.camps[campId].status));
  if (lastSeen && (!s2 || lastSeen.date > s2.date)) {
    parts.push(`The daily satellite's latest clear look, on ${esc(dayLabel(lastSeen.date))}, ${lastSeen.camps[campId].status === "snow" ? "saw snow there" : "saw no snow there"}.`);
  }
  const cloudy = got.filter((d) => d.status === "cloudy").map((d) => dayLabel(d.date, { short: true }));
  if (cloudy.length) parts.push(`Cloud hid the ground on ${esc(cloudy.join(", "))}, often while snow was falling.`);
  const s1 = (p.sentinel1 || []).find((sc) => sc.wet_snow?.camps?.[campId] && sc.wet_snow.camps[campId].status !== "unknown");
  if (s1) {
    const c = s1.wet_snow.camps[campId];
    parts.push(c.status === "no_wet"
      ? `Sentinel-1 radar on ${esc(dayLabel(s1.date))} found <strong>no wet snow</strong> around ${esc(name)}. Radar can't see dry, powdery snow, so that doesn't rule out snow.`
      : `Sentinel-1 radar on ${esc(dayLabel(s1.date))} found <strong>${esc(S1_WORDS[c.status])}</strong> on about ${Math.round(c.wet_pct)}% of the ground around ${esc(name)}: snow that was melting or holding water.`);
  }
  return parts.length ? parts.join(" ") : "No clear satellite pictures of these days yet.";
}

function renderSatellite(v) {
  const root = $("satelliteRoot");
  if (!state.satellite) {
    if (state.satelliteError && !state.satelliteLoading) {
      root.innerHTML = `<div class="card-head"><div><h2>Satellite check</h2><p class="sub">Satellite pictures are unavailable right now (${esc(state.satelliteError.message)}).</p></div>
        <button class="btn btn-small" id="satRetry" type="button">Try again</button></div>`;
      $("satRetry").addEventListener("click", () => {
        root.querySelector(".sub").textContent = "Loading satellite pictures…";
        loadSatellite(true);
      });
      return;
    }
    root.innerHTML = `<div class="card-head"><div><h2>Satellite check</h2><p class="sub">Loading satellite pictures… the first load can take up to half a minute.</p></div></div>`;
    loadSatellite();
    return;
  }
  const p = state.satellite.payload;
  const camps = p.camps || [];
  const name = shortName(v.site);
  const campId = v.site.id;
  const overlay = state.satOverlay !== false;
  const s2Mode = state.s2Mode || "snow";
  const s2 = Array.isArray(p.sentinel2) ? p.sentinel2 : [];
  const s2ByDate = Object.fromEntries(s2.map((sc) => [sc.date, sc]));
  const s1 = Array.isArray(p.sentinel1) ? p.sentinel1 : [];
  const s1ByDate = Object.fromEntries([...s1].reverse().map((sc) => [sc.date, sc])); // newest pass wins a shared date
  const s1Mode = state.s1Mode || "wet";

  // ---- cross-check table for the selected camp
  const modelByDate = Object.fromEntries(v.past.avg.concat(v.fc.avg).map((a) => [a.date, a]));
  const rows = p.daily.map((d) => {
    const a = modelByDate[d.date];
    const model = a && a.n ? (a.snow >= 0.5 ? `${fmtCm(a.snow)} cm` : a.per.some((q) => (q.v?.snowfall_sum_cm ?? 0) >= 0.1) ? "trace" : "none") : "—";
    const camp = d.available ? d.camps?.[campId]?.status || "unknown" : null;
    const daily = !d.available ? `· ${SAT_STATUS[d.status]?.word || "No picture"}` : `${camp === "snow" ? "❄️" : camp === "no_snow" ? "🟫" : camp === "cloud" ? "☁️" : "·"} ${CAMP_WORDS[camp]}`;
    const sc = s2ByDate[d.date];
    const sv = sc?.camps?.[campId];
    const sharp = sv ? `${S2_ICONS[sv.status]} ${S2_WORDS[sv.status]}${sv.status === "snow" || sv.status === "patchy" ? ` (${Math.round(sv.snow_pct)}%)` : ""}` : sc ? "no reading" : "<span class=\"muted\">no pass</span>";
    const rc = s1ByDate[d.date];
    const rv = rc?.wet_snow?.camps?.[campId];
    const radar = rv ? `${S1_ICONS[rv.status]} ${S1_WORDS[rv.status]}${s1Pct(rv)}` : rc ? "no reading" : "<span class=\"muted\">no pass</span>";
    return `<tr><td>${esc(dayLabel(d.date, { todayAware: true }))}</td><td class="num">${esc(model)}</td><td>${esc(daily)}</td><td>${sharp}</td><td>${radar}</td></tr>`;
  }).join("");

  // ---- Sentinel-2 (10 m)
  const s2Html = s2.length
    ? `<div class="sharp-grid s2">${s2.map((sc) => {
        const chips = camps.map((c) => {
          const cv = sc.camps?.[c.id];
          if (!cv) return "";
          const pct = cv.status === "snow" || cv.status === "patchy" ? ` ${Math.round(cv.snow_pct)}%` : "";
          return `<span class="camp-chip ${cv.status}${c.id === campId ? " sel" : ""}">${S2_ICONS[cv.status]} ${esc(shortName(c))}${pct}</span>`;
        }).join("");
        return `<figure class="sat-card sharp"><div class="sat-img-wrap s2">
            <img class="sat-img" src="${esc(s2Mode === "snow" ? sc.snow_url : sc.photo_url)}" alt="Sentinel-2 ${s2Mode === "snow" ? "snow-versus-cloud" : "natural colour"} view of the trek area on ${esc(longDate(sc.date))}" loading="lazy" width="760" height="705">
            ${markersSvg(camps, p.s2_box, campId)}${markerLabels(camps, p.s2_box, campId)}</div>
          <figcaption><b>${esc(longDate(sc.date))}</b>
            <span class="chip-s ${sc.region && sc.region.cloud_pct < 30 ? "good" : "warn"}">${sc.region ? `${Math.round(sc.region.cloud_pct)}% cloud · ${Math.round(sc.region.snow_pct)}% of the area snow-covered` : "statistics unavailable"}</span>
            <span class="camp-chips">${chips}</span>
            <span class="fine">${esc(sc.platform)} · ${esc(sc.time_ist)} IST · ${daysAgo(sc.date)}${sc.older_clear ? " · the latest cloud-free picture (the newer ones are cloudy)" : ""}</span></figcaption></figure>`;
      }).join("")}</div>`
    : `<p class="alert-none">No Sentinel-2 picture of the area in the last 12 days.</p>`;

  // ---- Sentinel-1 radar (wet snow, through cloud)
  const s1Html = s1.length
    ? `<div class="sharp-grid s2">${s1.map((sc) => {
        const ws = sc.wet_snow;
        const chips = ws ? camps.map((c) => {
          const cv = ws.camps?.[c.id];
          if (!cv) return "";
          return `<span class="camp-chip ${cv.status}${c.id === campId ? " sel" : ""}">${S1_ICONS[cv.status]} ${esc(shortName(c))}${s1Pct(cv)}</span>`;
        }).join("") : "";
        const showWet = s1Mode === "wet" && sc.snow_url;
        const region = ws?.region;
        const chip = region && region.wet_pct != null
          ? `<span class="chip-s ${region.wet_pct >= 5 ? "info" : "muted"}">${region.wet_pct < 1 ? "almost no" : `${Math.round(region.wet_pct)}% of the area`} wet snow</span>`
          : `<span class="chip-s muted">${ws ? "no usable ground" : "no snow-free pass to compare with yet"}</span>`;
        return `<figure class="sat-card sharp"><div class="sat-img-wrap s2 radar">
            <img class="sat-img" src="${esc(sc.photo_url)}" alt="Sentinel-1 radar picture of the trek area on ${esc(longDate(sc.date))}" loading="lazy" width="760" height="705">
            ${showWet ? `<img class="sat-img over wet" src="${esc(sc.snow_url)}" alt="" loading="lazy" width="760" height="705">` : ""}
            ${markersSvg(camps, p.s2_box, campId)}${markerLabels(camps, p.s2_box, campId)}</div>
          <figcaption><b>${esc(longDate(sc.date))}</b>
            ${chip}
            <span class="camp-chips">${chips}</span>
            <span class="fine">${esc(sc.platform)} · ${esc(sc.time_ist)} IST, ${esc(S1_PASS[sc.pass] || "pass")} · ${daysAgo(sc.date)}${sc.reference ? ` · compared with ${esc(dayLabel(sc.reference.date))}` : ""}${sc.covers_view ? "" : " · dark edge: outside this pass"}</span></figcaption></figure>`;
      }).join("")}</div>`
    : `<p class="alert-none">No Sentinel-1 radar pass over the trek in the last 2 weeks.</p>`;

  // ---- daily views (500 m)
  const cards = p.daily.map((d) => {
    const st = SAT_STATUS[d.status] || SAT_STATUS.no_image;
    if (!d.available) {
      return `<figure class="sat-card empty"><div class="sat-img-wrap blank"><span>${esc(st.word)}</span></div>
        <figcaption><b>${esc(dayLabel(d.date, { todayAware: true }))}</b><span class="chip-s ${st.cls}">${esc(st.word)}</span>
        <span class="fine">${d.status === "not_yet" ? "Today's pass is usually ready by evening." : "No satellite covered the area."}</span></figcaption></figure>`;
    }
    const seen = (k) => camps.filter((c) => d.camps?.[c.id]?.status === k).map((c) => shortName(c));
    const snowAt = seen("snow");
    const bareAt = seen("no_snow");
    const cloudAt = seen("cloud");
    return `<figure class="sat-card"><div class="sat-img-wrap">
        <img class="sat-img" src="${esc(d.photo_url)}" alt="Satellite photo of the Kuari Pass area on ${esc(longDate(d.date))}" loading="lazy" width="345" height="400">
        ${overlay ? `<img class="sat-img over" src="${esc(d.snow_url)}" alt="" loading="lazy" width="345" height="400">` : ""}
        ${markersSvg(camps, p.region, campId)}${markerLabels(camps, p.region, campId, true)}
      </div>
      <figcaption><b>${esc(dayLabel(d.date, { todayAware: true }))}</b><span class="chip-s ${st.cls}">${esc(st.word)} · ${Math.round(d.cloud_pct)}% cloud</span>
        ${snowAt.length ? `<span class="camp-line">❄️ Snow seen near: ${esc(snowAt.join(", "))}</span>` : ""}
        ${bareAt.length ? `<span class="camp-line">🟫 No snow at: ${esc(bareAt.join(", "))}</span>` : ""}
        ${cloudAt.length ? `<span class="camp-line">☁️ Hidden by cloud: ${esc(cloudAt.join(", "))}</span>` : ""}
        <span class="fine">${esc(d.satellite_label)}</span></figcaption></figure>`;
  }).join("");

  // ---- Landsat (30 m, NASA HLS)
  const hls = Array.isArray(p.hls) ? p.hls : [];
  const newest = hls[0];
  const clear = hls.find((x) => isNum(x.cloud_pct) && x.cloud_pct <= 40);
  const sharp = [newest, clear && clear !== newest ? clear : null].filter(Boolean);
  const hlsHtml = sharp.length
    ? `<div class="sharp-grid">${sharp.map((x) => `<figure class="sat-card sharp"><div class="sat-img-wrap tall">
          <img class="sat-img" src="${esc(x.photo_url)}" alt="${esc(x.label)} view of the trek on ${esc(longDate(x.date))}" loading="lazy" width="452" height="600">
          ${markersSvg(camps, p.trek, campId)}${markerLabels(camps, p.trek, campId)}</div>
          <figcaption><b>${esc(longDate(x.date))}</b><span class="chip-s ${isNum(x.cloud_pct) && x.cloud_pct <= 40 ? "good" : "muted"}">${isNum(x.cloud_pct) ? `${Math.round(x.cloud_pct)}% cloud` : "cloud unknown"}</span>
          <span class="fine">${esc(x.label)} · ${x === newest ? "newest scene" : "latest clear scene"}${isNum(x.cloud_pct) && x.cloud_pct >= 80 ? " · mostly cloud: the ground can't be seen" : ""}</span></figcaption></figure>`).join("")}</div>`
    : `<p class="alert-none">No Landsat scene has been processed for the trek in the last 3 weeks.</p>`;

  root.innerHTML = `<div class="card-head"><div><h2>Satellite check</h2>
      <p class="sub">Real pictures of the Kuari Pass area to cross-check the snow: sharp Sentinel-2 views and Sentinel-1 radar every few days, plus a daily NASA/NOAA view</p></div></div>
    <div class="sentences"><p>${satelliteSummary(p, campId, name)}</p></div>
    <h3 class="chart-title">Cross-check for ${esc(name)}: models vs satellites</h3>
    <div class="table-wrap narrow"><table class="simple"><thead><tr><th>Day</th><th>Models: new snow</th><th>Daily satellite (500 m)</th><th>Sentinel-2 (10 m)</th><th>Sentinel-1 radar</th></tr></thead><tbody>${rows}</tbody></table></div>

    <div class="sat-section"><div class="card-head"><div><h3 class="sec-title">Sharp views: Sentinel-2 (10 m)</h3>
      <p class="sub">The sharpest free pictures. A Sentinel-2 satellite passes about every 5 days, around 10:50 IST.</p></div>
      <div class="seg"><button class="seg-btn ${s2Mode === "snow" ? "active" : ""}" data-s2="snow" type="button">Snow in blue</button><button class="seg-btn ${s2Mode === "photo" ? "active" : ""}" data-s2="photo" type="button">Natural colour</button></div></div>
      ${s2Mode === "snow" ? `<p class="fine legend-line"><i class="sw" style="background:#22e0ff"></i> snow and ice · <i class="sw" style="background:#fff;border:1px solid var(--border)"></i> cloud · <i class="sw" style="background:#3fa34d"></i> forest and grass · <i class="sw" style="background:#a0603a"></i> bare ground</p>` : `<p class="fine legend-line">In natural colour, snow and cloud both look white. Switch to "Snow in blue" to tell them apart.</p>`}
      ${s2Html}
      <p class="fine">Percentages are the share of the ground the satellite could see (cloud and deep shadow left out) within about half a kilometre of each campsite that ESA's scene classification marks as snow. When most of that area is hidden, the campsite shows as cloud or "can't tell".</p></div>

    <div class="sat-section"><div class="card-head"><div><h3 class="sec-title">Radar views: Sentinel-1 (sees through cloud)</h3>
      <p class="sub">Radar works through cloud and in the dark. A Sentinel-1 pass comes about every 4 days, near 06:10 or 18:10 IST.</p></div>
      <div class="seg"><button class="seg-btn ${s1Mode === "wet" ? "active" : ""}" data-s1="wet" type="button">Wet snow in blue</button><button class="seg-btn ${s1Mode === "radar" ? "active" : ""}" data-s1="radar" type="button">Radar only</button></div></div>
      <p class="fine">${s1Mode === "wet" ? `<span class="sw-inline" style="background:#2563eb"></span> wet (melting) snow. ` : ""}Grey radar picture: bright = rough ground or slopes facing the satellite, dark = smooth ground, water or wet snow.</p>
      <div class="note-box"><b>What radar can and can't see.</b> Each pass is compared with a snow-free pass from October on the same orbit. Where the radar echo has dropped by 3 dB or more, the snow holds liquid water: it is wet or melting. Dry, cold, powdery snow is almost invisible to this radar, so <i>no blue does not mean no snow</i>. Use Sentinel-2 above for whether snow is lying, and radar for whether it is melting, even on cloudy days. At dawn the snow is usually frozen, and frozen ground can darken the radar a little too, so trust the evening passes more.</div>
      ${s1Html}
      <p class="fine">Percentages are the share of the usable ground within about half a kilometre of each campsite that the radar marks as wet snow. Very steep slopes the radar can't see well are left out. Method after Nagler &amp; Rott (2016), simplified: the drop in VV and VH backscatter, averaged and smoothed over about 200 m.</p></div>

    <div class="sat-section"><div class="card-head"><div><h3 class="sec-title">Daily views (500 m): NASA / NOAA, last ${p.daily.length - 1} days</h3>
      <p class="sub">One picture a day around midday. Blurrier, but it shows the days in between, including cloudy ones.</p></div>
      <div class="seg"><button class="seg-btn ${overlay ? "active" : ""}" data-sat="1" type="button">Photo + snow map</button><button class="seg-btn ${overlay ? "" : "active"}" data-sat="0" type="button">Photo only</button></div></div>
      <div class="sat-legend"><span><i class="sw ndsi1"></i>a little snow</span><span><i class="sw ndsi2"></i>mostly snow</span><span><i class="sw ndsi3"></i>fully snow-covered</span>
        <span>White, puffy = cloud · no colour = no snow, or hidden by cloud</span>
        <span><i class="sw" style="background:#ffd23f;border-radius:50%"></i>${esc(name)}</span></div>
      <div class="sat-grid">${cards}</div></div>

    <details class="sat-section more"><summary>Landsat 8/9 views (30 m)</summary>
      <p class="sub">Landsat passes about every 8 days here, so these are often older.</p>
      ${hlsHtml}
      ${hls.length ? `<p class="fine">Scenes in the last 3 weeks: ${esc(hls.map((x) => `${dayLabel(x.date)} (${isNum(x.cloud_pct) ? Math.round(x.cloud_pct) + "% cloud" : "?"})`).join(" · "))}</p>` : ""}
    </details>
    <p class="fine">Each square on the daily snow map is about half a kilometre across, so small patches can be missed or misplaced. ${esc(p.attribution)}</p>`;

  root.querySelectorAll("[data-sat]").forEach((b) => b.addEventListener("click", () => {
    state.satOverlay = b.dataset.sat === "1";
    renderSatellite(state.view);
  }));
  root.querySelectorAll("[data-s2]").forEach((b) => b.addEventListener("click", () => {
    state.s2Mode = b.dataset.s2;
    renderSatellite(state.view);
  }));
  root.querySelectorAll("[data-s1]").forEach((b) => b.addEventListener("click", () => {
    state.s1Mode = b.dataset.s1;
    renderSatellite(state.view);
  }));
}

/* ---------------- tabs + orchestration ---------------- */
function currentTab() {
  const h = location.hash.replace("#", "");
  return TABS.includes(h) ? h : "forecast";
}
function renderTab(tab) {
  const v = state.view;
  if (!v) return;
  if (tab === "forecast") renderForecastTab(v);
  else if (tab === "hourly") renderHourly(v);
  else if (tab === "conditions") renderConditionsTab(v);
  else if (tab === "satellite") renderSatellite(v);
  else if (tab === "map") renderMapTab(v);
}

/* ---------------- map tab (Leaflet, see map.js) ---------------- */
// The recorded GPS trek (web/trail.json, made by `app.py import-trail`). Loaded once, on first use of the map.
function loadTrail() {
  if (state.trail !== undefined || state.trailLoading) return;
  state.trailLoading = true;
  fetch(STATIC?.page_version ? `trail.json?v=${STATIC.page_version}` : "trail.json")
    .then((r) => (r.ok ? r.json() : null))
    .catch(() => null)
    .then((t) => {
      state.trail = t && Array.isArray(t.tracks) && t.tracks.length ? t : null;
      state.trailLoading = false;
      if (currentTab() === "map" && state.view) renderMapTab(state.view);
    });
}
function renderMapTab(v) {
  if (!state.satellite) loadSatellite(); // overlays appear once the satellite list is loaded
  loadTrail();
  const sat = state.satellite?.ok ? state.satellite.payload : null;
  const s2 = sat?.sentinel2?.[0];
  const s1 = (sat?.sentinel1 || []).find((sc) => sc.wet_snow);
  const camps = (state.data?.campsites || []).map((r) => {
    const c = r.campsite;
    const fc = deriveView(r).fc;
    const t0 = Math.max(0, fc.dates.indexOf(todayKey()));
    const week = fc.avg.slice(t0, t0 + 7).filter((a) => a.n);
    const total = sum(week.map((a) => a.snow));
    const s2c = s2?.camps?.[c.id];
    const s2line = s2c
      ? `<div>🛰️ Sentinel-2, ${esc(dayLabel(s2.date))}: <b>${esc(S2_WORDS[s2c.status])}${s2c.status === "snow" || s2c.status === "patchy" ? ` (${Math.round(s2c.snow_pct)}%)` : ""}</b></div>`
      : "";
    const s1c = s1?.wet_snow?.camps?.[c.id];
    const s1line = s1c && s1c.status !== "unknown"
      ? `<div>📡 Radar, ${esc(dayLabel(s1.date))}: <b>${esc(S1_WORDS[s1c.status])}${s1Pct(s1c)}</b></div>`
      : "";
    const popupHtml = `<div class="pop"><b>${esc(shortName(c))}</b>
      <div class="pop-sub">${esc(c.itinerary_day)} · ${c.elevation_m.toLocaleString("en-IN")} m (${c.elevation_ft.toLocaleString("en-IN")} ft)</div>
      <div>❄️ Next 7 days: <b>${week.length ? (total < 0.5 ? "no new snow" : `about ${fmtCm(total)} cm`) : "—"}</b></div>
      ${s2line}
      ${s1line}
      <div class="pop-actions"><button type="button" data-select-camp="${esc(c.id)}" data-tab="forecast">Forecast ›</button><button type="button" data-select-camp="${esc(c.id)}" data-tab="satellite">Satellite ›</button><button type="button" data-select-camp="${esc(c.id)}" data-tab="map">Select</button></div></div>`;
    return { id: c.id, name: c.name, short: shortName(c), elev: `${c.elevation_m.toLocaleString("en-IN")} m`, lat: c.latitude, lon: c.longitude, popupHtml };
  });
  if (!window.SnowMap) {
    $("snowMap").innerHTML = `<p class="empty-note">The map couldn't load.</p>`;
    return;
  }
  window.SnowMap.render({
    camps,
    selectedId: v.site.id,
    routeOrder: ROUTE_ORDER,
    trail: state.trail || null,
    satellite: sat,
    fmtDate: (d) => dayLabel(d),
    onSelect: (id, tab) => {
      state.campId = id;
      const url = new URL(location.href);
      url.searchParams.set("camp", id);
      if (tab) url.hash = tab;
      history.replaceState(null, "", url);
      render();
    },
  });
}
function showTab(tab, scroll = false) {
  document.querySelectorAll(".tab").forEach((a) => {
    a.classList.toggle("active", a.dataset.tab === tab);
    a.setAttribute("aria-selected", String(a.dataset.tab === tab));
  });
  document.querySelectorAll(".panel").forEach((p) => (p.hidden = p.dataset.panel !== tab));
  hideTip();
  renderTab(tab);
  if (scroll) {
    const bar = document.querySelector(".tabbar");
    if (bar.getBoundingClientRect().top < 0) bar.scrollIntoView({ block: "start" });
  }
}

function render() {
  if (!state.data) return;
  const reports = state.data.campsites || [];
  const rep = reports.find((r) => r.campsite.id === state.campId) || reports[0];
  if (!rep) return;
  state.campId = rep.campsite.id;
  state.view = deriveView(rep);
  renderHeader(state.view);
  showTab(currentTab());
}

async function loadStatus() {
  const res = await fetch(STATIC ? `${API.status}?t=${Date.now()}` : API.status);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  state.data = await res.json();
  render();
}

function currentModeBody() {
  const mode = String(state.data?.mode || "live");
  return mode.startsWith("simulated:")
    ? { mode: "simulated", scenario: mode.split(":")[1], notify: false }
    : { mode: "live", notify: false };
}
// The hosted copy: has a newer version of the page itself (code, styles, trail) been published since this
// tab loaded? An open tab keeps running its old code, so then the whole page must be reloaded.
async function newerPagePublished() {
  if (!STATIC?.page_version) return false;
  try {
    const text = await (await fetch(`config.js?t=${Date.now()}`, { cache: "no-store" })).text();
    const cfg = JSON.parse(text.slice(text.indexOf("{"), text.lastIndexOf("}") + 1));
    return Boolean(cfg.page_version) && cfg.page_version !== STATIC.page_version;
  } catch {
    return false;
  }
}

async function refreshLive(btn, body = { mode: "live", notify: false }) {
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Updating…";
  if (STATIC) {
    if (await newerPagePublished()) {
      location.reload(); // keeps the campsite and tab (they are in the URL)
      return;
    }
    // The hosted copy can't fetch on demand; reload the latest published files.
    try {
      await loadStatus();
      if (state.satellite) await loadSatellite(true);
    } catch (err) {
      alert(`Couldn't reload the forecast: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = label;
    }
    return;
  }
  try {
    const res = await fetch("api/refresh", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    state.data = await res.json();
    render();
    if (state.satellite) loadSatellite(true);
  } catch (err) {
    alert(`Couldn't update the forecast: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

function initSettings() {
  const dlg = $("settingsDialog");
  const form = $("settingsForm");
  $("settingsBtn").addEventListener("click", () => {
    const rules = state.data?.rules || {};
    const notif = state.data?.notifications || {};
    Object.entries(rules).forEach(([k, val]) => {
      if (form.elements[k]) form.elements[k].value = val;
    });
    form.elements.macos_desktop.checked = Boolean(notif.macos_desktop);
    form.elements.webhook_url.value = notif.webhook_url || "";
    form.elements.min_severity.value = notif.min_severity || "ADVISORY";
    $("settingsFeedback").textContent = "";
    dlg.showModal();
  });
  $("closeSettingsBtn").addEventListener("click", () => dlg.close());
  $("testNotifBtn").addEventListener("click", async () => {
    $("settingsFeedback").textContent = "Sending…";
    try {
      const res = await fetch("api/notifications/test", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      const r = (await res.json()).result || {};
      const parts = [];
      if (r.macos) parts.push(`Mac pop-up: ${r.macos}`);
      if (r.webhook) parts.push(`webhook: ${r.webhook}`);
      $("settingsFeedback").textContent = parts.length ? `Test alert result: ${parts.join(" · ")}` : "Nothing was sent. Turn on Mac pop-ups or add a webhook URL, then Save first.";
    } catch (err) {
      $("settingsFeedback").textContent = `Couldn't send: ${err.message}`;
    }
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rules = {};
    ["snow_watch_24h_cm", "heavy_snow_24h_cm", "snow_storm_72h_cm", "deep_snow_depth_cm", "blizzard_gust_kmh", "extreme_cold_apparent_c", "model_divergence_72h_cm"]
      .forEach((k) => (rules[k] = Number(form.elements[k].value)));
    const notifications = {
      macos_desktop: form.elements.macos_desktop.checked,
      webhook_url: form.elements.webhook_url.value.trim(),
      min_severity: form.elements.min_severity.value,
    };
    try {
      const res = await fetch("api/rules", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rules, notifications }) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      dlg.close();
      await refreshLive($("refreshBtn"), currentModeBody()); // re-check alerts with the new thresholds
    } catch (err) {
      $("settingsFeedback").textContent = `Couldn't save: ${err.message}`;
    }
  });
}

function init() {
  if (STATIC) {
    // Hosted copy: settings and on-demand fetching need the local Python server.
    $("settingsBtn").hidden = true;
    $("refreshBtn").textContent = "↻ Reload";
    $("refreshBtn").title = "Load the latest published forecast";
  }
  window.addEventListener("hashchange", () => showTab(currentTab(), true));
  document.querySelectorAll(".seg-btn[data-table]").forEach((b) =>
    b.addEventListener("click", () => {
      const tbl = b.dataset.table;
      document.querySelectorAll(`.seg-btn[data-table="${tbl}"]`).forEach((x) => x.classList.toggle("active", x === b));
      state.tables[tbl].metric = b.dataset.metric;
      if (state.view) renderForecastTab(state.view);
    })
  );
  document.querySelectorAll("input[data-rain]").forEach((cb) =>
    cb.addEventListener("change", () => {
      state.tables[cb.dataset.table].rain = cb.checked;
      if (state.view) renderForecastTab(state.view);
    })
  );
  $("refreshBtn").addEventListener("click", (e) => refreshLive(e.currentTarget));
  // Coming back to a tab left open for a while: pick up a newer version of the page if one was published.
  let hiddenAt = 0;
  document.addEventListener("visibilitychange", async () => {
    if (document.hidden) {
      hiddenAt = Date.now();
    } else if (STATIC && hiddenAt && Date.now() - hiddenAt > 5 * 60 * 1000 && (await newerPagePublished())) {
      location.reload();
    }
  });
  $("loadLiveBtn").addEventListener("click", (e) => refreshLive(e.currentTarget));
  $("shareBtn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    try {
      await navigator.clipboard.writeText(location.href);
      btn.textContent = "Copied ✓";
    } catch {
      prompt("Copy this link:", location.href);
    }
    setTimeout(() => (btn.textContent = "⧉ Copy link"), 1600);
  });
  document.addEventListener("scroll", hideTip, { passive: true });
  let lastW = window.innerWidth;
  let rt;
  window.addEventListener("resize", () => {
    clearTimeout(rt);
    rt = setTimeout(() => {
      if (window.innerWidth !== lastW) {
        lastW = window.innerWidth;
        renderTab(currentTab());
      }
    }, 150);
  });
  initSettings();
  loadStatus().catch((err) => {
    $("heroSentence").textContent = `Couldn't load the forecast: ${err.message}`;
  });
}

init();
