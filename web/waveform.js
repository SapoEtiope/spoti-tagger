/* Reproductor con forma de onda estilo SoundCloud. Envuelve un <audio> existente. */

const _peaksCache = new Map();

function peaksUrlFromSrc(src) {
  if (!src) return null;
  try {
    const u = new URL(src, location.href);
    const rel = u.searchParams.get("rel");
    if (rel === null) return null;
    let source = null;
    if (u.pathname.endsWith("/api/audio/stream")) source = "inbox";
    else if (u.pathname.endsWith("/api/spotify/stream")) source = "spotify";
    if (!source) return null;
    return `/api/peaks?source=${source}&rel=${encodeURIComponent(rel)}&buckets=200`;
  } catch (_) {
    return null;
  }
}

function _fmtTime(s) {
  if (!Number.isFinite(s) || s < 0) s = 0;
  const m = Math.floor(s / 60);
  const sec = Math.floor(s % 60);
  return `${m}:${String(sec).padStart(2, "0")}`;
}

const _ICON_PLAY = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
const _ICON_PAUSE = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
const _ICON_VOL = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 7.97v8.05A4.5 4.5 0 0 0 16.5 12z"/></svg>';
const _ICON_MUTE = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M16.5 12A4.5 4.5 0 0 0 14 7.97v2.21l2.45 2.45c.03-.2.05-.41.05-.63zM19 12c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.8 8.8 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3L3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a8.99 8.99 0 0 0 3.69-1.81L19.73 21 21 19.73l-9-9L4.27 3zM12 4L9.91 6.09 12 8.18V4z"/></svg>';

class WaveformPlayer {
  constructor(container, audio, opts = {}) {
    this.container = container;
    this.audio = audio;
    this.getPeaksUrl = opts.getPeaksUrl || (() => peaksUrlFromSrc(this._src()));
    this.color = opts.color || (() => {
      const cs = getComputedStyle(document.documentElement);
      const g = (n) => cs.getPropertyValue(n).trim() || "0";
      return `rgb(${g("--accent-r")}, ${g("--accent-g")}, ${g("--accent-b")})`;
    });
    this.peaks = null;
    this.peaksDuration = 0;
    this.lastSrc = null;
    this.abort = null;
    this.loading = false;
    this.hoverX = null;
    this.dragging = false;
    this.raf = 0;
    this.lastSeekAt = 0;
    this._build();
    this._bind();
    this._checkSource();
    this._updateButton();
    this._updateTime();
  }

  _src() {
    return this.audio.currentSrc || this.audio.getAttribute("src") || "";
  }

  _build() {
    const c = this.container;
    c.innerHTML = "";
    this.btn = document.createElement("button");
    this.btn.type = "button";
    this.btn.className = "wave-btn";
    this.btn.title = "Reproducir / pausar";
    this.time = document.createElement("span");
    this.time.className = "wave-time";
    this.wrap = document.createElement("div");
    this.wrap.className = "wave-canvas-wrap";
    this.canvas = document.createElement("canvas");
    this.canvas.className = "wave-canvas";
    this.tip = document.createElement("div");
    this.tip.className = "wave-tip hidden";
    this.wrap.append(this.canvas, this.tip);
    this.muteBtn = document.createElement("button");
    this.muteBtn.type = "button";
    this.muteBtn.className = "wave-mute";
    this.muteBtn.title = "Silenciar";
    c.append(this.btn, this.time, this.wrap, this.muteBtn);
    this.ctx = this.canvas.getContext("2d");
  }

