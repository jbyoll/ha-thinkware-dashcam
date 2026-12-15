/*
 * Dash Cam panel: a catalogue of every clip the integration has downloaded.
 *
 * Plain web component (no build step). Home Assistant sets `hass`, `narrow`
 * and `panel` on it. Data comes from the integration's WebSocket command
 * `thinkware_dashcam/clips`; videos are played through HA's own
 * `media_source/resolve_media`, which returns a signed, time-limited URL.
 */

// Category key -> label and badge colour (matches the integration's categories).
const CATEGORIES = {
  event: { label: "Event", color: "#ef4444" },
  sos: { label: "SOS", color: "#b91c1c" },
  manual: { label: "Manual", color: "#f59e0b" },
  parking: { label: "Parking event", color: "#8b5cf6" },
  motion: { label: "Parking motion", color: "#0891b2" },
  continuous: { label: "Continuous", color: "#64748b" },
};
const CHANNEL_LABEL = { F: "Front", R: "Rear", I: "Interior" };
const PAGE = 120; // cards rendered per "show more"
// Version this script was loaded as (module URL ends in ?v=<version>).
const LOADED_VERSION = new URL(import.meta.url).searchParams.get("v");

// Small helpers ----------------------------------------------------------------
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmtSize = (b) =>
  b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${Math.round(b / 1e6)} MB` : `${Math.round(b / 1e3)} kB`;
// Clip times are camera-local and have no timezone: parse as local time.
const parseLocal = (iso) => new Date(iso);
const dayKey = (d) => `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;

const CAMERA_SVG = `<svg viewBox="0 0 24 24" width="40" height="40" aria-hidden="true"><path fill="currentColor" d="M17 10.5V7a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-3.5l4 4v-11l-4 4Z"/></svg>`;

class ThinkwareDashcamPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._data = null; // { cameras: [...], clips: [...] }
    this._error = null;
    // Filter state. Continuous is off by default: it is mostly routine driving.
    this._cats = new Set(Object.keys(CATEGORIES).filter((c) => c !== "continuous"));
    this._channel = "all"; // all | F | R | I
    this._car = "all"; // all | <entry_id> (only shown with more than one camera)
    this._period = "all"; // all | 1 | 7 | 30 (days) | custom
    // "Pick dates…": day range (YYYY-MM-DD) and time-of-day window (HH:MM).
    // A window like 22:00–02:00 runs over midnight.
    this._dFrom = "";
    this._dTo = "";
    this._tFrom = "";
    this._tTo = "";
    this._mode = "list"; // list | map (map search)
    this._routes = null; // Map "<entry_id>/<clip id>" -> [[lat, lon], ...]
    this._view = null; // map search area [south, west, north, east]
    this._big = null; // the search map (see _ensureBigMap)
    this._limit = PAGE;
    this._player = null; // { key, channel } of the open clip
    this._timer = null;
  }

  // HA passes these in -----------------------------------------------------------
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.hass = hass;
    if (first) this._load();
  }
  set narrow(v) {
    this._narrow = v;
    const menu = this.shadowRoot.querySelector("ha-menu-button");
    if (menu) menu.narrow = v;
  }

  connectedCallback() {
    this._render();
    this._onKey = (e) => this._key(e);
    window.addEventListener("keydown", this._onKey);
    if (this._hass) this._load();
  }
  disconnectedCallback() {
    window.removeEventListener("keydown", this._onKey);
    clearTimeout(this._timer);
  }

  // Data ---------------------------------------------------------------------------
  async _load(force = false) {
    clearTimeout(this._timer);
    try {
      this._data = await this._hass.callWS({ type: "thinkware_dashcam/clips", force });
      this._error = null;
      // The integration was updated but this tab still runs the old panel
      // (browsers keep it until a reload). Never reload on our own: that would
      // reload the whole Home Assistant frontend. Show a notice with a Reload
      // button instead and let the user choose when.
      const v = this._data.version;
      this._newVersion = v && LOADED_VERSION && v !== LOADED_VERSION ? v : null;
    } catch (err) {
      this._error = err.message || String(err);
    }
    if (this._mode === "map") await this._loadRoutes();
    if (!this._player) this._render(); // never interrupt a playing clip
    // Refresh often while a sync is running, otherwise every 2 minutes.
    const syncing = this._data?.cameras?.some((c) => c.status === "syncing");
    this._timer = setTimeout(() => this._load(), syncing ? 10000 : 120000);
  }

  // GPS outline of every clip, for the map search. Fetched only in map mode.
  async _loadRoutes() {
    try {
      const res = await this._hass.callWS({ type: "thinkware_dashcam/routes" });
      this._routes = new Map(res.routes.map((r) => [`${r.entry_id}/${r.id}`, r.route]));
    } catch (_) {
      this._routes = this._routes || new Map(); // older integration: no routes
    }
  }

  // Clips matching the filters, newest first. In map mode only clips whose
  // route crosses the visible part of the map (useArea=false skips that, for
  // drawing the map itself).
  _filtered(useArea = true) {
    const clips = this._data?.clips || [];
    const custom = this._period === "custom";
    const since = this._period === "all" || custom ? 0 : Date.now() - Number(this._period) * 86400000;
    const map = this._mode === "map";
    return clips.filter(
      (c) =>
        (this._car === "all" || c.entry_id === this._car) &&
        this._cats.has(c.category) &&
        (this._channel === "all" || c.channels[this._channel]) &&
        (!since || parseLocal(c.recorded).getTime() >= since) &&
        (!custom || this._inDates(c.recorded)) &&
        (!map || this._routes?.has(`${c.entry_id}/${c.id}`)) &&
        (!map || !useArea || this._inView(c))
    );
  }

  // "Pick dates…" test. Clip times are "YYYY-MM-DDTHH:MM:SS", camera-local,
  // so plain string comparison is enough.
  _inDates(recorded) {
    const day = recorded.slice(0, 10);
    const hm = recorded.slice(11, 16);
    if (this._dFrom && day < this._dFrom) return false;
    if (this._dTo && day > this._dTo) return false;
    if (!this._tFrom && !this._tTo) return true;
    const a = this._tFrom || "00:00";
    const b = this._tTo || "23:59";
    return a <= b ? hm >= a && hm <= b : hm >= a || hm <= b; // a > b: over midnight
  }

  // Does the clip's route touch the visible map area? Compares the route's
  // bounding box, so a route that only passes through the view still counts.
  _inView(c) {
    if (!this._view) return true;
    const route = this._routes?.get(`${c.entry_id}/${c.id}`);
    if (!route) return false;
    const [s, w, n, e] = this._view;
    const lats = route.map((p) => p[0]);
    const lons = route.map((p) => p[1]);
    return Math.max(...lats) >= s && Math.min(...lats) <= n && Math.max(...lons) >= w && Math.min(...lons) <= e;
  }

  // Rendering ------------------------------------------------------------------------
  // Whole page: toolbar + filters, then the list (see _renderList).
  _render() {
    const root = this.shadowRoot;
    const all = this._data?.clips || [];
    const counts = {};
    for (const c of all)
      if (this._car === "all" || c.entry_id === this._car) counts[c.category] = (counts[c.category] || 0) + 1;

    if (!root.getElementById("top")) this._layout();

    root.getElementById("top").innerHTML = `
      <div class="toolbar">
        <ha-menu-button></ha-menu-button>
        <div class="title">Dash Cam</div>
        <div class="spacer"></div>
        ${this._statusHtml()}
        <button class="btn" id="sync" title="Check for the camera(s) and sync now">Sync now</button>
      </div>
      <div class="filters">
        <div class="chips">
          ${Object.entries(CATEGORIES)
            .map(
              ([k, m]) => `<button class="chip ${this._cats.has(k) ? "on" : ""}" data-cat="${k}" style="--c:${m.color}">
                 <span class="dot"></span>${m.label}<span class="count">${counts[k] || 0}</span></button>`
            )
            .join("")}
        </div>
        <div class="selects">
          ${this._multi()
            ? `<select id="car" aria-label="Car">
                 <option value="all">All cars</option>
                 ${this._data.cameras
                   .map((c) => `<option value="${esc(c.entry_id)}" ${this._car === c.entry_id ? "selected" : ""}>${esc(c.title)}</option>`)
                   .join("")}
               </select>`
            : ""}
          <select id="channel" aria-label="Camera">
            <option value="all">All cameras</option>
            ${["F", "R", "I"].map((c) => `<option value="${c}" ${this._channel === c ? "selected" : ""}>${CHANNEL_LABEL[c]}</option>`).join("")}
          </select>
          <select id="period" aria-label="Period">
            ${[["all", "All time"], ["1", "Last 24 hours"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["custom", "Pick dates…"]]
              .map(([v, l]) => `<option value="${v}" ${this._period === v ? "selected" : ""}>${l}</option>`)
              .join("")}
          </select>
          <div class="seg" role="group" aria-label="View">
            <button class="${this._mode === "list" ? "on" : ""}" data-mode="list">List</button>
            <button class="${this._mode === "map" ? "on" : ""}" data-mode="map">Map</button>
          </div>
        </div>
      </div>
      ${this._updateHtml()}`;

    // The date row is never rebuilt (that would wipe a half-typed date or
    // time); only shown/hidden, and its values set when not being edited.
    root.getElementById("range").hidden = this._period !== "custom";
    for (const [id, key] of [["dfrom", "_dFrom"], ["dto", "_dTo"], ["tfrom", "_tFrom"], ["tto", "_tTo"]]) {
      const input = root.getElementById(id);
      if (input !== root.activeElement && input.value !== this[key]) input.value = this[key];
    }

    const menu = root.querySelector("ha-menu-button");
    if (menu) {
      menu.hass = this._hass;
      menu.narrow = this._narrow;
    }
    this._wire(root);
    this._renderList();
  }

  // Fixed layout, made once. #top (toolbar + filters) is redrawn on filter
  // changes; the date row and the search map are kept (rebuilding them would
  // lose a half-typed time or the map position); #body is the clip list.
  _layout() {
    const root = this.shadowRoot;
    root.innerHTML = `<style>${STYLE}</style><div id="top"></div>
      <div class="range" id="range" hidden>
        <label>From <input type="date" id="dfrom"></label>
        <label>to <input type="date" id="dto"></label>
        <label>between <input type="time" id="tfrom"></label>
        <label>and <input type="time" id="tto"></label>
        <button class="btn small" id="clearrange">Any time of day</button>
      </div>
      <div id="mapwrap" hidden><div class="bigmap" id="bigmap"></div><div class="maptip" id="maptip"></div></div>
      <div class="content" id="body"></div><div id="playerhost"></div>`;
    // "change" fires once a date/time is complete; only the list is redrawn.
    for (const [id, key] of [["dfrom", "_dFrom"], ["dto", "_dTo"], ["tfrom", "_tFrom"], ["tto", "_tTo"]]) {
      root.getElementById(id).addEventListener("change", (e) => {
        this[key] = e.target.value;
        this._refilter(false);
      });
    }
    root.getElementById("clearrange").addEventListener("click", () => {
      this._tFrom = this._tTo = "";
      root.getElementById("tfrom").value = root.getElementById("tto").value = "";
      this._refilter(false);
    });
  }

  // The clip list, the search map and the player. Redrawn on its own when the
  // map moves or a date changes, so the filters above aren't touched.
  _renderList() {
    const root = this.shadowRoot;
    if (!root.getElementById("top")) return this._render();
    const clips = this._filtered();

    // Map search: show the map, refresh its routes and the hint under it.
    const wrap = root.getElementById("mapwrap");
    wrap.hidden = this._mode !== "map" || !this._data?.clips?.length;
    if (!wrap.hidden) {
      this._ensureBigMap();
      let tip = this._routes
        ? `${clips.length} clip${clips.length === 1 ? "" : "s"} in this part of the map. Move or zoom the map to search another area; tap a route to play it.`
        : "Loading routes…";
      if (this._routes && !this._cats.has("continuous")) tip += " Continuous driving is hidden: turn it on above to see every trip.";
      root.getElementById("maptip").textContent = tip;
    }
    root.getElementById("body").innerHTML = this._bodyHtml(clips);
    root.getElementById("playerhost").innerHTML = this._player ? this._playerHtml(clips) : "";
    this._wireList(root, clips);
    if (this._player) this._loadVideo(clips);
  }

  // Notice shown when the server runs a newer panel than this tab loaded.
  _updateHtml() {
    if (!this._newVersion) return "";
    return `<div class="update" role="status">
        <span>Dash Cam was updated to ${esc(this._newVersion)}. Reload to use the new version.</span>
        <button class="btn" id="reload">Reload</button>
      </div>`;
  }

  // More than one camera set up: show car names and the car filter.
  _multi() {
    return (this._data?.cameras?.length || 0) > 1;
  }
  _carName(entryId) {
    return this._data?.cameras?.find((c) => c.entry_id === entryId)?.title || "";
  }

  _statusHtml() {
    const cams = this._data?.cameras || [];
    return cams
      .map((c) => {
        let text = { offline: "Car away", idle: "Online", syncing: "Syncing", error: "Error" }[c.status] || c.status;
        if (c.status === "syncing" && c.run_total) {
          // e.g. "Syncing 3/40 · 8% · ~45 min left"
          text += ` ${c.run_done}/${c.run_total}`;
          if (c.progress != null) text += ` · ${Math.round(c.progress)}%`;
          if (c.eta) {
            const mins = Math.max(1, Math.round((new Date(c.eta) - Date.now()) / 60000));
            text += mins >= 90 ? ` · ~${Math.round(mins / 60)} h left` : ` · ~${mins} min left`;
          }
        }
        const title = c.last_error ? esc(c.last_error) : c.last_sync_finished ? `Last sync ${new Date(c.last_sync_finished).toLocaleString()}` : "";
        if (this._multi()) text = `${c.title}: ${text}`;
        const bar =
          c.status === "syncing" && c.progress != null
            ? `<span class="bar"><span style="width:${Math.min(100, c.progress)}%"></span></span>`
            : "";
        return `<span class="status s-${esc(c.status)}" title="${title}"><span class="dot"></span>${esc(text)}${bar}</span>`;
      })
      .join("");
  }

  _bodyHtml(clips) {
    if (this._error) return `<div class="empty">Could not load clips: ${esc(this._error)}</div>`;
    if (!this._data) return `<div class="empty">Loading…</div>`;
    if (!this._data.cameras.length) return `<div class="empty">No dash cam set up yet.</div>`;
    if (!this._data.clips.length)
      return `<div class="empty">${CAMERA_SVG}<p>No clips yet.</p><p class="sub">They appear here after the car comes home and the camera syncs.</p></div>`;
    if (this._mode === "map" && !this._routes) return "";
    if (!clips.length)
      return this._mode === "map"
        ? `<div class="empty">No clips with GPS here. Zoom out, move the map, or change the filters.</div>`
        : `<div class="empty">No clips match these filters.</div>`;

    // Group the visible page of clips by day.
    let html = "";
    let current = null;
    const shown = clips.slice(0, this._limit);
    shown.forEach((clip, i) => {
      const d = parseLocal(clip.recorded);
      const key = dayKey(d);
      if (key !== current) {
        if (current) html += `</div>`;
        current = key;
        const n = clips.filter((c) => dayKey(parseLocal(c.recorded)) === key).length;
        html += `<h2>${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric" })}<span>${n} clip${n === 1 ? "" : "s"}</span></h2><div class="grid">`;
      }
      html += this._cardHtml(clip, i);
    });
    html += `</div>`;
    if (clips.length > this._limit)
      html += `<div class="more"><button class="btn" id="more">Show more (${clips.length - this._limit} left)</button></div>`;
    return html;
  }

  _cardHtml(clip, index) {
    const m = CATEGORIES[clip.category] || { label: clip.category, color: "#64748b" };
    const ch = this._channel !== "all" && clip.channels[this._channel] ? this._channel : clip.channels.F ? "F" : Object.keys(clip.channels)[0];
    const thumb = clip.channels[ch]?.thumb;
    const time = parseLocal(clip.recorded).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    return `
      <button class="card" data-index="${index}" aria-label="${esc(m.label)} ${esc(time)}">
        <div class="thumb">
          ${thumb ? `<img src="${esc(thumb)}" loading="lazy" alt="">` : `<div class="ph">${CAMERA_SVG}</div>`}
          <span class="badge" style="background:${m.color}">${esc(m.label)}</span>
          <span class="chans">${Object.keys(clip.channels).sort().map((c) => `<span>${c}</span>`).join("")}</span>
        </div>
        ${this._telHtml(clip)}
        <div class="meta"><span class="time">${esc(time)}${this._multi() ? `<span class="car">${esc(this._carName(clip.entry_id))}</span>` : ""}</span><span class="size">${fmtSize(clip.size)}</span></div>
      </button>`;
  }

  // Small "45 km/h · 0.6 g" line on a card when the clip has telemetry.
  _telHtml(clip) {
    const t = clip.telemetry;
    if (!t) return "";
    const bits = [];
    if (t.max_kmh != null) bits.push(`${Math.round(t.max_kmh)} km/h`);
    if (t.peak_g != null && t.peak_g >= 0.3) bits.push(`<span class="${t.peak_g >= 0.8 ? "hot" : ""}">${t.peak_g.toFixed(1)} g</span>`);
    if (t.jolt_g != null && t.jolt_g >= 0.3) bits.push(`<span class="${t.jolt_g >= 1 ? "hot" : ""}">knock ${t.jolt_g.toFixed(1)} g</span>`);
    return bits.length ? `<div class="tel">${bits.join(" · ")}</div>` : "";
  }

  _playerHtml(clips) {
    const index = this._playerIndex(clips);
    const clip = clips[index];
    if (!clip) return "";
    const m = CATEGORIES[clip.category] || { label: clip.category, color: "#64748b" };
    const d = parseLocal(clip.recorded);
    const chans = Object.keys(clip.channels).sort();
    return `
      <div class="overlay" id="overlay">
        <div class="dialog" role="dialog" aria-modal="true">
          <div class="dhead">
            <span class="badge" style="background:${m.color}">${esc(m.label)}</span>
            <span class="dtitle">${this._multi() ? `${esc(this._carName(clip.entry_id))} · ` : ""}${esc(d.toLocaleString())}</span>
            <div class="spacer"></div>
            <button class="icon" id="close" aria-label="Close">✕</button>
          </div>
          <div class="pbody">
            <div class="video-wrap">
              <video id="video" controls playsinline autoplay muted></video>
              <div class="vmsg" id="vmsg" hidden></div>
              <button class="nav prev" id="prev" aria-label="Newer clip" ${index === 0 ? "disabled" : ""}>‹</button>
              <button class="nav next" id="next" aria-label="Older clip" ${index >= clips.length - 1 ? "disabled" : ""}>›</button>
            </div>
            <div class="side" id="side" hidden>
              <div class="map" id="map"></div>
              <div class="stats" id="stats"></div>
              <svg class="graph" id="graph" viewBox="0 0 1000 120" preserveAspectRatio="none" role="img" aria-label="Speed and G-force"></svg>
              <div class="legend"><span class="lg-speed">Speed</span><span class="lg-g">G-force</span><span class="lg-knock">Knocks</span><span class="hint">Click the graph to jump</span></div>
            </div>
          </div>
          <div class="dfoot">
            <div class="tabs">
              ${chans
                .map((c) => `<button class="tab ${c === this._player.channel ? "on" : ""}" data-ch="${c}">${CHANNEL_LABEL[c] || c}</button>`)
                .join("")}
            </div>
            <div class="spacer"></div>
            <span class="fname">${esc(clip.channels[this._player.channel]?.name || "")} · ${fmtSize(clip.channels[this._player.channel]?.size || 0)}</span>
            <a class="btn" id="download" href="#" download>Download</a>
          </div>
        </div>
      </div>`;
  }

  // Events ---------------------------------------------------------------------------
  // Toolbar and filters.
  _wire(root) {
    root.querySelectorAll(".chip").forEach((el) =>
      el.addEventListener("click", () => {
        const k = el.dataset.cat;
        this._cats.has(k) ? this._cats.delete(k) : this._cats.add(k);
        this._refilter();
      })
    );
    root.getElementById("car")?.addEventListener("change", (e) => {
      this._car = e.target.value;
      this._refilter();
    });
    root.getElementById("channel")?.addEventListener("change", (e) => {
      this._channel = e.target.value;
      this._refilter();
    });
    root.getElementById("period")?.addEventListener("change", (e) => {
      this._period = e.target.value;
      if (this._period === "custom" && !this._dFrom && !this._dTo) {
        // Start on today; the user widens it from there.
        const d = new Date();
        this._dFrom = this._dTo = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      }
      this._refilter();
    });
    root.querySelectorAll(".seg button").forEach((el) =>
      el.addEventListener("click", async () => {
        if (this._mode === el.dataset.mode) return;
        this._mode = el.dataset.mode;
        this._limit = PAGE;
        if (this._mode === "map") {
          // The map is for finding where you were: include everyday driving.
          this._cats.add("continuous");
          this._fitPending = true;
          this._render(); // shows the map and "Loading routes…"
          await this._loadRoutes();
          this._big?.resize(); // the map was hidden: let it measure itself again
        }
        this._render();
      })
    );
    // Reload only when the user asks for it (see _updateHtml).
    root.getElementById("reload")?.addEventListener("click", () => location.reload());
    root.getElementById("sync")?.addEventListener("click", async (e) => {
      e.target.disabled = true;
      for (const c of this._data?.cameras || []) {
        try {
          await this._hass.callWS({ type: "thinkware_dashcam/sync", entry_id: c.entry_id });
        } catch (_) {
          /* shown via status on the next load */
        }
      }
      this._load(true);
    });
  }

  // Clip cards, "show more" and the player.
  _wireList(root, clips) {
    root.getElementById("more")?.addEventListener("click", () => {
      this._limit += PAGE;
      this._renderList();
    });
    root.querySelectorAll(".card").forEach((el) =>
      el.addEventListener("click", () => this._open(clips, Number(el.dataset.index)))
    );

    // Player dialog
    root.getElementById("overlay")?.addEventListener("click", (e) => {
      if (e.target.id === "overlay") this._close();
    });
    root.getElementById("close")?.addEventListener("click", () => this._close());
    root.getElementById("prev")?.addEventListener("click", () => this._step(clips, -1));
    root.getElementById("next")?.addEventListener("click", () => this._step(clips, 1));
    root.querySelectorAll(".tab").forEach((el) =>
      el.addEventListener("click", () => {
        this._player.channel = el.dataset.ch;
        this._renderList();
      })
    );
  }

  _key(e) {
    if (!this._player) return;
    const clips = this._filtered();
    if (e.key === "Escape") this._close();
    else if (e.key === "ArrowLeft") this._step(clips, -1);
    else if (e.key === "ArrowRight") this._step(clips, 1);
  }

  _playerIndex(clips) {
    return clips.findIndex((c) => `${c.entry_id}/${c.id}` === this._player.key);
  }
  _open(clips, index) {
    const clip = clips[index];
    const ch = this._channel !== "all" && clip.channels[this._channel] ? this._channel : clip.channels.F ? "F" : Object.keys(clip.channels)[0];
    this._player = { key: `${clip.entry_id}/${clip.id}`, channel: ch };
    this._renderList();
  }
  _step(clips, delta) {
    const index = this._playerIndex(clips) + delta;
    if (index < 0 || index >= clips.length) return;
    const clip = clips[index];
    // Stay on the same camera when the next clip has it.
    const ch = clip.channels[this._player.channel] ? this._player.channel : Object.keys(clip.channels)[0];
    this._player = { key: `${clip.entry_id}/${clip.id}`, channel: ch };
    if (index >= this._limit) this._limit = index + 1;
    this._renderList();
  }
  _close() {
    this._player = null;
    cancelAnimationFrame(this._raf);
    this._renderList();
  }

  // A filter changed: back to the first page, and in map mode zoom the map to
  // the routes that now match (e.g. pick a day -> see that day's drives).
  // full=false redraws only the list (the date row: keeps the inputs intact).
  _refilter(full = true) {
    this._limit = PAGE;
    this._fitPending = true;
    full ? this._render() : this._renderList();
  }

  // Map search ---------------------------------------------------------------------
  // One big map of every matching clip's route. Moving or zooming it filters
  // the list below to the clips in view (see _inView); tapping a route opens it.
  async _ensureBigMap() {
    if (this._big) return this._bigData();
    if (this._bigStarting || this._bigFailed) return; // failed once: don't retry every redraw
    this._bigStarting = true;
    const host = this.shadowRoot.getElementById("bigmap");
    try {
      // Loading the Map card's code defines <ha-map> (same as the clip map).
      if (!customElements.get("ha-map") && window.loadCardHelpers) {
        const helpers = await window.loadCardHelpers();
        helpers.createCardElement({ type: "map", entities: ["zone.home"] });
      }
      await Promise.race([
        customElements.whenDefined("ha-map"),
        new Promise((_, rej) => setTimeout(() => rej(new Error("no ha-map")), 8000)),
      ]);
      const el = document.createElement("ha-map");
      el.hass = this._hass;
      el.autoFit = false; // we fit to the routes ourselves
      host.appendChild(el);
      this._big = await this._bigEngine(el);
    } catch (_) {
      this._big = null;
    }
    this._bigStarting = false;
    if (!this._big) {
      this._bigFailed = true;
      host.innerHTML = `<div class="empty">The map could not be loaded in this browser.</div>`;
      return;
    }
    this._bigData();
  }

  // Wraps the map library inside <ha-map> in four calls: set (routes), fit,
  // bounds and resize. HA 2026.12+ uses MapLibre, older versions Leaflet;
  // neither is a public API, so this waits up to 8 s and gives up (null).
  async _bigEngine(el) {
    const open = (key) => this._openKey(key);
    const onMove = () => this._onMove();
    for (let i = 0; i < 80; i++) {
      const ml = el._engine?._map; // MapLibre
      if (ml && ml.isStyleLoaded && ml.isStyleLoaded()) {
        const empty = { type: "FeatureCollection", features: [] };
        let lines = empty;
        let starts = empty;
        const add = () => {
          try {
            if (!ml.getSource("tw-lines")) {
              ml.addSource("tw-lines", { type: "geojson", data: lines });
              ml.addLayer({ id: "tw-lines", type: "line", source: "tw-lines",
                layout: { "line-cap": "round", "line-join": "round" },
                paint: { "line-color": ["get", "color"], "line-width": 3, "line-opacity": 0.8 } });
            }
            if (!ml.getSource("tw-starts")) {
              ml.addSource("tw-starts", { type: "geojson", data: starts });
              ml.addLayer({ id: "tw-starts", type: "circle", source: "tw-starts",
                paint: { "circle-radius": 5, "circle-color": ["get", "color"], "circle-stroke-color": "#fff", "circle-stroke-width": 1.5 } });
            }
          } catch (_) {
            /* style still loading: the next "styledata" adds them */
          }
        };
        add();
        ml.on("styledata", add); // a theme change reloads the style and drops our layers
        for (const layer of ["tw-lines", "tw-starts"]) {
          ml.on("click", layer, (e) => e.features?.[0] && open(e.features[0].properties.key));
          ml.on("mouseenter", layer, () => (ml.getCanvas().style.cursor = "pointer"));
          ml.on("mouseleave", layer, () => (ml.getCanvas().style.cursor = ""));
        }
        ml.on("moveend", onMove);
        return {
          set: (items) => {
            const feat = (geometry, it) => ({ type: "Feature", properties: { key: it.key, color: it.color }, geometry });
            // GeoJSON is [lon, lat]; a parked clip has one point, so no line.
            lines = { type: "FeatureCollection", features: items.filter((it) => it.route.length > 1)
              .map((it) => feat({ type: "LineString", coordinates: it.route.map((p) => [p[1], p[0]]) }, it)) };
            starts = { type: "FeatureCollection", features: items
              .map((it) => feat({ type: "Point", coordinates: [it.route[0][1], it.route[0][0]] }, it)) };
            ml.getSource("tw-lines")?.setData(lines);
            ml.getSource("tw-starts")?.setData(starts);
          },
          fit: ([s, w, n, e]) => ml.fitBounds([[w, s], [e, n]], { padding: 40, maxZoom: 16, duration: 0 }),
          bounds: () => { const b = ml.getBounds(); return [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()]; },
          resize: () => ml.resize(),
        };
      }
      if (el.leafletMap && el.Leaflet) { // older HA
        const L = el.Leaflet, map = el.leafletMap;
        const group = L.layerGroup().addTo(map);
        map.on("moveend", onMove);
        return {
          set: (items) => {
            group.clearLayers();
            for (const it of items) {
              if (it.route.length > 1)
                L.polyline(it.route, { color: it.color, weight: 3, opacity: 0.8 }).on("click", () => open(it.key)).addTo(group);
              L.circleMarker(it.route[0], { radius: 5, color: "#fff", weight: 1.5, fillColor: it.color, fillOpacity: 1 })
                .on("click", () => open(it.key)).addTo(group);
            }
          },
          fit: ([s, w, n, e]) => map.fitBounds([[s, w], [n, e]], { padding: [40, 40], maxZoom: 16 }),
          bounds: () => { const b = map.getBounds(); return [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()]; },
          resize: () => map.invalidateSize(),
        };
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    return null;
  }

  // Put the matching routes on the map (only when they changed: redrawing
  // thousands of routes on every pan would be slow), then zoom to them if a
  // filter just changed.
  _bigData() {
    if (!this._big || !this._routes) return;
    const items = this._filtered(false).map((c) => {
      const key = `${c.entry_id}/${c.id}`;
      return { key, route: this._routes.get(key), color: (CATEGORIES[c.category] || {}).color || "#64748b" };
    });
    const sig = items.map((it) => it.key).join(",");
    if (sig !== this._bigSig) {
      this._bigSig = sig;
      this._big.set(items);
    }
    if (this._fitPending && items.length) {
      this._fitPending = false;
      // Loop, not Math.min(...all points): that overflows with many clips.
      const b = [90, 180, -90, -180]; // south, west, north, east
      for (const it of items)
        for (const [lat, lon] of it.route) {
          b[0] = Math.min(b[0], lat); b[1] = Math.min(b[1], lon);
          b[2] = Math.max(b[2], lat); b[3] = Math.max(b[3], lon);
        }
      this._big.fit(b);
    }
  }

  // The map was moved or zoomed: search the new area.
  _onMove() {
    if (!this._big || this._mode !== "map") return;
    this._view = this._big.bounds();
    this._limit = PAGE;
    if (!this._player) this._renderList();
  }

  // A route on the map was tapped: play that clip.
  _openKey(key) {
    const clips = this._filtered();
    const index = clips.findIndex((c) => `${c.entry_id}/${c.id}` === key);
    if (index >= 0) this._open(clips, index);
  }

  // Telemetry: map + speed/G graph, kept in step with the video ---------------------
  async _loadTelemetry(clip, info, video) {
    cancelAnimationFrame(this._raf);
    let tel;
    try {
      tel = await this._hass.callWS({ type: "thinkware_dashcam/telemetry", entry_id: clip.entry_id, name: info.name });
    } catch (_) {
      return; // older clip or no telemetry: just the video
    }
    const root = this.shadowRoot;
    const side = root.getElementById("side");
    if (!side || (!tel.gps.length && !tel.g.length)) return;
    side.hidden = false;
    const dur = Math.max(tel.g.length * tel.dt, tel.gps.length ? tel.gps[tel.gps.length - 1][0] + 1 : 0, 1);

    // Stats line
    const sm = tel.summary || {};
    const fmtT = (t) => `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
    const bits = [];
    if (sm.max_kmh != null) bits.push(`Top <b>${Math.round(sm.max_kmh)} km/h</b>`);
    if (sm.distance_m) bits.push(`<b>${sm.distance_m >= 1000 ? (sm.distance_m / 1000).toFixed(1) + " km" : sm.distance_m + " m"}</b>`);
    if (sm.brake_g) bits.push(`Braking <b class="${sm.brake_g >= 0.5 ? "hot" : ""}">${sm.brake_g.toFixed(2)} g</b>`);
    if (sm.peak_g != null) bits.push(`G-force <b class="${sm.peak_g >= 0.8 ? "hot" : ""}">${sm.peak_g.toFixed(2)} g</b>`);
    if (sm.jolt_g != null && sm.jolt_g >= 0.3) bits.push(`Knock <b class="${sm.jolt_g >= 1 ? "hot" : ""}">${sm.jolt_g.toFixed(1)} g</b> at ${fmtT(sm.jolt_t || 0)}`);
    if (!tel.gps.length) bits.push("No GPS fix");
    root.getElementById("stats").innerHTML = bits.join(" · ");

    // Graph: speed (km/h) and gravity-free acceleration (g) over the clip
    const svg = root.getElementById("graph");
    const X = (t) => (t / dur) * 1000;
    const maxKmh = Math.max(30, ...tel.gps.map((p) => p[3]));
    const maxG = Math.max(0.5, ...tel.dyn, ...(tel.jolt || []));
    const speedPts = tel.gps.map((p) => `${X(p[0]).toFixed(1)},${(112 - (p[3] / maxKmh) * 104).toFixed(1)}`).join(" ");
    const gPts = tel.dyn.map((v, i) => `${X(i * tel.dt).toFixed(1)},${(112 - (v / maxG) * 104).toFixed(1)}`).join(" ");
    // Knocks: thin bars where the sensor saw a sharp jolt (door, bump, impact)
    const knocks = (tel.jolt || [])
      .map((v, i) => (v >= 0.3 ? `<line x1="${X(i * tel.dt)}" y1="112" x2="${X(i * tel.dt)}" y2="${(112 - (v / maxG) * 104).toFixed(1)}" class="knock"/>` : ""))
      .join("");
    const peakX = sm.jolt_g >= 0.3 && sm.jolt_t != null ? X(sm.jolt_t) : null;
    svg.innerHTML = `
      <line x1="0" y1="112" x2="1000" y2="112" class="axis"/>
      ${peakX != null ? `<line x1="${peakX}" y1="0" x2="${peakX}" y2="120" class="peak"/>` : ""}
      ${knocks}
      <polyline points="${gPts}" class="g"/>
      ${speedPts ? `<polyline points="${speedPts}" class="speed"/>` : ""}
      <line id="cursor" x1="0" y1="0" x2="0" y2="120" class="cursor"/>`;
    svg.onclick = (e) => {
      const r = svg.getBoundingClientRect();
      video.currentTime = ((e.clientX - r.left) / r.width) * dur;
    };

    // Map (HA's own map component; plain route outline if unavailable)
    const map = await this._makeMap(root.getElementById("map"), tel.gps);

    // Follow the video: cursor on the graph, marker on the map
    const cursor = root.getElementById("cursor");
    const tick = () => {
      if (!this._player || !video.isConnected) return;
      const t = video.currentTime || 0;
      cursor.setAttribute("x1", X(t));
      cursor.setAttribute("x2", X(t));
      if (map && tel.gps.length) map.move(this._posAt(tel.gps, t));
      this._raf = requestAnimationFrame(tick);
    };
    this._raf = requestAnimationFrame(tick);
  }

  // Position at video time t, interpolated between the 1-per-second GPS fixes.
  _posAt(gps, t) {
    if (t <= gps[0][0]) return [gps[0][1], gps[0][2]];
    for (let i = 1; i < gps.length; i++) {
      if (t <= gps[i][0]) {
        const a = gps[i - 1], b = gps[i];
        const f = (t - a[0]) / (b[0] - a[0] || 1);
        return [a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];
      }
    }
    const last = gps[gps.length - 1];
    return [last[1], last[2]];
  }

  // Route map: HA's own map component (<ha-map>, HA's map tiles, follows the
  // theme) with the route as a path and a dot that follows the video.
  // Falls back to the route drawn on a plain background.
  async _makeMap(host, gps) {
    if (!host || !gps.length) {
      if (host) host.hidden = true;
      return null;
    }
    const points = gps.map((p) => [p[1], p[2]]);
    try {
      // Loading the Map card's code defines <ha-map>.
      if (!customElements.get("ha-map") && window.loadCardHelpers) {
        const helpers = await window.loadCardHelpers();
        helpers.createCardElement({ type: "map", entities: ["zone.home"] });
      }
      await Promise.race([
        customElements.whenDefined("ha-map"),
        new Promise((_, rej) => setTimeout(() => rej(new Error("no ha-map")), 8000)),
      ]);
      const el = document.createElement("ha-map");
      el.hass = this._hass;
      el.autoFit = true;
      el.paths = [{ points: points.map((pt) => ({ point: pt, timestamp: new Date() })), color: "#2563eb" }];
      host.appendChild(el);
      return await this._mapMarker(el, points);
    } catch (_) {
      return this._routeOnly(host, points);
    }
  }

  // The moving dot. HA 2026.12+ draws maps with MapLibre, older versions
  // with Leaflet; neither is a public API, so this is best effort: without
  // it the map still shows the route.
  async _mapMarker(el, points) {
    const start = points[0];
    const lats = points.map((p) => p[0]), lons = points.map((p) => p[1]);
    for (let i = 0; i < 80; i++) {
      const ml = el._engine?._map; // MapLibre map (HA 2026.12+)
      if (ml && ml.isStyleLoaded && ml.isStyleLoaded()) {
        const data = (pt) => ({ type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: { type: "Point", coordinates: [pt[1], pt[0]] } }] });
        let last = start;
        const add = () => {
          if (ml.getSource("tw-pos")) return;
          ml.addSource("tw-pos", { type: "geojson", data: data(last) });
          ml.addLayer({ id: "tw-pos", type: "circle", source: "tw-pos",
            paint: { "circle-radius": 7, "circle-color": "#ef4444", "circle-stroke-color": "#fff", "circle-stroke-width": 2.5 } });
        };
        add();
        ml.on("styledata", add); // theme changes reload the style
        // Zoom to the route itself (HA's auto-fit also includes zones).
        el.autoFit = false;
        ml.fitBounds([[Math.min(...lons), Math.min(...lats)], [Math.max(...lons), Math.max(...lats)]], { padding: 40, maxZoom: 17, duration: 0 });
        return { move: (pt) => { last = pt; ml.getSource("tw-pos")?.setData(data(pt)); } };
      }
      if (el.leafletMap && el.Leaflet) { // older HA (Leaflet)
        el.leafletMap.fitBounds(el.Leaflet.latLngBounds(points), { padding: [40, 40], maxZoom: 17 });
        const marker = el.Leaflet.circleMarker(start, { radius: 7, color: "#fff", weight: 2, fillColor: "#ef4444", fillOpacity: 1 }).addTo(el.leafletMap);
        return { move: (pt) => marker.setLatLng(pt) };
      }
      await new Promise((r) => setTimeout(r, 100));
    }
    return null;
  }

  // Fallback: the route as a line on a plain background (no map tiles).
  _routeOnly(host, points) {
    const lats = points.map((p) => p[0]), lons = points.map((p) => p[1]);
    const [minLa, maxLa, minLo, maxLo] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
    const k = Math.cos(((minLa + maxLa) / 2) * (Math.PI / 180)); // shrink longitude
    const span = Math.max((maxLo - minLo) * k, maxLa - minLa, 1e-5);
    const P = (p) => [10 + (((p[1] - minLo) * k) / span) * 280, 10 + ((maxLa - p[0]) / span) * 180];
    host.innerHTML = `<svg viewBox="0 0 300 200" class="overlay-route"><polyline points="${points.map((p) => P(p).join(",")).join(" ")}"/><circle id="dot" r="7"/></svg>`;
    const dot = host.querySelector("#dot");
    return { move: (pt) => { const [x, y] = P(pt); dot.setAttribute("cx", x); dot.setAttribute("cy", y); } };
  }




  // Ask HA for a signed URL of the clip, then play it.
  async _loadVideo(clips) {
    const clip = clips[this._playerIndex(clips)];
    const info = clip?.channels[this._player.channel];
    const video = this.shadowRoot.getElementById("video");
    const msg = this.shadowRoot.getElementById("vmsg");
    const dl = this.shadowRoot.getElementById("download");
    if (!info || !video) return;
    if (!info.media_content_id) {
      msg.hidden = false;
      msg.textContent = "This clip is outside Home Assistant's media folders, so it can't be played here.";
      return;
    }
    try {
      const res = await this._hass.callWS({
        type: "media_source/resolve_media",
        media_content_id: info.media_content_id,
        expires: 3600,
      });
      const url = this._hass.hassUrl(res.url);
      if (dl) {
        dl.href = url;
        dl.setAttribute("download", info.name);
      }
      video.addEventListener("error", () => {
        msg.hidden = false;
        msg.textContent =
          "This browser can't play this clip's format (often H.265/HEVC). Use Download, or open it in Safari or VLC.";
      });
      video.src = url;
      this._loadTelemetry(clip, info, video);
    } catch (err) {
      msg.hidden = false;
      msg.textContent = `Could not open the clip: ${err.message || err}`;
    }
  }
}

const STYLE = `
  :host { display:block; height:100%; background:var(--primary-background-color); color:var(--primary-text-color);
          font-family:var(--paper-font-body1_-_font-family, Roboto, system-ui, sans-serif); }
  .toolbar { display:flex; align-items:center; gap:8px; height:var(--header-height,56px); padding:0 12px;
             background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff);
             border-bottom:var(--app-header-border-bottom, none); box-sizing:border-box; position:sticky; top:0; z-index:2; }
  #top { display:contents; } /* keeps the toolbar sticky to the page */
  .title { font-size:20px; font-weight:400; margin-left:4px; }
  .spacer { flex:1; }
  .btn { font:inherit; font-size:14px; font-weight:500; padding:7px 14px; border-radius:18px; border:1px solid var(--divider-color);
         background:var(--card-background-color); color:var(--primary-text-color); cursor:pointer; text-decoration:none; }
  .toolbar .btn { background:rgba(255,255,255,.15); color:inherit; border-color:rgba(255,255,255,.3); }
  .btn:disabled { opacity:.5; cursor:default; }
  .bar { display:inline-block; width:60px; height:4px; border-radius:2px; background:rgba(255,255,255,.2); overflow:hidden; }
  .bar span { display:block; height:100%; background:#38bdf8; }
  .status { display:inline-flex; align-items:center; gap:6px; font-size:13px; padding:4px 10px; border-radius:14px; background:rgba(0,0,0,.18); }
  .status .dot, .chip .dot { width:8px; height:8px; border-radius:50%; background:currentColor; display:inline-block; }
  .s-idle .dot { background:#22c55e; } .s-syncing .dot { background:#38bdf8; animation:pulse 1s infinite; }
  .s-offline .dot { background:#94a3b8; } .s-error .dot { background:#ef4444; }
  @keyframes pulse { 50% { opacity:.3; } }
  .filters { display:flex; flex-wrap:wrap; gap:10px; align-items:center; justify-content:space-between; padding:12px 16px 4px; }
  .chips { display:flex; flex-wrap:wrap; gap:8px; }
  .chip { font:inherit; font-size:13px; display:inline-flex; align-items:center; gap:6px; padding:6px 12px; border-radius:16px; cursor:pointer;
          border:1px solid var(--divider-color); background:transparent; color:var(--secondary-text-color); }
  .chip .dot { background:var(--c); opacity:.5; }
  .chip.on { background:color-mix(in srgb, var(--c) 18%, transparent); border-color:var(--c); color:var(--primary-text-color); }
  .chip.on .dot { opacity:1; }
  .chip .count { font-size:11px; opacity:.7; }
  .selects { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  .seg { display:inline-flex; border:1px solid var(--divider-color); border-radius:8px; overflow:hidden; }
  .seg button { font:inherit; font-size:13px; padding:6px 14px; border:none; background:var(--card-background-color);
                color:var(--primary-text-color); cursor:pointer; }
  .seg button.on { background:var(--primary-color); color:var(--text-primary-color, #fff); }
  .range { display:flex; flex-wrap:wrap; gap:8px 14px; align-items:center; padding:4px 16px 0; font-size:13px; color:var(--secondary-text-color); }
  .range input { font:inherit; font-size:13px; padding:5px 8px; margin-left:4px; border-radius:8px; border:1px solid var(--divider-color);
                 background:var(--card-background-color); color:var(--primary-text-color); color-scheme:light dark; }
  .btn.small { font-size:12px; padding:5px 10px; }
  .range[hidden] { display:none; } /* display:flex above would override [hidden] */
  #mapwrap[hidden] { display:none; }
  .bigmap { position:relative; height:min(55vh, 520px); margin:12px 16px 0; border-radius:12px; overflow:hidden; background:#0f172a; }
  .bigmap ha-map { display:block; height:100%; }
  .maptip { padding:8px 16px 0; font-size:13px; color:var(--secondary-text-color); }
  select { font:inherit; font-size:13px; padding:6px 10px; border-radius:8px; border:1px solid var(--divider-color);
           background:var(--card-background-color); color:var(--primary-text-color); }
  .content { padding:0 16px 32px; }
  h2 { font-size:15px; font-weight:500; margin:22px 0 10px; display:flex; gap:10px; align-items:baseline; }
  h2 span { font-size:12px; font-weight:400; color:var(--secondary-text-color); }
  .grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(220px, 1fr)); gap:12px; }
  .card { font:inherit; color:inherit; text-align:left; padding:0; border:none; cursor:pointer; overflow:hidden;
          background:var(--card-background-color); border-radius:var(--ha-card-border-radius,12px);
          box-shadow:var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.2)); transition:transform .12s ease; }
  .card:hover { transform:translateY(-2px); }
  .card:focus-visible { outline:2px solid var(--primary-color); }
  .thumb { position:relative; aspect-ratio:16/9; background:#0f172a; }
  .thumb img { width:100%; height:100%; object-fit:cover; display:block; }
  .ph { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; color:#475569; }
  .badge { position:absolute; left:8px; top:8px; font-size:11px; font-weight:600; color:#fff; padding:2px 8px; border-radius:10px; }
  .dhead .badge { position:static; }
  .chans { position:absolute; right:8px; bottom:8px; display:flex; gap:4px; }
  .chans span { font-size:10px; font-weight:700; color:#fff; background:rgba(0,0,0,.6); border-radius:4px; padding:1px 5px; }
  .meta { display:flex; justify-content:space-between; padding:8px 10px; font-size:13px; }
  .size { color:var(--secondary-text-color); }
  .car { margin-left:8px; font-size:12px; color:var(--secondary-text-color); }
  .more { text-align:center; margin:24px 0; }
  .update { display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin:8px 16px 0; padding:10px 14px; border-radius:12px;
    background:var(--secondary-background-color); color:var(--primary-text-color); font-size:14px; }
  .update span { flex:1; }
  .empty { text-align:center; color:var(--secondary-text-color); padding:80px 16px; }
  .empty .sub { font-size:13px; }
  .overlay { position:fixed; inset:0; z-index:10; background:rgba(0,0,0,.75); display:flex; align-items:center; justify-content:center; padding:16px; overflow:auto; }
  .dialog { width:min(1400px, 100%); max-height:calc(100vh - 32px); overflow:auto; background:var(--card-background-color); border-radius:12px; overflow:hidden; }
  .dhead, .dfoot { display:flex; align-items:center; gap:10px; padding:10px 14px; }
  .dtitle { font-size:15px; }
  .icon { font-size:18px; background:none; border:none; color:var(--primary-text-color); cursor:pointer; padding:4px 8px; }
  .video-wrap { position:relative; background:#000; aspect-ratio:16/9; max-height:calc(100vh - 150px); margin:0 auto; }
  video { width:100%; height:100%; display:block; }
  .vmsg { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; text-align:center; padding:24px; color:#e2e8f0; background:rgba(0,0,0,.7); }
  .vmsg[hidden] { display:none; }
  .nav { position:absolute; top:50%; transform:translateY(-50%); font-size:32px; width:44px; height:64px; border:none; border-radius:8px;
         background:rgba(0,0,0,.35); color:#fff; cursor:pointer; }
  .nav:disabled { opacity:.2; cursor:default; }
  .prev { left:8px; } .next { right:8px; }
  .pbody { display:grid; grid-template-columns:minmax(0, 1fr); }
  .pbody:has(.side:not([hidden])) { grid-template-columns:minmax(0, 1.6fr) minmax(260px, 1fr); }
  .side { display:flex; flex-direction:column; gap:8px; padding:10px; border-left:1px solid var(--divider-color); min-width:0; }
  .side[hidden] { display:none; }
  .map { height:220px; border-radius:8px; overflow:hidden; background:#0f172a; }
  .map { position:relative; }
  .map ha-map { display:block; height:100%; }
  .overlay-route { position:absolute; inset:0; width:100%; height:100%; }
  .overlay-route polyline { fill:none; stroke:#2563eb; stroke-width:4; stroke-linejoin:round; stroke-linecap:round; }
  .overlay-route #dot { fill:#ef4444; stroke:#fff; stroke-width:2.5; }
  .stats { font-size:13px; color:var(--secondary-text-color); }
  .stats b { color:var(--primary-text-color); font-weight:600; }
  .hot { color:#ef4444 !important; font-weight:600; }
  .graph { width:100%; height:110px; cursor:pointer; background:rgba(127,127,127,.06); border-radius:6px; }
  .graph polyline { fill:none; stroke-width:2; vector-effect:non-scaling-stroke; stroke-linejoin:round; }
  .graph .speed { stroke:#38bdf8; } .graph .g { stroke:#f97316; }
  .graph .axis { stroke:var(--divider-color); vector-effect:non-scaling-stroke; }
  .graph .peak { stroke:#ef4444; stroke-dasharray:4 4; vector-effect:non-scaling-stroke; opacity:.7; }
  .graph .cursor { stroke:var(--primary-text-color); stroke-width:1.5; vector-effect:non-scaling-stroke; }
  .legend { display:flex; gap:12px; font-size:11px; color:var(--secondary-text-color); }
  .legend span::before { content:""; display:inline-block; width:10px; height:3px; margin-right:5px; vertical-align:middle; border-radius:2px; }
  .lg-speed::before { background:#38bdf8; } .lg-g::before { background:#f97316; } .lg-knock::before { background:#a855f7; }
  .graph .knock { stroke:#a855f7; stroke-width:2; vector-effect:non-scaling-stroke; opacity:.8; } .hint { margin-left:auto; } .hint::before { display:none !important; }
  .tel { padding:6px 10px 0; font-size:12px; color:var(--secondary-text-color); }
  .tabs { display:flex; gap:6px; }
  .tab { font:inherit; font-size:13px; padding:6px 14px; border-radius:16px; border:1px solid var(--divider-color); background:transparent;
         color:var(--primary-text-color); cursor:pointer; }
  .tab.on { background:var(--primary-color); border-color:var(--primary-color); color:var(--text-primary-color, #fff); }
  .fname { font-size:12px; color:var(--secondary-text-color); }
  @media (max-width:900px) {
    .pbody:has(.side:not([hidden])) { grid-template-columns:minmax(0, 1fr); }
    .side { border-left:none; border-top:1px solid var(--divider-color); }
  }
  @media (max-width:600px) {
    .grid { grid-template-columns:repeat(2, 1fr); gap:8px; }
    .fname { display:none; }
    .toolbar .status .bar { display:none; }
  }
`;

customElements.define("thinkware-dashcam-panel", ThinkwareDashcamPanel);
