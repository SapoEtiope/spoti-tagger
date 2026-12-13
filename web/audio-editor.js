/* Editor de audio: corte, fundidos, volumen, ecualizador y normalización.
 *
 * La previsualización usa Web Audio con los mismos filtros (biquads del Audio EQ Cookbook) que el
 * servidor aplica con FFmpeg al guardar (spoti_tagger/audio_edit.py), para que lo que se oye sea lo
 * que se guarda. Si cambias un filtro aquí, cámbialo también allí.
 */

const AudioEditor = (() => {
  const BLOCK = 256; // muestras por bloque del resumen de picos (para dibujar rápido con zoom alejado)
  const NORM_TARGET = -14; // LUFS (volumen de referencia de Spotify)
  const NORM_CEILING = -1; // dBTP máximo tras normalizar

  const $ = (id) => document.getElementById(id);
  const clamp = (v, a, b) => Math.min(Math.max(v, a), b);
  const dbToLin = (db) => Math.pow(10, db / 20);

  function fmt(t, decimals = 1) {
    if (!Number.isFinite(t) || t < 0) t = 0;
    const m = Math.floor(t / 60);
    const s = t - m * 60;
    const sStr = s.toFixed(decimals).padStart(decimals ? decimals + 3 : 2, "0");
    return `${m}:${sStr}`;
  }

  function parseTime(str) {
    const s = String(str || "").trim().replace(",", ".");
    if (!s) return NaN;
    const parts = s.split(":");
    if (parts.length > 2) return NaN;
    let t = 0;
    for (const p of parts) {
      if (p === "" || isNaN(Number(p))) return NaN;
      t = t * 60 + Number(p);
    }
    return t;
  }

  const DEFAULTS = {
    fade_in: 0,
    fade_out: 0,
    gain_db: 0,
    low_db: 0,
    mid_db: 0,
    high_db: 0,
    highpass_hz: 0,
  };

  const S = {
    open: false,
    rel: null,
    ext: "",
    onChanged: null,
    buffer: null,
    duration: 0,
    sr: 44100,
    blocksMin: null,
    blocksMax: null,
    p: null, // parámetros de edición (start, end, fades, gain, eq)
    view: { t0: 0, t1: 1 },
    playhead: 0,
    playing: false,
    loop: false,
    bypass: false,
    src: null,
    startedCtx: 0,
    startedPos: 0,
    hoverX: null,
    drag: null,
    raf: 0,
    clipUntil: 0,
    busy: false,
    loadToken: 0,
  };

  let ctx = null;
  let N = null; // nodos de audio

  /* ==================== GRAFO DE AUDIO ==================== */

  function ensureContext() {
    if (ctx) return;
    ctx = new (window.AudioContext || window.webkitAudioContext)();
    const hp = ctx.createBiquadFilter();
    hp.type = "allpass";
    hp.Q.value = -3.0103; // en dB para highpass: Q lineal 0.7071 (Butterworth), igual que FFmpeg
    const low = ctx.createBiquadFilter();
    low.type = "lowshelf";
    low.frequency.value = 120;
    const mid = ctx.createBiquadFilter();
    mid.type = "peaking";
    mid.frequency.value = 1000;
    mid.Q.value = 0.8;
    const high = ctx.createBiquadFilter();
    high.type = "highshelf";
    high.frequency.value = 8000;
    const vol = ctx.createGain();
    const fade = ctx.createGain();
    const wet = ctx.createGain();
    const dry = ctx.createGain();
    dry.gain.value = 0;
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 4096;
    analyser.smoothingTimeConstant = 0.8;
    hp.connect(low).connect(mid).connect(high).connect(vol).connect(fade).connect(wet).connect(analyser);
    dry.connect(analyser);
    analyser.connect(ctx.destination);
    // Copias sin conectar, solo para dibujar la curva del ecualizador sin tocar las que suenan
    const draw = {};
    for (const [k, f] of Object.entries({ hp, low, mid, high })) {
      const c = ctx.createBiquadFilter();
      c.type = f.type;
      c.frequency.value = f.frequency.value;
      c.Q.value = f.Q.value;
      draw[k] = c;
    }
    draw.hp.type = "highpass";
    N = { hp, low, mid, high, vol, fade, wet, dry, analyser, draw };
  }

  function applyLiveParams() {
    if (!N) return;
    const p = S.p;
    const now = ctx.currentTime;
    if (p.highpass_hz >= 10) {
      N.hp.type = "highpass";
      N.hp.frequency.setValueAtTime(p.highpass_hz, now);
    } else {
      N.hp.type = "allpass";
      N.hp.frequency.setValueAtTime(1000, now);
    }
    N.low.gain.setTargetAtTime(p.low_db, now, 0.02);
    N.mid.gain.setTargetAtTime(p.mid_db, now, 0.02);
    N.high.gain.setTargetAtTime(p.high_db, now, 0.02);
    N.vol.gain.setTargetAtTime(dbToLin(p.gain_db), now, 0.02);
    N.wet.gain.setTargetAtTime(S.bypass ? 0 : 1, now, 0.01);
    N.dry.gain.setTargetAtTime(S.bypass ? 1 : 0, now, 0.01);
  }

  // Envolvente de fundidos (0..1) en el instante t de la canción
  function envelope(t) {
    const p = S.p;
    let e = 1;
    if (p.fade_in > 0 && t < p.start + p.fade_in) e = Math.min(e, (t - p.start) / p.fade_in);
    if (p.fade_out > 0 && t > p.end - p.fade_out) e = Math.min(e, (p.end - t) / p.fade_out);
    return clamp(e, 0, 1);
  }

  function scheduleFades(pos) {
    const g = N.fade.gain;
    const now = ctx.currentTime;
    g.cancelScheduledValues(now);
    const p = S.p;
    const pts = [pos, p.start + p.fade_in, p.end - p.fade_out, p.end]
      .filter((t) => t >= pos && t <= p.end)
      .sort((a, b) => a - b);
    g.setValueAtTime(envelope(pos), now);
    for (const t of pts.slice(1)) g.linearRampToValueAtTime(envelope(t), now + (t - pos));
  }

  function currentTime() {
    if (!S.playing) return S.playhead;
    return S.startedPos + (ctx.currentTime - S.startedCtx);
  }

  function play() {
    if (!S.buffer) return;
    stopSource();
    ensureContext();
    if (ctx.state === "suspended") ctx.resume();
    const p = S.p;
    let pos = clamp(S.playhead, p.start, p.end);
    if (pos >= p.end - 0.02) pos = p.start;
    const src = ctx.createBufferSource();
    src.buffer = S.buffer;
    src.connect(N.hp);
    src.connect(N.dry);
    applyLiveParams();
    scheduleFades(pos);
    src.start(0, pos, p.end - pos);
    src.onended = () => {
      if (S.src !== src) return;
      S.src = null;
      S.playing = false;
      S.playhead = S.p.end;
      if (S.loop && S.open) {
        S.playhead = S.p.start;
        play();
      } else {
        updateTransport();
        draw();
      }
    };
    S.src = src;
    S.startedCtx = ctx.currentTime;
    S.startedPos = pos;
    S.playing = true;
    updateTransport();
    startLoop();
  }

  function stopSource() {
    if (S.src) {
      const s = S.src;
      S.src = null;
      try { s.stop(); } catch (_) {}
      try { s.disconnect(); } catch (_) {}
    }
  }

  function pause() {
    if (S.playing) S.playhead = currentTime();
    stopSource();
    S.playing = false;
    updateTransport();
    draw();
  }

  function togglePlay() {
    if (S.playing) pause();
    else play();
  }

  // Tras cambiar corte o fundidos, reanudar desde donde iba para que se oiga el cambio
  function restartIfPlaying() {
    if (S.playing) {
      S.playhead = currentTime();
      play();
    }
  }

  function seek(t) {
    S.playhead = clamp(t, 0, S.duration);
    if (S.playing) {
      if (S.playhead < S.p.start || S.playhead >= S.p.end) S.playhead = clamp(S.playhead, S.p.start, S.p.end);
      play();
    } else {
      draw();
      updateTransport();
    }
  }

  /* ==================== CARGA ==================== */

  function buildBlocks(buffer) {
    const chans = [];
    for (let c = 0; c < buffer.numberOfChannels; c++) chans.push(buffer.getChannelData(c));
    const n = buffer.length;
    const nb = Math.ceil(n / BLOCK);
    const mins = new Float32Array(nb);
    const maxs = new Float32Array(nb);
    for (let b = 0; b < nb; b++) {
      let mn = 0, mx = 0;
      const a = b * BLOCK, e = Math.min(n, a + BLOCK);
      for (const ch of chans) {
        for (let i = a; i < e; i++) {
          const v = ch[i];
          if (v < mn) mn = v;
          else if (v > mx) mx = v;
        }
      }
      mins[b] = mn;
      maxs[b] = mx;
    }
    S.blocksMin = mins;
    S.blocksMax = maxs;
  }

  async function open(rel, title, onChanged, onClosed) {
    if (S.open) close(true);
    ensureContext();
    if (ctx.state === "suspended") ctx.resume();
    S.open = true;
    S.rel = rel;
    S.onChanged = onChanged || null;
    S.onClosed = onClosed || null;
    S.buffer = null;
    S.bypass = false;
    S.loop = false;
    $("ae-title").textContent = title || rel;
    $("audio-editor-modal").classList.remove("hidden");
    await loadAudio();
  }

  async function loadAudio() {
    const token = ++S.loadToken;
    $("ae-loading").textContent = "Cargando audio...";
    $("ae-loading").classList.remove("hidden");
    $("ae-main").classList.add("hidden");
    $("ae-apply").disabled = true;
    try {
      const [infoRes, audioRes] = await Promise.all([
        fetch(`/api/audio/edit/info?rel=${encodeURIComponent(S.rel)}`),
        fetch(`/api/audio/stream?rel=${encodeURIComponent(S.rel)}&v=${Date.now()}`, { cache: "no-store" }),
      ]);
      const info = await infoRes.json();
      if (!audioRes.ok) throw new Error("No se pudo leer el archivo.");
      if (!info.ffmpeg) throw new Error("FFmpeg no está instalado: hace falta para guardar los cambios.");
      const bytes = await audioRes.arrayBuffer();
      const buffer = await ctx.decodeAudioData(bytes);
      if (token !== S.loadToken || !S.open) return;
      S.ext = info.ext || "";
      $("ae-restore").classList.toggle("hidden", !info.has_backup);
      S.buffer = buffer;
      S.duration = buffer.duration;
      S.sr = buffer.sampleRate;
      buildBlocks(buffer);
      S.p = { start: 0, end: S.duration, ...DEFAULTS };
      S.view = { t0: 0, t1: S.duration };
      S.playhead = 0;
      $("ae-norm-info").textContent = "";
      delete $("ae-norm-info").dataset.stale;
      $("ae-loading").classList.add("hidden");
      $("ae-main").classList.remove("hidden");
      syncControls();
      applyLiveParams();
      requestAnimationFrame(() => {
        resizeCanvases();
        draw();
        drawEq();
      });
    } catch (err) {
      if (token !== S.loadToken) return;
      $("ae-loading").textContent = `Error: ${err.message || err}`;
    }
  }

  function isDirty() {
    if (!S.p) return false;
    const p = S.p;
    if (p.start > 0.0005 || p.end < S.duration - 0.0005) return true;
    return Object.keys(DEFAULTS).some((k) => Math.abs(p[k] - DEFAULTS[k]) > 1e-6);
  }

  function close(force = false) {
    if (!S.open) return;
    if (!force && !S.busy && isDirty() && !confirm("¿Cerrar sin aplicar los cambios?")) return;
    if (S.busy && !force) return;
    pause();
    S.open = false;
    S.loadToken++;
    S.buffer = null;
    S.blocksMin = S.blocksMax = null;
    $("audio-editor-modal").classList.add("hidden");
    stopLoop();
    const cb = S.onClosed;
    S.onClosed = null;
    if (cb) setTimeout(cb, 0);
  }

  /* ==================== DIBUJO ==================== */

  const cv = {};

  function resizeCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.parentElement.clientWidth;
    const h = canvas.parentElement.clientHeight;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    canvas.style.width = `${w}px`;
    canvas.style.height = `${h}px`;
    return { w, h, dpr };
  }

  function resizeCanvases() {
    cv.wave = { el: $("ae-wave"), ...resizeCanvas($("ae-wave")) };
    cv.over = { el: $("ae-overview"), ...resizeCanvas($("ae-overview")) };
    const eq = $("ae-eq-canvas");
    const dpr = window.devicePixelRatio || 1;
    const w = eq.clientWidth, h = eq.clientHeight;
    eq.width = Math.max(1, Math.round(w * dpr));
    eq.height = Math.max(1, Math.round(h * dpr));
    cv.eq = { el: eq, w, h, dpr };
  }

  function accent(a = 1) {
    const cs = getComputedStyle(document.documentElement);
    const g = (n) => cs.getPropertyValue(n).trim() || "0";
    return `rgba(${g("--accent-r")}, ${g("--accent-g")}, ${g("--accent-b")}, ${a})`;
  }

  // Mínimo y máximo de la señal entre dos instantes
  function rangeMinMax(ta, tb) {
    const a = Math.max(0, Math.floor(ta * S.sr));
    const b = Math.min(S.buffer.length, Math.max(a + 1, Math.floor(tb * S.sr)));
    let mn = 0, mx = 0;
    if (b - a >= BLOCK * 2) {
      const ba = Math.floor(a / BLOCK), bb = Math.ceil(b / BLOCK);
      for (let i = ba; i < bb; i++) {
        if (S.blocksMin[i] < mn) mn = S.blocksMin[i];
        if (S.blocksMax[i] > mx) mx = S.blocksMax[i];
      }
    } else {
      for (let c = 0; c < S.buffer.numberOfChannels; c++) {
        const ch = S.buffer.getChannelData(c);
        for (let i = a; i < b; i++) {
          const v = ch[i];
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        }
      }
    }
    return [mn, mx];
  }

  function niceStep(span, px) {
    const target = (span / px) * 90; // ~1 etiqueta cada 90 px
    const steps = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
    return steps.find((s) => s >= target) || 600;
  }

  function tToX(t, w) {
    return ((t - S.view.t0) / (S.view.t1 - S.view.t0)) * w;
  }

  function xToT(x, w) {
    return S.view.t0 + (x / w) * (S.view.t1 - S.view.t0);
  }

  function draw() {
    if (!S.buffer || !cv.wave) return;
    drawWave();
    drawOverview();
    updateTimeLabel();
  }

  function drawWave() {
    const { el, w, h, dpr } = cv.wave;
    const g = el.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const p = S.p;
    const rulerH = 18;
    const top = rulerH + 4;
    const mid = top + (h - top) / 2;
    const amp = (h - top) / 2 - 2;
    const span = S.view.t1 - S.view.t0;
    const gainLin = S.bypass ? 1 : dbToLin(p.gain_db);
    const xs = tToX(p.start, w), xe = tToX(p.end, w);

    // Regla de tiempo
    g.fillStyle = "rgba(255,255,255,0.04)";
    g.fillRect(0, 0, w, rulerH);
    const step = niceStep(span, w);
    g.font = "10px Segoe UI, sans-serif";
    g.textBaseline = "middle";
    const decimals = step < 0.1 ? 2 : step < 1 ? 1 : 0;
    for (let t = Math.ceil(S.view.t0 / step) * step; t <= S.view.t1; t += step) {
      const x = Math.round(tToX(t, w)) + 0.5;
      g.fillStyle = "rgba(255,255,255,0.25)";
      g.fillRect(x, rulerH - 5, 1, 5);
      g.fillStyle = "rgba(255,255,255,0.55)";
      g.fillText(fmt(t, decimals), x + 3, rulerH / 2);
    }

    // Línea central
    g.fillStyle = "rgba(255,255,255,0.08)";
    g.fillRect(0, Math.round(mid), w, 1);

    // Onda: dentro del corte con color y efecto de volumen/fundidos; fuera, gris
    const colIn = accent(0.95);
    const colOut = "rgba(255,255,255,0.22)";
    const colClip = "#ef4444";
    const tPerPx = span / w;
    for (let x = 0; x < w; x++) {
      const ta = S.view.t0 + x * tPerPx;
      const tb = ta + tPerPx;
      if (tb < 0 || ta > S.duration) continue;
      let [mn, mx] = rangeMinMax(ta, tb);
      const inside = ta + tPerPx / 2 >= p.start && ta + tPerPx / 2 <= p.end;
      if (inside) {
        const k = gainLin * (S.bypass ? 1 : envelope(ta + tPerPx / 2));
        mn *= k;
        mx *= k;
      }
      const clipped = inside && (mx > 1 || mn < -1);
      const y1 = mid - clamp(mx, -1, 1) * amp;
      const y2 = mid - clamp(mn, -1, 1) * amp;
      g.fillStyle = inside ? colIn : colOut;
      g.fillRect(x, y1, 1, Math.max(1, y2 - y1));
      if (clipped) {
        g.fillStyle = colClip;
        if (mx > 1) g.fillRect(x, top, 1, 3);
        if (mn < -1) g.fillRect(x, h - 3, 1, 3);
      }
    }

    // Zonas fuera del corte, oscurecidas
    g.fillStyle = "rgba(0,0,0,0.45)";
    if (xs > 0) g.fillRect(0, rulerH, Math.min(xs, w), h - rulerH);
    if (xe < w) g.fillRect(Math.max(0, xe), rulerH, w - Math.max(0, xe), h - rulerH);

    // Envolvente de fundidos
    if (!S.bypass && (p.fade_in > 0 || p.fade_out > 0)) {
      g.strokeStyle = "rgba(250, 204, 21, 0.85)";
      g.lineWidth = 1.5;
      g.beginPath();
      const pts = [p.start, p.start + p.fade_in, p.end - p.fade_out, p.end];
      pts.forEach((t, i) => {
        const x = tToX(t, w);
        const y = top + (1 - envelope(t)) * (h - top - 2);
        if (i === 0) g.moveTo(x, y);
        else g.lineTo(x, y);
      });
      g.stroke();
    }

    // Marcas de inicio y fin
    for (const [x, label] of [[xs, "INICIO"], [xe, "FIN"]]) {
      if (x < -10 || x > w + 10) continue;
      g.fillStyle = accent(1);
      g.fillRect(Math.round(x) - 1, rulerH, 2, h - rulerH);
      const tabW = label === "FIN" ? 26 : 40;
      const tx = label === "FIN" ? x - tabW : x;
      g.fillRect(tx, rulerH, tabW, 14);
      g.fillStyle = "#04130a";
      g.font = "bold 9px Segoe UI, sans-serif";
      g.fillText(label, tx + 4, rulerH + 7);
    }

    // Cursor de reproducción
    const xp = tToX(currentTime(), w);
    if (xp >= 0 && xp <= w) {
      g.fillStyle = "#fff";
      g.fillRect(Math.round(xp), rulerH, 1, h - rulerH);
      g.beginPath();
      g.moveTo(xp - 5, rulerH);
      g.lineTo(xp + 5, rulerH);
      g.lineTo(xp, rulerH + 6);
      g.fill();
    }

    // Ratón
    if (S.hoverX !== null && !S.drag) {
      g.fillStyle = "rgba(255,255,255,0.35)";
      g.fillRect(Math.round(S.hoverX), rulerH, 1, h - rulerH);
    }
  }

  function drawOverview() {
    const { el, w, h, dpr } = cv.over;
    const g = el.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const p = S.p;
    const mid = h / 2;
    const tPerPx = S.duration / w;
    for (let x = 0; x < w; x++) {
      const ta = x * tPerPx;
      const [mn, mx] = rangeMinMax(ta, ta + tPerPx);
      const inside = ta >= p.start && ta <= p.end;
      g.fillStyle = inside ? accent(0.6) : "rgba(255,255,255,0.18)";
      const y1 = mid - mx * (mid - 1), y2 = mid - mn * (mid - 1);
      g.fillRect(x, y1, 1, Math.max(1, y2 - y1));
    }
    // Ventana visible
    const vx = (S.view.t0 / S.duration) * w;
    const vw = Math.max(3, ((S.view.t1 - S.view.t0) / S.duration) * w);
    g.fillStyle = "rgba(255,255,255,0.08)";
    g.fillRect(vx, 0, vw, h);
    g.strokeStyle = "rgba(255,255,255,0.55)";
    g.lineWidth = 1;
    g.strokeRect(vx + 0.5, 0.5, vw - 1, h - 1);
    const xp = (currentTime() / S.duration) * w;
    g.fillStyle = "#fff";
    g.fillRect(Math.round(xp), 0, 1, h);
  }

  /* ==================== ECUALIZADOR (curva + espectro) ==================== */

  const EQ_FMIN = 20, EQ_FMAX = 20000, EQ_DB = 15;
  let eqFreqs = null;

  function drawEq() {
    if (!cv.eq || !N || !S.p) return;
    const { el, w, h, dpr } = cv.eq;
    if (!w || !h) return;
    const g = el.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const fx = (f) => (Math.log(f / EQ_FMIN) / Math.log(EQ_FMAX / EQ_FMIN)) * w;
    const dy = (db) => h / 2 - (db / EQ_DB) * (h / 2 - 4);

    // Rejilla
    g.font = "9px Segoe UI, sans-serif";
    g.fillStyle = "rgba(255,255,255,0.35)";
    for (const [f, lbl] of [[100, "100"], [1000, "1k"], [10000, "10k"]]) {
      const x = Math.round(fx(f)) + 0.5;
      g.fillRect(x, 0, 1, h);
      g.fillText(lbl, x + 2, h - 3);
    }
    g.fillStyle = "rgba(255,255,255,0.12)";
    g.fillRect(0, Math.round(h / 2), w, 1);

    // Espectro en directo
    if (S.playing) {
      const bins = new Float32Array(N.analyser.frequencyBinCount);
      N.analyser.getFloatFrequencyData(bins);
      const nyq = ctx.sampleRate / 2;
      g.fillStyle = accent(0.18);
      g.beginPath();
      g.moveTo(0, h);
      for (let x = 0; x <= w; x += 2) {
        const f = EQ_FMIN * Math.pow(EQ_FMAX / EQ_FMIN, x / w);
        const db = bins[Math.min(bins.length - 1, Math.round((f / nyq) * bins.length))];
        const y = h - clamp((db + 100) / 80, 0, 1) * h;
        g.lineTo(x, y);
      }
      g.lineTo(w, h);
      g.fill();
    }

    // Curva de respuesta de los filtros
    const n = Math.max(2, Math.floor(w / 2));
    if (!eqFreqs || eqFreqs.length !== n) {
      eqFreqs = new Float32Array(n);
      for (let i = 0; i < n; i++) eqFreqs[i] = EQ_FMIN * Math.pow(EQ_FMAX / EQ_FMIN, i / (n - 1));
    }
    const total = new Float32Array(n).fill(1);
    const mag = new Float32Array(n), ph = new Float32Array(n);
    const p = S.p;
    const D = N.draw;
    D.low.gain.value = p.low_db;
    D.mid.gain.value = p.mid_db;
    D.high.gain.value = p.high_db;
    const filters = [D.low, D.mid, D.high];
    if (p.highpass_hz >= 10) {
      D.hp.frequency.value = p.highpass_hz;
      filters.push(D.hp);
    }
    for (const f of filters) {
      f.getFrequencyResponse(eqFreqs, mag, ph);
      for (let i = 0; i < n; i++) total[i] *= mag[i];
    }
    g.strokeStyle = accent(1);
    g.lineWidth = 2;
    g.beginPath();
    for (let i = 0; i < n; i++) {
      const x = (i / (n - 1)) * w;
      const y = dy(clamp(20 * Math.log10(total[i] || 1e-6), -EQ_DB, EQ_DB));
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    }
    g.stroke();
  }

  /* ==================== MEDIDOR + BUCLE DE ANIMACIÓN ==================== */

  const meterBuf = new Float32Array(2048);

  function updateMeter() {
    if (!N) return;
    let peak = 0;
    if (S.playing) {
      N.analyser.getFloatTimeDomainData(meterBuf);
      for (let i = 0; i < meterBuf.length; i++) {
        const v = Math.abs(meterBuf[i]);
        if (v > peak) peak = v;
      }
    }
    const db = peak > 0 ? 20 * Math.log10(peak) : -90;
    const pct = clamp((db + 48) / 48, 0, 1) * 100;
    const fill = $("ae-meter-fill");
    fill.style.width = `${pct}%`;
    if (db >= -0.1) S.clipUntil = performance.now() + 1500;
    const clip = performance.now() < S.clipUntil;
    fill.classList.toggle("hot", db > -6);
    $("ae-meter-clip").classList.toggle("on", clip);
  }

  function startLoop() {
    if (S.raf) return;
    const tick = () => {
      S.raf = 0;
      if (!S.open) return;
      if (S.playing) {
        // Seguir el cursor si sale de la vista
        const t = currentTime();
        const span = S.view.t1 - S.view.t0;
        if (span < S.duration && (t > S.view.t1 || t < S.view.t0)) setView(t - span * 0.05, t + span * 0.95);
      }
      draw();
      drawEq();
      updateMeter();
      if (S.playing || performance.now() < S.clipUntil) S.raf = requestAnimationFrame(tick);
      else updateMeter();
    };
    S.raf = requestAnimationFrame(tick);
  }

  function stopLoop() {
    if (S.raf) cancelAnimationFrame(S.raf);
    S.raf = 0;
  }

  /* ==================== VISTA / ZOOM ==================== */

  function setView(t0, t1) {
    const minSpan = Math.min(0.05, S.duration);
    let span = clamp(t1 - t0, minSpan, S.duration);
    t0 = clamp(t0, 0, S.duration - span);
    S.view = { t0, t1: t0 + span };
  }

  function zoomAt(t, factor) {
    const { t0, t1 } = S.view;
    const span = (t1 - t0) * factor;
    const k = (t - t0) / (t1 - t0);
    setView(t - span * k, t - span * k + span);
    draw();
  }

  /* ==================== CONTROLES ==================== */

  function syncControls() {
    const p = S.p;
    if (document.activeElement !== $("ae-start")) $("ae-start").value = fmt(p.start, 2);
    if (document.activeElement !== $("ae-end")) $("ae-end").value = fmt(p.end, 2);
    const removed = S.duration - (p.end - p.start);
    $("ae-cut-info").innerHTML =
      `Resultado: <b>${fmt(p.end - p.start, 1)}</b>` +
      (removed > 0.05 ? ` · se quitan ${fmt(removed, 1)}` : "");
    const lenHalf = (p.end - p.start) / 2;
    $("ae-fade-in").max = Math.min(10, lenHalf).toFixed(1);
    $("ae-fade-out").max = Math.min(15, lenHalf).toFixed(1);
    $("ae-fade-in").value = p.fade_in;
    $("ae-fade-out").value = p.fade_out;
    $("ae-fade-in-val").textContent = `${p.fade_in.toFixed(1)} s`;
    $("ae-fade-out-val").textContent = `${p.fade_out.toFixed(1)} s`;
    $("ae-gain").value = p.gain_db;
    $("ae-gain-val").textContent = `${p.gain_db > 0 ? "+" : ""}${p.gain_db.toFixed(1)} dB`;
    for (const k of ["low", "mid", "high"]) {
      const v = p[`${k}_db`];
      $(`ae-${k}`).value = v;
      $(`ae-${k}-val`).textContent = `${v > 0 ? "+" : ""}${v.toFixed(1).replace(".0", "")} dB`;
    }
    $("ae-highpass").value = String(p.highpass_hz);
    $("ae-loop").classList.toggle("active", S.loop);
    $("ae-bypass").classList.toggle("active", S.bypass);
    updateMode();
  }

  function updateMode() {
    const el = $("ae-mode");
    const dirty = isDirty();
    $("ae-apply").disabled = !dirty || S.busy;
    if (!dirty) {
      el.textContent = "Sin cambios";
      el.className = "ae-mode";
      return;
    }
    const p = S.p;
    const onlyCut = Object.keys(DEFAULTS).every((k) => Math.abs(p[k]) < 1e-6);
    const lossless = [".flac", ".wav"].includes(S.ext) || ([".mp3", ".m4a"].includes(S.ext) && onlyCut);
    if (lossless) {
      el.textContent = "✓ Sin pérdida de calidad";
      el.className = "ae-mode ok";
    } else {
      const fmtName = { ".mp3": "MP3 320 kbps", ".m4a": "AAC 256 kbps", ".ogg": "Vorbis", ".opus": "Opus 192 kbps" }[S.ext] || S.ext;
      el.textContent = `Se recodificará a ${fmtName} (algo de pérdida)`;
      el.className = "ae-mode warn";
    }
  }

  function setParam(key, value, { restart = false } = {}) {
    const info = $("ae-norm-info");
    if (info.textContent && !info.dataset.stale && ["low_db", "mid_db", "high_db", "highpass_hz", "start", "end"].includes(key) && S.p[key] !== value) {
      info.dataset.stale = "1";
      info.textContent += " · has cambiado el corte o el EQ: vuelve a normalizar";
    }
    S.p[key] = value;
    if (key === "start" || key === "end" || key === "fade_in" || key === "fade_out") {
      const half = (S.p.end - S.p.start) / 2;
      S.p.fade_in = Math.min(S.p.fade_in, half);
      S.p.fade_out = Math.min(S.p.fade_out, half);
    }
    applyLiveParams();
    syncControls();
    draw();
    drawEq();
    if (restart) restartIfPlaying();
  }

  function setCut(start, end, restart = true) {
    start = clamp(start, 0, S.duration);
    end = clamp(end, 0, S.duration);
    if (end < start) [start, end] = [end, start];
    if (end - start < 0.1) return;
    S.p.start = start;
    S.p.end = end;
    setParam("start", start, { restart });
  }

  function trimSilence() {
    const thr = dbToLin(Number($("ae-silence-thr").value));
    const b = S.buffer;
    const chans = [];
    for (let c = 0; c < b.numberOfChannels; c++) chans.push(b.getChannelData(c));
    const n = b.length;
    let first = -1, last = -1;
    outer1: for (let i = 0; i < n; i++) {
      for (const ch of chans) if (Math.abs(ch[i]) > thr) { first = i; break outer1; }
    }
    if (first < 0) {
      window.showToast?.("Todo el audio está por debajo de ese nivel: prueba con un umbral más bajo.", "warn", 4500);
      return;
    }
    outer2: for (let i = n - 1; i >= 0; i--) {
      for (const ch of chans) if (Math.abs(ch[i]) > thr) { last = i; break outer2; }
    }
    const start = Math.max(0, first / S.sr - 0.03);
    const end = Math.min(S.duration, last / S.sr + 0.25);
    const cutA = start, cutB = S.duration - end;
    if (cutA < 0.1 && cutB < 0.1) {
      window.showToast?.("No hay silencios que recortar al principio ni al final.", "ok", 3500);
      return;
    }
    setCut(start, end);
    S.playhead = start;
    window.showToast?.(`Silencio detectado: ${cutA.toFixed(1)} s al principio y ${cutB.toFixed(1)} s al final.`, "ok", 4000);
  }

  function editParams() {
    return { ...S.p };
  }

  async function normalize() {
    const btn = $("ae-normalize");
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = "Midiendo...";
    try {
      const res = await fetch("/api/audio/loudness", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel: S.rel, params: editParams() }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Error al medir");
      if (data.lufs === null || data.lufs === undefined) throw new Error("El tramo es silencio.");
      let gain = NORM_TARGET - data.lufs;
      let limited = false;
      if (data.true_peak !== null && data.true_peak + gain > NORM_CEILING) {
        gain = NORM_CEILING - data.true_peak;
        limited = true;
      }
      gain = clamp(Math.round(gain * 10) / 10, -20, 20);
      setParam("gain_db", gain);
      const result = (data.lufs + gain).toFixed(1);
      delete $("ae-norm-info").dataset.stale;
      $("ae-norm-info").textContent =
        `Medido: ${data.lufs.toFixed(1)} LUFS · pico ${data.true_peak?.toFixed(1) ?? "?"} dBTP → ${gain > 0 ? "+" : ""}${gain.toFixed(1)} dB` +
        (limited ? ` (limitado para no saturar: quedará a ${result} LUFS)` : "");
    } catch (err) {
      window.showToast?.(`No se pudo normalizar: ${err.message}`, "error", 5000);
    } finally {
      btn.disabled = false;
      btn.textContent = old;
    }
  }

  async function apply() {
    if (!isDirty() || S.busy) return;
    S.busy = true;
    pause();
    const btn = $("ae-apply");
    btn.disabled = true;
    btn.textContent = "Aplicando...";
    try {
      const res = await fetch("/api/audio/edit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel: S.rel, params: editParams() }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Error al aplicar");
      window.showToast?.(
        `Audio editado (${fmt(data.duration, 1)})${data.mode === "lossless" ? " sin pérdida de calidad" : ""}. El original queda guardado por si quieres restaurarlo.`,
        "ok",
        5000
      );
      const rel = S.rel;
      const cb = S.onChanged;
      S.busy = false;
      close(true);
      if (cb) cb(rel);
    } catch (err) {
      window.showToast?.(`No se pudo aplicar: ${err.message}`, "error", 6000);
    } finally {
      S.busy = false;
      btn.textContent = "Aplicar cambios";
      if (S.open) updateMode();
    }
  }

  async function restoreOriginal() {
    if (S.busy) return;
    if (!confirm("¿Restaurar el archivo original? Se perderán todas las ediciones hechas sobre esta canción.")) return;
    S.busy = true;
    pause();
    try {
      const res = await fetch("/api/audio/edit/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rel: S.rel, params: {} }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Error al restaurar");
      window.showToast?.("Original restaurado.", "ok");
      S.busy = false;
      if (S.onChanged) S.onChanged(S.rel);
      await loadAudio();
    } catch (err) {
      window.showToast?.(`No se pudo restaurar: ${err.message}`, "error", 5000);
    } finally {
      S.busy = false;
    }
  }

  function updateTransport() {
    const ICON_PLAY = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
    const ICON_PAUSE = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M6 5h4v14H6zm8 0h4v14h-4z"/></svg>';
    const btn = $("ae-play");
    btn.innerHTML = S.playing ? ICON_PAUSE : ICON_PLAY;
    btn.classList.toggle("is-playing", S.playing);
    updateTimeLabel();
  }

  function updateTimeLabel() {
    if (!S.p) return;
    $("ae-time").textContent = `${fmt(currentTime(), 1)} / ${fmt(S.duration, 1)}`;
  }

  /* ==================== EVENTOS ==================== */

  function bindWave() {
    const el = $("ae-wave");
    const tip = $("ae-tip");
    const HANDLE_PX = 8;

    const local = (e) => {
      const r = el.getBoundingClientRect();
      return { x: clamp(e.clientX - r.left, 0, r.width), w: r.width };
    };

    const handleAt = (x, w) => {
      const xs = tToX(S.p.start, w), xe = tToX(S.p.end, w);
      const ds = Math.abs(x - xs), de = Math.abs(x - xe);
      if (Math.min(ds, de) > HANDLE_PX) return null;
      return ds <= de ? "start" : "end";
    };

    el.addEventListener("pointerdown", (e) => {
      if (!S.buffer || e.button !== 0) return;
      const { x, w } = local(e);
      el.setPointerCapture(e.pointerId);
      const h = handleAt(x, w);
      S.drag = h ? { mode: h } : { mode: "pending", x0: x, t0: xToT(x, w) };
    });

    el.addEventListener("pointermove", (e) => {
      if (!S.buffer) return;
      const { x, w } = local(e);
      const t = clamp(xToT(x, w), 0, S.duration);
      S.hoverX = x;
      tip.textContent = fmt(t, 2);
      tip.classList.remove("hidden");
      const tw = tip.offsetWidth || 40;
      tip.style.left = `${clamp(x - tw / 2, 0, w - tw)}px`;
      el.style.cursor = S.drag?.mode === "start" || S.drag?.mode === "end" || handleAt(x, w) ? "ew-resize" : "crosshair";

      const d = S.drag;
      if (!d) {
        if (!S.playing) draw();
        return;
      }
      if (d.mode === "pending" && Math.abs(x - d.x0) > 4) d.mode = "select";
      if (d.mode === "start") {
        S.p.start = clamp(t, 0, S.p.end - 0.1);
        setParam("start", S.p.start);
      } else if (d.mode === "end") {
        S.p.end = clamp(t, S.p.start + 0.1, S.duration);
        setParam("end", S.p.end);
      } else if (d.mode === "select") {
        const a = Math.min(d.t0, t), b = Math.max(d.t0, t);
        if (b - a >= 0.1) {
          S.p.start = a;
          S.p.end = b;
          setParam("start", a);
        }
      }
    });

    const end = (e) => {
      const d = S.drag;
      S.drag = null;
      try { el.releasePointerCapture(e.pointerId); } catch (_) {}
      if (!d) return;
      if (d.mode === "pending") seek(d.t0);
      else restartIfPlaying();
    };
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", () => { S.drag = null; });
    el.addEventListener("pointerleave", () => {
      S.hoverX = null;
      tip.classList.add("hidden");
      if (!S.playing) draw();
    });

    el.addEventListener("wheel", (e) => {
      if (!S.buffer) return;
      e.preventDefault();
      const { x, w } = local(e);
      const horizontal = e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY);
      if (horizontal) {
        const delta = e.shiftKey ? e.deltaY : e.deltaX;
        const span = S.view.t1 - S.view.t0;
        setView(S.view.t0 + (delta / w) * span, S.view.t1 + (delta / w) * span);
        draw();
      } else {
        zoomAt(xToT(x, w), Math.exp(e.deltaY * 0.0025));
      }
    }, { passive: false });

    el.addEventListener("dblclick", () => {
      setView(0, S.duration);
      draw();
    });

    const over = $("ae-overview");
    const moveView = (e) => {
      const r = over.getBoundingClientRect();
      const t = (clamp(e.clientX - r.left, 0, r.width) / r.width) * S.duration;
      const span = S.view.t1 - S.view.t0;
      setView(t - span / 2, t + span / 2);
      draw();
    };
    over.addEventListener("pointerdown", (e) => {
      if (!S.buffer) return;
      over.setPointerCapture(e.pointerId);
      over._drag = true;
      moveView(e);
    });
    over.addEventListener("pointermove", (e) => over._drag && moveView(e));
    over.addEventListener("pointerup", (e) => {
      over._drag = false;
      try { over.releasePointerCapture(e.pointerId); } catch (_) {}
    });
  }

  function bindControls() {
    $("ae-close").addEventListener("click", () => close());
    $("ae-cancel").addEventListener("click", () => close());
    $("ae-backdrop").addEventListener("click", () => close());
    $("ae-apply").addEventListener("click", apply);
    $("ae-restore").addEventListener("click", restoreOriginal);
    $("ae-play").addEventListener("click", togglePlay);
    $("ae-loop").addEventListener("click", () => {
      S.loop = !S.loop;
      syncControls();
    });
    $("ae-bypass").addEventListener("click", () => {
      S.bypass = !S.bypass;
      applyLiveParams();
      syncControls();
      draw();
    });
    $("ae-zoom-in").addEventListener("click", () => zoomAt(S.playing ? currentTime() : (S.view.t0 + S.view.t1) / 2, 0.5));
    $("ae-zoom-out").addEventListener("click", () => zoomAt((S.view.t0 + S.view.t1) / 2, 2));
    $("ae-zoom-fit").addEventListener("click", () => { setView(0, S.duration); draw(); });
    $("ae-zoom-sel").addEventListener("click", () => {
      const pad = (S.p.end - S.p.start) * 0.04;
      setView(S.p.start - pad, S.p.end + pad);
      draw();
    });

    const timeInput = (id, key) => {
      const el = $(id);
      const commit = () => {
        const t = parseTime(el.value);
        if (Number.isFinite(t)) {
          if (key === "start") setCut(t, S.p.end);
          else setCut(S.p.start, t);
        }
        el.value = fmt(S.p[key], 2);
      };
      el.addEventListener("change", commit);
      el.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { commit(); el.blur(); }
      });
    };
    timeInput("ae-start", "start");
    timeInput("ae-end", "end");
    $("ae-start-here").addEventListener("click", () => setCut(currentTime(), S.p.end));
    $("ae-end-here").addEventListener("click", () => setCut(S.p.start, currentTime()));
    $("ae-cut-reset").addEventListener("click", () => setCut(0, S.duration));
    $("ae-trim-silence").addEventListener("click", trimSilence);

    const slider = (id, key, restart) => {
      $(id).addEventListener("input", (e) => setParam(key, Number(e.target.value)));
      if (restart) $(id).addEventListener("change", () => restartIfPlaying());
    };
    slider("ae-fade-in", "fade_in", true);
    slider("ae-fade-out", "fade_out", true);
    slider("ae-gain", "gain_db");
    slider("ae-low", "low_db");
    slider("ae-mid", "mid_db");
    slider("ae-high", "high_db");
    $("ae-highpass").addEventListener("change", (e) => setParam("highpass_hz", Number(e.target.value)));
    // Doble clic en un deslizador = volver a 0
    for (const [id, key] of [["ae-gain", "gain_db"], ["ae-low", "low_db"], ["ae-mid", "mid_db"], ["ae-high", "high_db"], ["ae-fade-in", "fade_in"], ["ae-fade-out", "fade_out"]]) {
      $(id).addEventListener("dblclick", () => setParam(key, 0, { restart: key.startsWith("fade") }));
    }
    $("ae-gain-reset").addEventListener("click", () => {
      setParam("gain_db", 0);
      $("ae-norm-info").textContent = "";
      delete $("ae-norm-info").dataset.stale;
    });
    $("ae-normalize").addEventListener("click", normalize);
    $("ae-eq-reset").addEventListener("click", () => {
      Object.assign(S.p, { low_db: 0, mid_db: 0, high_db: 0, highpass_hz: 0 });
      setParam("low_db", 0);
    });

    document.addEventListener("keydown", (e) => {
      if (!S.open || !S.buffer) return;
      // Con el editor abierto, los atajos del resto de la app no deben dispararse
      e.stopPropagation();
      const tag = (e.target.tagName || "").toLowerCase();
      if (e.key === "Escape") {
        e.preventDefault();
        close();
        return;
      }
      if (tag === "input" || tag === "select" || tag === "textarea") return;
      const k = e.key.toLowerCase();
      if (e.code === "Space") { e.preventDefault(); togglePlay(); }
      else if (k === "i") setCut(currentTime(), S.p.end);
      else if (k === "o") setCut(S.p.start, currentTime());
      else if (k === "b") $("ae-bypass").click();
      else if (k === "l") $("ae-loop").click();
      else if (k === "+" || k === "=") $("ae-zoom-in").click();
      else if (k === "-") $("ae-zoom-out").click();
      else if (e.key === "Home") seek(S.p.start);
    }, true);

    new ResizeObserver(() => {
      if (!S.open || !S.buffer) return;
      resizeCanvases();
      draw();
      drawEq();
    }).observe($("ae-main"));
  }

  function init() {
    bindWave();
    bindControls();
    updateTransport();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();

  return { open, close, isOpen: () => S.open };
})();