  _bind() {
    const a = this.audio;
    this.btn.addEventListener("click", () => {
      if (!this._src()) return;
      if (a.paused) a.play().catch(() => {});
      else a.pause();
    });
    this.muteBtn.addEventListener("click", () => {
      a.muted = !a.muted;
      this._updateMute();
    });
    a.addEventListener("volumechange", () => this._updateMute());
    a.addEventListener("play", () => { this._updateButton(); this._startLoop(); });
    a.addEventListener("pause", () => { this._updateButton(); this._stopLoop(); this.draw(); });
    a.addEventListener("ended", () => { this._updateButton(); this._stopLoop(); this.draw(); });
    a.addEventListener("timeupdate", () => { this._updateTime(); if (!this.raf) this.draw(); });
    a.addEventListener("seeked", () => { this._updateTime(); this.draw(); });
    a.addEventListener("loadedmetadata", () => { this._updateTime(); this.draw(); });
    a.addEventListener("durationchange", () => { this._updateTime(); this.draw(); });
    a.addEventListener("loadstart", () => this._checkSource());
    a.addEventListener("emptied", () => { this._checkSource(); this._updateButton(); });

    const cv = this.canvas;
    cv.addEventListener("pointerdown", (e) => {
      if (!this._src()) return;
      this.dragging = true;
      cv.setPointerCapture(e.pointerId);
      this._seekFromEvent(e, true);
      if (a.paused) a.play().catch(() => {});
    });
    cv.addEventListener("pointermove", (e) => {
      this._hover(e);
      if (this.dragging) this._seekFromEvent(e, false);
    });
    const end = (e) => {
      if (!this.dragging) return;
      this.dragging = false;
      this._seekFromEvent(e, true);
      try { cv.releasePointerCapture(e.pointerId); } catch (_) {}
    };
    cv.addEventListener("pointerup", end);
    cv.addEventListener("pointercancel", () => { this.dragging = false; });
    cv.addEventListener("pointerleave", () => {
      if (this.dragging) return;
      this.hoverX = null;
      this.tip.classList.add("hidden");
      this.draw();
    });

    this.ro = new ResizeObserver(() => this.redraw());
    this.ro.observe(this.wrap);
  }

  _duration() {
    const d = this.audio.duration;
    if (Number.isFinite(d) && d > 0) return d;
    return this.peaksDuration || 0;
  }

  _xToTime(e) {
    const r = this.canvas.getBoundingClientRect();
    const x = Math.min(Math.max(e.clientX - r.left, 0), r.width);
    return { x, t: r.width ? (x / r.width) * this._duration() : 0 };
  }

  _seekFromEvent(e, force) {
    const dur = this._duration();
    if (!dur) return;
    const now = performance.now();
    if (!force && now - this.lastSeekAt < 60) return;
    this.lastSeekAt = now;
    const { t } = this._xToTime(e);
    try { this.audio.currentTime = t; } catch (_) {}
    this._updateTime(t);
    this.draw(t);
  }

  _hover(e) {
    const dur = this._duration();
    const { x, t } = this._xToTime(e);
    this.hoverX = x;
    if (dur && this._src()) {
      this.tip.textContent = _fmtTime(t);
      this.tip.classList.remove("hidden");
      const w = this.tip.offsetWidth || 30;
      const maxLeft = Math.max(0, this.wrap.clientWidth - w);
      this.tip.style.left = `${Math.min(Math.max(x - w / 2, 0), maxLeft)}px`;
    }
    this.draw();
  }

  _startLoop() {
    if (this.raf) return;
    const tick = () => {
      this.raf = 0;
      if (this.audio.paused) return;
      this._updateTime();
      this.draw();
      this.raf = requestAnimationFrame(tick);
    };
    this.raf = requestAnimationFrame(tick);
  }

  _stopLoop() {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
  }

  _updateButton() {
    const playing = !this.audio.paused && !!this._src();
    this.btn.innerHTML = playing ? _ICON_PAUSE : _ICON_PLAY;
    this.btn.classList.toggle("is-playing", playing);
    this.btn.disabled = !this._src();
    this._updateMute();
  }

  _updateMute() {
    this.muteBtn.innerHTML = this.audio.muted || this.audio.volume === 0 ? _ICON_MUTE : _ICON_VOL;
  }

  _updateTime(cur) {
    const src = this._src();
    const c = src ? (cur ?? this.audio.currentTime) : 0;
    const d = src ? this._duration() : 0;
    this.time.textContent = `${_fmtTime(c)} / ${_fmtTime(d)}`;
  }

