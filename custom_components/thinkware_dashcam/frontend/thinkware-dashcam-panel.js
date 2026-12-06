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
    this._period = "all"; // all | 1 | 7 | 30 (days)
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
    } catch (err) {
      this._error = err.message || String(err);
    }
    if (!this._player) this._render(); // never interrupt a playing clip
    // Refresh often while a sync is running, otherwise every 2 minutes.
    const syncing = this._data?.cameras?.some((c) => c.status === "syncing");
    this._timer = setTimeout(() => this._load(), syncing ? 10000 : 120000);
  }

  _filtered() {
    const clips = this._data?.clips || [];
    const since = this._period === "all" ? 0 : Date.now() - Number(this._period) * 86400000;
    return clips.filter(
      (c) =>
        (this._car === "all" || c.entry_id === this._car) &&
        this._cats.has(c.category) &&
        (this._channel === "all" || c.channels[this._channel]) &&
        (!since || parseLocal(c.recorded).getTime() >= since)
    );
  }

  // Rendering ------------------------------------------------------------------------
  _render() {
    const root = this.shadowRoot;
    const clips = this._filtered();
    const all = this._data?.clips || [];
    const counts = {};
    for (const c of all)
      if (this._car === "all" || c.entry_id === this._car) counts[c.category] = (counts[c.category] || 0) + 1;

    root.innerHTML = `
      <style>${STYLE}</style>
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
            ${[["all", "All time"], ["1", "Last 24 hours"], ["7", "Last 7 days"], ["30", "Last 30 days"]]
              .map(([v, l]) => `<option value="${v}" ${this._period === v ? "selected" : ""}>${l}</option>`)
              .join("")}
          </select>
        </div>
      </div>
      <div class="content">${this._bodyHtml(clips)}</div>
      ${this._player ? this._playerHtml(clips) : ""}
    `;

    const menu = root.querySelector("ha-menu-button");
    if (menu) {
      menu.hass = this._hass;
      menu.narrow = this._narrow;
    }
    this._wire(root, clips);
    if (this._player) this._loadVideo(clips);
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
        if (c.status === "syncing" && c.pending) text += ` · ${c.pending} left`;
        const title = c.last_error ? esc(c.last_error) : c.last_sync_finished ? `Last sync ${new Date(c.last_sync_finished).toLocaleString()}` : "";
        if (this._multi()) text = `${c.title}: ${text}`;
        return `<span class="status s-${esc(c.status)}" title="${title}"><span class="dot"></span>${esc(text)}</span>`;
      })
      .join("");
  }

  _bodyHtml(clips) {
    if (this._error) return `<div class="empty">Could not load clips: ${esc(this._error)}</div>`;
    if (!this._data) return `<div class="empty">Loading…</div>`;
    if (!this._data.cameras.length) return `<div class="empty">No dash cam set up yet.</div>`;
    if (!this._data.clips.length)
      return `<div class="empty">${CAMERA_SVG}<p>No clips yet.</p><p class="sub">They appear here after the car comes home and the camera syncs.</p></div>`;
    if (!clips.length) return `<div class="empty">No clips match these filters.</div>`;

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
        <div class="meta"><span class="time">${esc(time)}${this._multi() ? `<span class="car">${esc(this._carName(clip.entry_id))}</span>` : ""}</span><span class="size">${fmtSize(clip.size)}</span></div>
      </button>`;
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
          <div class="video-wrap">
            <video id="video" controls playsinline autoplay muted></video>
            <div class="vmsg" id="vmsg" hidden></div>
            <button class="nav prev" id="prev" aria-label="Newer clip" ${index === 0 ? "disabled" : ""}>‹</button>
            <button class="nav next" id="next" aria-label="Older clip" ${index >= clips.length - 1 ? "disabled" : ""}>›</button>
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
  _wire(root, clips) {
    root.querySelectorAll(".chip").forEach((el) =>
      el.addEventListener("click", () => {
        const k = el.dataset.cat;
        this._cats.has(k) ? this._cats.delete(k) : this._cats.add(k);
        this._limit = PAGE;
        this._render();
      })
    );
    root.getElementById("car")?.addEventListener("change", (e) => {
      this._car = e.target.value;
      this._limit = PAGE;
      this._render();
    });
    root.getElementById("channel")?.addEventListener("change", (e) => {
      this._channel = e.target.value;
      this._render();
    });
    root.getElementById("period")?.addEventListener("change", (e) => {
      this._period = e.target.value;
      this._limit = PAGE;
      this._render();
    });
    root.getElementById("more")?.addEventListener("click", () => {
      this._limit += PAGE;
      this._render();
    });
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
        this._render();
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
    this._render();
  }
  _step(clips, delta) {
    const index = this._playerIndex(clips) + delta;
    if (index < 0 || index >= clips.length) return;
    const clip = clips[index];
    // Stay on the same camera when the next clip has it.
    const ch = clip.channels[this._player.channel] ? this._player.channel : Object.keys(clip.channels)[0];
    this._player = { key: `${clip.entry_id}/${clip.id}`, channel: ch };
    if (index >= this._limit) this._limit = index + 1;
    this._render();
  }
  _close() {
    this._player = null;
    this._render();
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
  .title { font-size:20px; font-weight:400; margin-left:4px; }
  .spacer { flex:1; }
  .btn { font:inherit; font-size:14px; font-weight:500; padding:7px 14px; border-radius:18px; border:1px solid var(--divider-color);
         background:var(--card-background-color); color:var(--primary-text-color); cursor:pointer; text-decoration:none; }
  .toolbar .btn { background:rgba(255,255,255,.15); color:inherit; border-color:rgba(255,255,255,.3); }
  .btn:disabled { opacity:.5; cursor:default; }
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
  .selects { display:flex; gap:8px; }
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
  .empty { text-align:center; color:var(--secondary-text-color); padding:80px 16px; }
  .empty .sub { font-size:13px; }
  .overlay { position:fixed; inset:0; z-index:10; background:rgba(0,0,0,.75); display:flex; align-items:center; justify-content:center; padding:16px; }
  .dialog { width:min(1100px, 100%); background:var(--card-background-color); border-radius:12px; overflow:hidden; }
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
  .tabs { display:flex; gap:6px; }
  .tab { font:inherit; font-size:13px; padding:6px 14px; border-radius:16px; border:1px solid var(--divider-color); background:transparent;
         color:var(--primary-text-color); cursor:pointer; }
  .tab.on { background:var(--primary-color); border-color:var(--primary-color); color:var(--text-primary-color, #fff); }
  .fname { font-size:12px; color:var(--secondary-text-color); }
  @media (max-width:600px) {
    .grid { grid-template-columns:repeat(2, 1fr); gap:8px; }
    .fname { display:none; }
    .toolbar .status { display:none; }
  }
`;

customElements.define("thinkware-dashcam-panel", ThinkwareDashcamPanel);