  _checkSource() {
    const src = this._src();
    if (src === this.lastSrc) return;
    this.lastSrc = src;
    if (this.abort) this.abort.abort();
    this.abort = null;
    this.peaks = null;
    this.peaksDuration = 0;
    this.loading = false;
    this._updateTime();
    this._updateButton();
    if (!src) { this._stopLoop(); this.draw(); return; }
    const url = this.getPeaksUrl();
    if (!url) { this.draw(); return; }
    const hit = _peaksCache.get(url);
    if (hit) {
      this.peaks = hit.peaks;
      this.peaksDuration = hit.duration;
      this._updateTime();
      this.draw();
      return;
    }
    this.loading = true;
    const ctrl = new AbortController();
    this.abort = ctrl;
    this._pulse();
    fetch(url, { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error("peaks"))))
      .then((data) => {
        if (this.abort !== ctrl || !Array.isArray(data.peaks)) return;
        _peaksCache.set(url, data);
        this.peaks = data.peaks;
        this.peaksDuration = data.duration || 0;
        this.loading = false;
        this._updateTime();
        this.draw();
      })
      .catch(() => {
        if (this.abort !== ctrl) return;
        this.loading = false;
        this.draw();
      });
  }

  _pulse() {
    if (this._pulsing) return;
    this._pulsing = true;
    const step = () => {
      if (!this.loading) { this._pulsing = false; this.draw(); return; }
      this.draw();
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  redraw() {
    this._sizeCanvas();
    this.draw();
  }

  _sizeCanvas() {
    const dpr = window.devicePixelRatio || 1;
    const w = this.wrap.clientWidth;
    const h = this.wrap.clientHeight;
    const pw = Math.max(1, Math.round(w * dpr));
    const ph = Math.max(1, Math.round(h * dpr));
    if (this.canvas.width !== pw || this.canvas.height !== ph) {
      this.canvas.width = pw;
      this.canvas.height = ph;
    }
    this._w = w;
    this._h = h;
    this._dpr = dpr;
  }

  _resample(n) {
    const out = new Array(n);
    const src = this.peaks;
    if (!src || !src.length) {
      const pulse = this.loading ? 0.06 + 0.03 * Math.sin(performance.now() / 300) : 0.08;
      return out.fill(pulse);
    }
    const len = src.length;
    for (let i = 0; i < n; i++) {
      const a = Math.floor((i * len) / n);
      const b = Math.max(a + 1, Math.floor(((i + 1) * len) / n));
      let m = 0;
      for (let j = a; j < b && j < len; j++) if (src[j] > m) m = src[j];
      out[i] = m;
    }
    return out;
  }

  draw(overrideTime) {
    if (!this._w) this._sizeCanvas();
    const w = this._w, h = this._h, dpr = this._dpr || 1;
    if (!w || !h) return;
    const ctx = this.ctx;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    const n = Math.floor(w / 3);
    if (n < 1) return;
    const bars = this._resample(n);
    const dur = this._src() ? this._duration() : 0;
    const cur = overrideTime ?? (this._src() ? this.audio.currentTime : 0);
    const playedX = dur ? (cur / dur) * w : 0;
    const hoverX = this.hoverX;
    const topH = Math.floor(h * 0.68);
    const refH = h - topH - 1;
    const played = this.color();
    const mid = this._withAlpha(played, 0.55);
    for (let i = 0; i < n; i++) {
      const x = i * 3;
      const cx = x + 1;
      let col = "rgba(255,255,255,0.28)";
      if (cx < playedX) col = played;
      else if (hoverX !== null && cx < hoverX) col = mid;
      const v = bars[i];
      const bh = Math.max(1, v * topH);
      const rh = Math.max(1, v * refH);
      ctx.globalAlpha = 1;
      ctx.fillStyle = col;
      ctx.fillRect(x, topH - bh, 2, bh);
      ctx.globalAlpha = 0.35;
      ctx.fillRect(x, topH + 1, 2, rh);
    }
    ctx.globalAlpha = 1;
    if (hoverX !== null && this._src()) {
      ctx.fillStyle = "rgba(255,255,255,0.6)";
      ctx.fillRect(Math.round(hoverX), 0, 1, h);
    }
  }

  _withAlpha(color, a) {
    const m = color.match(/rgba?\(([^)]+)\)/);
    if (!m) return color;
    const [r, g, b] = m[1].split(",").map((s) => s.trim());
    return `rgba(${r}, ${g}, ${b}, ${a})`;
  }
}
