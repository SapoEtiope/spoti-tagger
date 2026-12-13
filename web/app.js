/* SpotiTagger Frontend — Glass UI, Fondo Dinámico por Carátula, Comparador A/B y Presets */

const DEFAULT_ACCENT = [29, 185, 84];

const state = {
  sourceMode: "inbox", // "inbox" | "spotify"
  config: {},
  ffmpegAvailable: false,
  ytdlpAvailable: false,
  inboxItems: [],
  spotifyItems: [],
  items: [],
  archives: [],
  inboxFolders: [],
  spotifyFolders: [],
  folders: [],
  spotifyTotalTracks: 0,
  alreadyInSpotifyCount: 0,
  exactDuplicateBytes: 0,
  presets: [],
  drafts: {},
  selectedIds: new Set(),
  exportedIds: new Set(),
  activeId: null,
  activeSpotifyRel: null,
  variantTimer: null,
};

const $ = (id) => document.getElementById(id);

function showToast(message, type = "ok", duration = 3600) {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  $("toast-container").appendChild(el);
  setTimeout(() => {
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 220);
  }, duration);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Error HTTP ${res.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function formatSize(bytes) {
  if (!bytes) return "0 B";
  const mb = bytes / (1024 * 1024);
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`;
}

function formatDuration(sec) {
  if (!sec || sec <= 0) return "";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, "0")}`;
}

/* ==================== TEMA DINÁMICO DESDE CARÁTULA ==================== */

function setAccentRgb(r, g, b) {
  const root = document.documentElement.style;
  root.setProperty("--accent-r", String(Math.round(r)));
  root.setProperty("--accent-g", String(Math.round(g)));
  root.setProperty("--accent-b", String(Math.round(b)));
  if (state.waveMain) state.waveMain.redraw();
  if (state.waveSpotify) state.waveSpotify.redraw();
}

function rgbToHsl(r, g, b) {
  r /= 255; g /= 255; b /= 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  let h = 0, s = 0;
  const l = (max + min) / 2;
  if (max !== min) {
    const d = max - min;
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
    else if (max === g) h = ((b - r) / d + 2) / 6;
    else h = ((r - g) / d + 4) / 6;
  }
  return [h, s, l];
}

function hslToRgb(h, s, l) {
  if (s === 0) {
    const v = Math.round(l * 255);
    return [v, v, v];
  }
  const hue2rgb = (p, q, t) => {
    if (t < 0) t += 1;
    if (t > 1) t -= 1;
    if (t < 1 / 6) return p + (q - p) * 6 * t;
    if (t < 1 / 2) return q;
    if (t < 2 / 3) return p + (q - p) * (2 / 3 - t) * 6;
    return p;
  };
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  return [
    Math.round(hue2rgb(p, q, h + 1 / 3) * 255),
    Math.round(hue2rgb(p, q, h) * 255),
    Math.round(hue2rgb(p, q, h - 1 / 3) * 255),
  ];
}

function extractAccentFromImg(imgEl) {
  try {
    const canvas = document.createElement("canvas");
    const size = 24;
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(imgEl, 0, 0, size, size);
    const data = ctx.getImageData(0, 0, size, size).data;

    let bestScore = -1;
    let bestRgb = null;
    let sumR = 0, sumG = 0, sumB = 0, count = 0;

    for (let i = 0; i < data.length; i += 4) {
      const a = data[i + 3];
      if (a < 180) continue;
      const r = data[i], g = data[i + 1], b = data[i + 2];
      sumR += r; sumG += g; sumB += b; count++;
      const [, s, l] = rgbToHsl(r, g, b);
      // Premia colores vivos con luminosidad media (evita negros/blancos puros)
      const lumWeight = 1 - Math.abs(l - 0.52) * 1.7;
      const score = s * 1.6 + Math.max(0, lumWeight) * 0.7;
      if (s > 0.18 && l > 0.14 && l < 0.88 && score > bestScore) {
        bestScore = score;
        bestRgb = [r, g, b];
      }
    }

    if (!bestRgb && count > 0) {
      bestRgb = [sumR / count, sumG / count, sumB / count];
    }
    if (!bestRgb) {
      setAccentRgb(...DEFAULT_ACCENT);
      return;
    }

    let [h, s, l] = rgbToHsl(bestRgb[0], bestRgb[1], bestRgb[2]);
    if (s < 0.14) {
      // Carátula monocroma (tipo Donda): tono plateado limpio y elegante
      setAccentRgb(198, 206, 218);
      return;
    }
    s = Math.min(0.88, Math.max(0.55, s * 1.15));
    l = Math.min(0.64, Math.max(0.50, l));
    setAccentRgb(...hslToRgb(h, s, l));
  } catch (_) {
    setAccentRgb(...DEFAULT_ACCENT);
  }
}

function updateDynamicBackdrop(src) {
  const bg = $("backdrop-img");
  if (!src) {
    bg.classList.remove("visible");
    bg.style.backgroundImage = "";
    setAccentRgb(...DEFAULT_ACCENT);
    return;
  }
  bg.style.backgroundImage = `url("${src.replaceAll('"', '\\"')}")`;
  bg.classList.add("visible");
}

/* ==================== ESTADO DE BORRADORES ==================== */

function draftKey(id) {
  return `${state.sourceMode}:${id}`;
}

function getDraft(item) {
  const key = draftKey(item.id);
  if (!state.drafts[key]) {
    const s = item.suggested || {};
    state.drafts[key] = {
      title: s.title || item.stem || "",
      artist: s.artist || "",
      featured: s.featured || "",
      album: s.album || "",
      album_artist: s.album_artist || s.artist || "",
      year: s.year || "",
      track_number: s.track_number || "",
      version: s.version || "",
      genre: s.genre || "",
      comment: s.comment || "",
      dest_mode: s.dest_mode || (item.subfolder ? "album" : "root"),
      dest_folder: s.dest_folder || s.album || item.subfolder || "",
      include_track_in_filename: Boolean(state.config.include_track_in_filename),
      file_action: state.config.file_action || "copy",
      cover_data_url: "",
      cover_id: "",
      keep_embedded_cover: Boolean(item.has_embedded_cover),
    };
  }
  return state.drafts[key];
}

function getActiveItem() {
  return state.items.find((it) => it.id === state.activeId) || null;
}

function updateTopbarMeta() {
  const pending = Math.max(0, state.inboxItems.length - state.alreadyInSpotifyCount);
  const tools = [];
  if (state.ffmpegAvailable) tools.push("FFmpeg");
  if (state.ytdlpAvailable) tools.push("yt-dlp");
  const toolsTxt = tools.length ? tools.join(" + ") + " listos" : "Sin FFmpeg";
  const fp = state.fpStatus;
  const fpTxt = fp && fp.running && fp.total ? ` · Huellas de audio ${fp.done}/${fp.total}` : "";
  $("topbar-meta").textContent = `${pending} pendientes · ${state.spotifyTotalTracks} en Spotify · ${toolsTxt}${fpTxt}`;
}

async function pollFingerprintStatus() {
  let delay = 30000;
  try {
    const st = await api("/api/fingerprint/status");
    state.fpStatus = st;
    updateTopbarMeta();
    if (st.running) delay = 3000;
  } catch (_) {}
  setTimeout(pollFingerprintStatus, delay);
}

/* ==================== CARGA INICIAL ==================== */

async function loadStatus() {
  const data = await api("/api/status");
  state.config = data.config;
  state.ffmpegAvailable = Boolean(data.ffmpeg_available);
  state.ytdlpAvailable = Boolean(data.ytdlp_available);
  setYtCookiesState(Boolean(data.youtube_cookies));
  $("toggle-ai").checked = Boolean(state.config.ai_enabled);
  updateTopbarMeta();
  const stale = data.stale_downloads || [];
  if (stale.length && !state.staleDownloadsWarned) {
    state.staleDownloadsWarned = true;
    const shown = stale.slice(0, 3).join(", ") + (stale.length > 3 ? ` y ${stale.length - 3} más` : "");
    showToast(
      `Tienes ${stale.length} descarga(s) en el Inbox sin exportar desde hace más de ${data.stale_download_days} días: ${shown}`,
      "warn",
      9000
    );
  }
  if (!state.fpPolling) {
    state.fpPolling = true;
    pollFingerprintStatus();
  }
}

async function loadPresets() {
  const data = await api("/api/presets");
  state.presets = data.presets || [];
  renderPresets();
}

function updateSourceModeChrome() {
  const isSpoti = state.sourceMode === "spotify";
  document.querySelectorAll("#source-switch .source-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.source === state.sourceMode);
  });

  $("sidebar-kicker").textContent = isSpoti ? "01 · Disco E:" : "01 · Entrada";
  $("sidebar-title").textContent = isSpoti ? "Biblioteca Spotify" : "Bandeja iCloud";
  $("inbox-search").placeholder = isSpoti
    ? "Buscar en Spotify: nombre, artista, álbum, año, era..."
    : "Buscar en el Inbox: nombre, artista, álbum, año, era...";
  $("dup-controls-row").classList.toggle("hidden", isSpoti);
  $("archives-box").classList.toggle("hidden", isSpoti || !state.archives.length);

  $("editor-kicker").textContent = isSpoti
    ? "02 · Editando archivo en Spotify (E:)"
    : "02 · Archivo en edición";
  $("main-audio-tag").textContent = isSpoti ? "SPOTIFY" : "INBOX";
  $("btn-edit-audio").classList.toggle("hidden", isSpoti);
  $("btn-to-inbox-current").classList.toggle("hidden", !isSpoti);
  $("move-file-wrap").classList.toggle("hidden", isSpoti);
  $("btn-save-track").textContent = isSpoti ? "Guardar cambios" : "Guardar en Spotify";
  $("btn-save-next").textContent = isSpoti ? "Guardar y siguiente →" : "Guardar y siguiente →";
}

function populateFolderFilter() {
  const filterEl = $("inbox-folder-filter");
  const prevFilter = state.pendingFilter ?? filterEl.value;
  filterEl.innerHTML = `
    <option value="__all__">Todas las carpetas (${state.items.length})</option>
    <option value="__root__">(Solo sueltas en raíz)</option>
    ${state.folders.map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join("")}
  `;
  if ([...filterEl.options].some((o) => o.value === prevFilter)) {
    filterEl.value = prevFilter;
  }
}

async function loadSpotifyLibrary(keepSelection = true) {
  const listScroll = state.pendingScroll ?? $("track-list").scrollTop;
  if (!keepSelection) {
    $("track-list").innerHTML = `<div class="empty-state">Cargando biblioteca de Spotify...</div>`;
  }
  try {
    const data = await api("/api/library");
    state.spotifyItems = data.items || [];
    state.spotifyFolders = data.folders || [];
    state.spotifyTotalTracks = data.total_tracks || state.spotifyItems.length;

    $("spotify-folders-datalist").innerHTML = state.spotifyFolders
      .map((f) => `<option value="${escapeHtml(f)}"></option>`)
      .join("");

    if (state.sourceMode === "spotify") {
      state.items = state.spotifyItems;
      state.folders = state.spotifyFolders;
      const validSpoti = new Set(state.items.map((i) => i.id));
      for (const sid of [...state.selectedIds]) {
        if (!validSpoti.has(sid)) state.selectedIds.delete(sid);
      }
      updateTopbarMeta();
      populateFolderFilter();
      renderTrackList();
      if (keepSelection) $("track-list").scrollTop = listScroll;

      const visible = getFilteredItems();
      const visibleIds = new Set(visible.map((i) => i.id));
      if (keepSelection && state.activeId && visibleIds.has(state.activeId)) {
        await selectTrack(state.activeId, false);
      } else if (visible.length > 0) {
        await selectTrack(visible[0].id, false);
      } else {
        state.activeId = null;
        $("editor-content").classList.add("hidden");
        $("editor-empty").classList.remove("hidden");
        updateDynamicBackdrop("");
      }
    }
  } catch (err) {
    $("track-list").innerHTML = `<div class="empty-state">Error al leer Spotify: ${escapeHtml(err.message)}</div>`;
    showToast(err.message, "error");
  }
}

async function switchSourceMode(mode) {
  if (state.sourceMode === mode) return;
  if (mode === "inbox" || !state._jumpingToSpotify) state.returnToInbox = null;
  updateBackToInboxButton();
  // Guardar la vista de la pestaña que se deja (canción abierta, scroll, búsqueda, filtro)
  state.viewByMode = state.viewByMode || {};
  state.viewByMode[state.sourceMode] = {
    activeId: state.activeId,
    scroll: $("track-list").scrollTop,
    search: $("inbox-search").value,
    filter: $("inbox-folder-filter").value,
    selected: [...state.selectedIds],
  };
  const saved = state.viewByMode[mode] || null;

  state.sourceMode = mode;
  state.selectedIds = new Set(saved ? saved.selected || [] : []);
  state.activeId = saved ? saved.activeId : null;
  $("inbox-search").value = saved ? saved.search : "";
  state.pendingFilter = saved ? saved.filter : "__all__";
  state.pendingScroll = saved ? saved.scroll : 0;
  closeSpotifyComparator();
  updateSourceModeChrome();

  if (mode === "spotify") {
    await loadSpotifyLibrary(Boolean(saved));
  } else {
    await loadInbox(Boolean(saved));
  }
  state.pendingFilter = null;
  state.pendingScroll = null;
}

async function loadInbox(keepSelection = true, preferId = null) {
  const listScroll = state.pendingScroll ?? $("track-list").scrollTop;
  if (state.sourceMode === "inbox" && !keepSelection) {
    $("track-list").innerHTML = `<div class="empty-state">Escaneando carpeta de iCloud...</div>`;
  }
  try {
    const data = await api("/api/inbox");
    state.inboxItems = data.items || [];
    for (const it of state.inboxItems) if (it.exported) state.exportedIds.add(it.id);
    state.archives = data.archives || [];
    state.inboxFolders = data.folders || [];
    state.spotifyFolders = data.spotify_folders || [];
    state.spotifyTotalTracks = data.spotify_total_tracks || 0;
    state.alreadyInSpotifyCount = data.already_in_spotify_count || 0;
    state.exactDuplicateBytes = data.exact_duplicate_bytes || 0;

    updateTopbarMeta();

    $("hide-existing-label").textContent = `Ocultar repetidas (${state.alreadyInSpotifyCount})`;
    const cleanBtn = $("btn-clean-dups");
    if (state.alreadyInSpotifyCount > 0) {
      cleanBtn.classList.remove("hidden");
      cleanBtn.textContent = `Limpiar (${state.alreadyInSpotifyCount})`;
    } else {
      cleanBtn.classList.add("hidden");
    }

    $("spotify-folders-datalist").innerHTML = state.spotifyFolders
      .map((f) => `<option value="${escapeHtml(f)}"></option>`)
      .join("");

    if (state.sourceMode !== "inbox") return;

    state.items = state.inboxItems;
    state.folders = state.inboxFolders;
    renderArchives();
    populateFolderFilter();

    const validIds = new Set(state.items.map((i) => i.id));
    for (const sid of [...state.selectedIds]) {
      if (!validIds.has(sid)) state.selectedIds.delete(sid);
    }

    renderTrackList();
    if (keepSelection) $("track-list").scrollTop = listScroll;

    const visibleItems = getFilteredItems();
    const visibleIds = new Set(visibleItems.map((i) => i.id));
    if (keepSelection && state.activeId && visibleIds.has(state.activeId)) {
      await selectTrack(state.activeId, false);
    } else if (preferId && visibleIds.has(preferId)) {
      await selectTrack(preferId, true);
    } else if (visibleItems.length > 0) {
      await selectTrack(visibleItems[0].id, false);
    } else if (state.items.length > 0) {
      await selectTrack(state.items[0].id, false);
    } else {
      state.activeId = null;
      $("editor-content").classList.add("hidden");
      $("editor-empty").classList.remove("hidden");
      updateDynamicBackdrop("");
    }
  } catch (err) {
    $("track-list").innerHTML = `<div class="empty-state">Error al escanear: ${escapeHtml(err.message)}</div>`;
    showToast(err.message, "error");
  }
}

// Minúsculas y sin tildes, para que "beyonce" encuentre "Beyoncé"
function foldText(s) {
  return String(s || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

// Prefijos opcionales del buscador para mirar un solo campo: "artista:kanye año:2021 era:donda"
const SEARCH_FIELD_ALIASES = {
  artista: "artist", artist: "artist", a: "artist",
  album: "album", "álbum": "album", al: "album",
  era: "era",
  "año": "year", ano: "year", anio: "year", year: "year", y: "year",
  titulo: "title", "título": "title", title: "title", t: "title",
  carpeta: "folder", folder: "folder",
  genero: "genre", "género": "genre", genre: "genre",
  version: "version", "versión": "version",
};

// Divide la búsqueda en términos: palabras sueltas, "frases entre comillas" y campo:valor
function parseSearchQuery(raw) {
  const terms = [];
  const re = /(?:(\S+?):)?(?:"([^"]*)"|(\S+))/g;
  let m;
  while ((m = re.exec(raw))) {
    const key = m[1] ? SEARCH_FIELD_ALIASES[foldText(m[1])] || SEARCH_FIELD_ALIASES[m[1].toLowerCase()] : null;
    let value = m[2] ?? m[3] ?? "";
    if (m[1] && !key) value = `${m[1]}:${value}`; // "algo:raro" sin campo conocido → texto normal
    value = foldText(value).trim();
    if (value) terms.push({ field: key, value });
  }
  return terms;
}

// Campos buscables de una canción: lo que se está editando + los tags que ya tiene el archivo
function searchFieldsOf(item) {
  const d = getDraft(item);
  const t = item.tags || {};
  const join = (...xs) => foldText(xs.filter(Boolean).join(" · "));
  const f = {
    title: join(d.title, t.title, item.stem),
    artist: join(d.artist, d.featured, d.album_artist, t.artist, t.album_artist),
    album: join(d.album, t.album),
    year: join(d.year, t.year),
    folder: join(item.subfolder, d.dest_folder),
    genre: join(d.genre, t.genre),
    version: join(d.version),
  };
  f.era = join(f.album, f.folder);
  f.all = join(item.filename, ...Object.values(f), d.comment);
  return f;
}

function getFilteredItems() {
  const terms = parseSearchQuery($("inbox-search").value.trim());
  const folder = $("inbox-folder-filter").value;
  const hideExisting = state.sourceMode === "inbox" && $("chk-hide-existing").checked;
  return state.items.filter((item) => {
    if (hideExisting && item.already_in_spotify) return false;
    if (folder === "__root__" && item.subfolder) return false;
    if (folder !== "__all__" && folder !== "__root__" && item.subfolder !== folder) return false;
    if (!terms.length) return true;
    const f = searchFieldsOf(item);
    // Todas las palabras tienen que aparecer (en cualquier campo, o en el indicado con campo:)
    return terms.every(({ field, value }) => (field ? f[field] : f.all).includes(value));
  });
}

/* ==================== ARCHIVOS ZIP EN INBOX ==================== */

function renderArchives() {
  const box = $("archives-box");
  if (!state.archives || !state.archives.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="archives-title">Comprimidos en Inbox (${state.archives.length})</div>
    ${state.archives
      .map((a) => {
        const metaParts = [formatSize(a.size_bytes)];
        if (a.likely_in_spotify) metaParts.push("parece ya en Spotify");
        if (a.cloud_only) metaParts.push("en la nube");
        const actionBtn = a.can_extract
          ? `<button class="btn btn-xs btn-secondary btn-unzip" data-id="${escapeHtml(a.id)}">Extraer</button>`
          : `<span class="badge">${escapeHtml(a.ext.toUpperCase())}</span>`;
        return `
          <div class="archive-row">
            <div class="archive-info">
              <div class="archive-name" title="${escapeHtml(a.filename)}">${escapeHtml(a.filename)}</div>
              <div class="archive-meta">${escapeHtml(metaParts.join(" · "))}</div>
            </div>
            <div class="batch-btns">
              ${actionBtn}
              <button class="btn btn-xs btn-danger-soft btn-trash-zip" data-id="${escapeHtml(a.id)}" title="Enviar este archivo comprimido a la Papelera">✕</button>
            </div>
          </div>
        `;
      })
      .join("")}
  `;

  box.querySelectorAll(".btn-trash-zip").forEach((btn) => {
    btn.addEventListener("click", () => trashTracks([btn.dataset.id]));
  });

  box.querySelectorAll(".btn-unzip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rel = btn.dataset.id;
      btn.disabled = true;
      btn.textContent = "...";
      try {
        const res = await api("/api/inbox/extract-zip", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rel }),
        });
        showToast(`Descomprimido en "${res.folder_name}" (${res.extracted_files} archivos).`);
        await loadInbox(true);
      } catch (err) {
        showToast(`Error al descomprimir: ${err.message}`, "error", 5000);
        btn.disabled = false;
        btn.textContent = "Extraer";
      }
    });
  });
}

/* ==================== LISTA INBOX ==================== */

function renderTrackList() {
  const listEl = $("track-list");
  const filtered = getFilteredItems();
  $("inbox-count").textContent = String(filtered.length);

  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-state">No hay archivos pendientes con estos filtros.</div>`;
    updateBatchBar();
    return;
  }

  listEl.innerHTML = filtered
    .map((item) => {
      const d = getDraft(item);
      const isActive = item.id === state.activeId;
      const isChecked = state.selectedIds.has(item.id);
      const isExported = state.exportedIds.has(item.id);

      const tg = item.tags || {};
      const titleLabel = d.title || item.filename;
      const subLabel = [d.artist || tg.artist, d.album || tg.album, d.year || tg.year, d.version ? `(${d.version})` : ""]
        .filter(Boolean)
        .join(" · ") || item.filename;

      const badges = [];
      if (item.needs_convert) {
        badges.push(`<span class="badge badge-convert">${escapeHtml(item.ext.toUpperCase())} → MP3</span>`);
      }
      if (item.subfolder) {
        badges.push(`<span class="badge badge-folder">${escapeHtml(item.subfolder)}</span>`);
      }
      if (item.duplicate_kind === "exact") {
        badges.push(`<span class="badge badge-done">Repetida</span>`);
      } else if (item.duplicate_kind === "name_only") {
        badges.push(`<span class="badge badge-convert">Otro tamaño</span>`);
      } else if (item.existing_variants && item.existing_variants.length) {
        badges.push(`<span class="badge badge-variant">${item.existing_variants.length} en Spotify</span>`);
      }
      if (isExported) {
        badges.push(`<span class="badge badge-done">Guardada</span>`);
        badges.push(
          `<button type="button" class="badge badge-action btn-move-saved" data-id="${escapeHtml(item.id)}" title="Ya está en Spotify: quitar el original del Inbox (va a la Papelera)">Mover del Inbox</button>`
        );
      }

      return `
        <div class="track-item ${isActive ? "active" : ""} ${isExported ? "exported" : ""}" data-id="${escapeHtml(item.id)}">
          <input type="checkbox" class="track-chk" data-id="${escapeHtml(item.id)}" ${isChecked ? "checked" : ""} />
          <div class="track-item-body">
            <div class="track-item-title">${escapeHtml(titleLabel)}</div>
            <div class="track-item-sub">${escapeHtml(subLabel)}</div>
            ${badges.length ? `<div class="track-badges">${badges.join("")}</div>` : ""}
          </div>
        </div>
      `;
    })
    .join("");

  // Atajos estilo Explorador de Windows:
  //   clic = abrir · Ctrl+clic = marcar/desmarcar · Shift+clic = marcar el tramo desde el último pulsado
  const syncChecks = () => {
    listEl.querySelectorAll(".track-chk").forEach((c) => {
      c.checked = state.selectedIds.has(c.dataset.id);
    });
    updateBatchBar();
  };
  const selectRange = (toId, checked) => {
    const ids = filtered.map((it) => it.id);
    const from = ids.indexOf(state.selAnchor ?? state.activeId);
    const to = ids.indexOf(toId);
    if (from < 0 || to < 0) return false;
    const [a, b] = from < to ? [from, to] : [to, from];
    for (let i = a; i <= b; i++) {
      if (checked) state.selectedIds.add(ids[i]);
      else state.selectedIds.delete(ids[i]);
    }
    return true;
  };

  listEl.querySelectorAll(".track-item").forEach((row) => {
    // Evitar que Shift+clic seleccione texto de la lista
    row.addEventListener("mousedown", (e) => {
      if (e.shiftKey) e.preventDefault();
    });
    row.addEventListener("click", (e) => {
      if (e.target.classList.contains("track-chk")) return;
      if (e.target.classList.contains("btn-move-saved")) return;
      const id = row.dataset.id;
      if (e.shiftKey) {
        if (!selectRange(id, true)) state.selectedIds.add(id);
        syncChecks();
        return;
      }
      if (e.ctrlKey || e.metaKey) {
        if (state.selectedIds.has(id)) state.selectedIds.delete(id);
        else state.selectedIds.add(id);
        state.selAnchor = id;
        syncChecks();
        return;
      }
      state.selAnchor = id;
      selectTrack(id, true);
    });
  });

  listEl.querySelectorAll(".track-chk").forEach((chk) => {
    chk.addEventListener("click", (e) => {
      const id = chk.dataset.id;
      if (e.shiftKey && selectRange(id, chk.checked)) {
        syncChecks();
      } else {
        if (chk.checked) state.selectedIds.add(id);
        else state.selectedIds.delete(id);
        updateBatchBar();
      }
      state.selAnchor = id;
    });
  });

  listEl.querySelectorAll(".btn-move-saved").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      moveSavedOutOfInbox(btn.dataset.id, btn);
    });
  });

  updateBatchBar();
}

// Tras editar o restaurar un audio: olvidar la onda en caché y recargar el reproductor y la lista
async function onAudioEdited(rel) {
  for (const key of [..._peaksCache.keys()]) {
    if (key.includes(`rel=${encodeURIComponent(rel)}&`)) _peaksCache.delete(key);
  }
  await loadInbox(true, rel);
  if (state.sourceMode === "inbox" && state.activeId === rel) {
    const player = $("audio-player");
    player.pause();
    player.src = `/api/audio/stream?rel=${encodeURIComponent(rel)}&v=${Date.now()}`;
    player.dataset.rel = `inbox:${rel}`;
  }
}

async function moveSavedOutOfInbox(id, btn) {
  if (btn) btn.disabled = true;
  if (state.activeId === id) releaseMainAudio();
  // Si es la canción abierta, pasar a la siguiente de la lista
  let nextId = null;
  if (state.activeId === id) {
    const ids = state.items.map((x) => x.id);
    const i = ids.indexOf(id);
    nextId = ids[i + 1] || ids[i - 1] || null;
  }
  try {
    const res = await api("/api/inbox/move-saved", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rels: [id] }),
    });
    if (res.moved && res.moved.length) {
      state.exportedIds.delete(id);
      state.selectedIds.delete(id);
      showToast("Quitada del Inbox (está en la Papelera por si acaso).");
      await loadInbox(true, state.activeId === id ? nextId : state.activeId);
    } else {
      showToast("No se movió: la copia guardada en Spotify ya no existe. Vuelve a guardarla.", "warn", 5000);
      if (btn) btn.disabled = false;
    }
  } catch (err) {
    showToast(`No se pudo mover: ${err.message}`, "error", 5000);
    if (btn) btn.disabled = false;
  } finally {
    restoreMainAudio();
  }
}

function updateBatchBar() {
  const n = state.selectedIds.size;
  $("selected-count").textContent = `${n} selec.`;
  $("btn-clear-selection").classList.toggle("hidden", n === 0);
  $("btn-batch-export").disabled = n === 0;
  $("btn-batch-trash").disabled = n === 0;
  $("btn-batch-export").textContent = n > 0 ? `Guardar (${n})` : "Guardar selec.";
  $("btn-batch-trash").textContent = n > 0 ? `Borrar (${n})` : "Borrar";
  $("btn-batch-edit").disabled = n === 0;
  $("btn-batch-edit").textContent = n > 0 ? `Editar (${n})` : "Editar";
  const toInbox = $("btn-batch-to-inbox");
  toInbox.classList.toggle("hidden", state.sourceMode !== "spotify");
  toInbox.disabled = n === 0;
  toInbox.textContent = n > 0 ? `→ Inbox (${n})` : "→ Inbox";
  const undoN =
    state.sourceMode === "spotify" ? 0 : [...state.selectedIds].filter((id) => state.exportedIds.has(id)).length;
  $("btn-batch-undo").classList.toggle("hidden", undoN === 0);
  $("btn-batch-undo").textContent = `Deshacer (${undoN})`;

  const filtered = getFilteredItems();
  const allChecked = filtered.length > 0 && filtered.every((it) => state.selectedIds.has(it.id));
  $("chk-select-all").checked = allChecked;
}

/* ==================== COMPARADOR A/B CON SPOTIFY ==================== */

function closeSpotifyComparator() {
  const sp = $("spotify-audio-player");
  sp.pause();
  sp.removeAttribute("src");
  sp.load();
  state.activeSpotifyRel = null;
  state.activeSpotifyInfo = null;
  state.activeAudioSim = null;
  $("ab-spotify-player-wrap").classList.add("hidden");
  $("ab-audio-verdict").className = "ab-audio-verdict hidden";
  document.querySelectorAll(".variant-btn").forEach((b) => b.classList.remove("playing"));
}

async function playSpotifyVariant(variant) {
  const sp = $("spotify-audio-player");
  const inboxPlayer = $("audio-player");

  // Si ya está sonando esta misma versión, alterna pausa/play
  if (state.activeSpotifyRel === variant.rel_path && !$("ab-spotify-player-wrap").classList.contains("hidden")) {
    if (sp.paused) {
      inboxPlayer.pause();
      sp.play().catch(() => {});
    } else {
      sp.pause();
    }
    return;
  }

  inboxPlayer.pause();
  state.activeSpotifyRel = variant.rel_path;
  $("ab-quality").textContent = "";
  $("btn-replace-ab").classList.remove("ab-recommended");
  $("btn-discard-inbox-ab").classList.remove("ab-recommended");

  $("ab-spotify-player-wrap").classList.remove("hidden");
  $("ab-spotify-name").textContent = `${variant.name} (${variant.folder})`;
  $("ab-spotify-specs").textContent = variant.size_bytes ? formatSize(variant.size_bytes) : "";

  document.querySelectorAll(".variant-btn").forEach((btn) => {
    btn.classList.toggle("playing", btn.dataset.rel === variant.rel_path);
  });

  sp.src = `/api/spotify/stream?rel=${encodeURIComponent(variant.rel_path)}`;
  sp.play().catch(() => {});

  // Cargar duración y bitrate reales de la versión en Spotify
  try {
    const verdictEl = $("ab-audio-verdict");
    verdictEl.className = "ab-audio-verdict unknown";
    verdictEl.textContent = "Comparando audio…";
    const activeForCmp = getActiveItem();
    const cmpPromise =
      state.sourceMode === "inbox" && activeForCmp
        ? api(
            `/api/fingerprint/compare?rel=${encodeURIComponent(activeForCmp.id)}&spotify_rel=${encodeURIComponent(variant.rel_path)}`
          ).catch(() => null)
        : Promise.resolve(null);
    const [info, cmp] = await Promise.all([
      api(`/api/spotify/info?rel=${encodeURIComponent(variant.rel_path)}`),
      cmpPromise,
    ]);
    if (state.activeSpotifyRel !== variant.rel_path) return;
    state.activeSpotifyInfo = info;

    // Veredicto de audio (huella acústica) en la esquina del recuadro morado
    const sim = cmp && typeof cmp.sim === "number" ? cmp.sim : null;
    if (!cmp || !cmp.available) {
      verdictEl.className = "ab-audio-verdict hidden";
    } else if (sim === null) {
      verdictEl.className = "ab-audio-verdict unknown";
      verdictEl.textContent = "Audio: sin huella";
    } else {
      const pct = Math.round(sim * 100);
      if (sim >= 0.8) {
        verdictEl.className = "ab-audio-verdict same";
        verdictEl.textContent = `Misma grabación · ${pct}%`;
      } else if (sim >= 0.35) {
        verdictEl.className = "ab-audio-verdict similar";
        verdictEl.textContent = `Otra versión o mezcla · ${pct}%`;
      } else {
        verdictEl.className = "ab-audio-verdict different";
        verdictEl.textContent = `Audio distinto · ${pct}%`;
      }
    }
    const sameRecording = sim !== null && sim >= 0.8;
    state.activeAudioSim = sim;
    const otherVersion = sim !== null && sim < 0.8;

    const parts = [];
    if (info.duration) parts.push(formatDuration(info.duration));
    if (info.bitrate) parts.push(`${Math.round(info.bitrate / 1000)} kbps`);
    if (info.size_bytes) parts.push(formatSize(info.size_bytes));
    $("ab-spotify-specs").textContent = parts.join(" · ");

    if (state.activeSpotifyRel !== variant.rel_path) return;
    const item = getActiveItem();
    const q = $("ab-quality");
    if (!item) return;
    const spExt = (variant.rel_path.split(".").pop() || "").toLowerCase();
    const inExt = String(item.ext || "").replace(/^\./, "").toLowerCase();
    const inScore = qualityScore(inExt, item.bitrate);
    const spScore = qualityScore(spExt, info.bitrate);
    if (!inScore || !spScore) {
      q.textContent = "No se puede comparar la calidad";
      return;
    }
    const inLabel = qualityLabel(inExt, item.bitrate);
    const spLabel = qualityLabel(spExt, info.bitrate);
    const ratio = inScore / spScore;
    const convNote = item.needs_convert ? " · al reemplazar se convertirá a MP3 320 kbps" : "";
    const spotiAlready320 = spExt === "mp3" && (Number(info.bitrate) || 0) >= 315000;
    if (otherVersion) {
      // No es la misma grabación: ni borrar ni reemplazar por defecto, son canciones/versiones distintas
      q.textContent = `Ojo: no es la misma grabación, guárdala aparte si la quieres (${inLabel} vs ${spLabel})`;
    } else if (ratio > 1.15 && item.needs_convert && spotiAlready320) {
      // Sin pérdida -> MP3 320 da prácticamente lo mismo que ya hay: no recomendar reemplazar
      q.textContent = `Similar en la práctica (${inLabel} vs ${spLabel})${convNote}, igual que la de Spotify`;
      if (sameRecording) $("btn-discard-inbox-ab").classList.add("ab-recommended");
    } else if (ratio > 1.15) {
      q.textContent = `La del Inbox es mejor (${inLabel} vs ${spLabel})${convNote}`;
      $("btn-replace-ab").classList.add("ab-recommended");
    } else if (ratio < 0.87) {
      q.textContent = `La de Spotify ya es mejor (${spLabel} vs ${inLabel})`;
      $("btn-discard-inbox-ab").classList.add("ab-recommended");
    } else {
      q.textContent = `Calidad similar (${inLabel} vs ${spLabel})${convNote}`;
      // Idéntica y misma calidad: sobra la del Inbox
      if (sameRecording) $("btn-discard-inbox-ab").classList.add("ab-recommended");
    }
  } catch (_) {}
}

const LOSSLESS_EXTS = ["flac", "wav", "aiff", "aif"];
const EFFICIENT_EXTS = ["m4a", "aac", "opus", "ogg", "webm"];

function qualityScore(ext, bitrateBps) {
  if (LOSSLESS_EXTS.includes(ext)) return 10000;
  const kbps = (Number(bitrateBps) || 0) / 1000;
  if (!kbps) return 0;
  return EFFICIENT_EXTS.includes(ext) ? kbps * 1.3 : kbps;
}

function qualityLabel(ext, bitrateBps) {
  if (LOSSLESS_EXTS.includes(ext)) return ext.toUpperCase();
  return `${ext.toUpperCase()} ${Math.round((Number(bitrateBps) || 0) / 1000)} kbps`;
}

/* Rellena los campos VACÍOS del borrador con los tags de la versión de Spotify que suena.
   withLocation=true además copia su ubicación (raíz/carpeta) para que el reemplazo quede en el mismo sitio. */
const FILL_FIELDS = ["title", "artist", "featured", "album", "album_artist", "year", "track_number", "version", "genre", "comment"];

const FILL_LABELS = {
  title: "Título", artist: "Artista", featured: "Featuring", album: "Álbum", album_artist: "Artista del álbum",
  year: "Año", track_number: "Pista", version: "Versión", genre: "Género", comment: "Notas",
};

function _looseKey(v) {
  return String(v ?? "")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "");
}

/* Reglas por campo:
   - vacío → copiar el de Spotify
   - mismo texto con otro formato (mayúsculas, tildes, signos) → formato de Spotify
   - distinto y NO editado por el usuario (igual a lo sacado del nombre de archivo) y misma grabación → Spotify
   - distinto y editado por el usuario → se respeta y se informa */
function fillDraftFromSpotify(item, withLocation = false) {
  const res = { filled: 0, fixed: 0, replaced: 0, kept: [] };
  const info = state.activeSpotifyInfo;
  if (!item || !info || !info.suggested) return res;
  syncFormToDraft();
  const d = getDraft(item);
  const sug = info.suggested;
  const auto = item.suggested || {};
  const sameRecording = typeof state.activeAudioSim === "number" && state.activeAudioSim >= 0.8;
  for (const k of FILL_FIELDS) {
    const cur = String(d[k] ?? "").trim();
    const val = String(sug[k] ?? "").trim();
    if (!val || cur === val) continue;
    if (!cur) {
      d[k] = val;
      res.filled++;
    } else if (_looseKey(cur) === _looseKey(val)) {
      d[k] = val;
      res.fixed++;
    } else {
      const autoVal = String((k === "title" ? auto.title || item.stem : auto[k]) ?? "").trim();
      const userEdited = cur !== autoVal;
      if (sameRecording && !userEdited) {
        d[k] = val;
        res.replaced++;
      } else if (userEdited) {
        res.kept.push(FILL_LABELS[k] || k);
      }
    }
  }
  if (withLocation) {
    d.dest_mode = info.folder ? "album" : "root";
    d.dest_folder = info.folder || "";
  }
  selectTrack(item.id, false); // repinta el editor con los datos nuevos
  return res;
}

function describeFill(r) {
  const parts = [];
  if (r.filled) parts.push(`${r.filled} vacío(s) completados`);
  if (r.fixed) parts.push(`${r.fixed} corregido(s) de formato`);
  if (r.replaced) parts.push(`${r.replaced} sustituido(s) por los de Spotify`);
  let txt = parts.join(", ");
  if (r.kept.length) txt += `${txt ? ". " : ""}Se mantienen tus cambios en: ${r.kept.join(", ")}`;
  return txt;
}

async function replaceWithInbox() {
  const item = getActiveItem();
  const rel = state.activeSpotifyRel;
  if (!item || !rel) return;
  // Completar lo que falte con los tags de la versión antigua y dejarla en su misma carpeta
  const fill = fillDraftFromSpotify(item, true);
  const fillTxt = describeFill(fill);
  await new Promise((r) => setTimeout(r, 0));
  syncFormToDraft();
  const destPath = $("preview-path").textContent;
  const ok = confirm(
    `¿Reemplazar la versión de Spotify?\n\nSe guardará la del Inbox en:\n${destPath}${
      fillTxt ? `\n(Datos de la versión de Spotify: ${fillTxt})` : ""
    }${
      item.needs_convert
        ? `\n(${String(item.ext || "").replace(/^\./, "").toUpperCase()} → se convertirá a MP3 320 kbps para Spotify)`
        : ""
    }\n\nY se enviarán a la Papelera de reciclaje:\n• ${rel} (versión antigua en Spotify)\n• ${item.id} (archivo del Inbox)`
  );
  if (!ok) return;

  const filtered = getFilteredItems();
  const curIdx = filtered.findIndex((x) => x.id === item.id);
  const nextItem = curIdx >= 0 && curIdx + 1 < filtered.length ? filtered[curIdx + 1] : null;

  const player = $("audio-player");
  player.pause();
  player.removeAttribute("src");
  player.load();
  closeSpotifyComparator();

  try {
    const res = await api("/api/replace", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...buildExportPayload(item), replace_rel: rel, trash_inbox: true }),
    });
    showToast(`Reemplazada: ${res.output_name}` + (res.converted ? " (convertida a MP3 320k)" : ""));
    if (res.inbox_trashed === false) {
      showToast("No se pudo enviar el archivo del Inbox a la Papelera.", "error", 5000);
    }
    // Mantiene la canción que el usuario haya abierto mientras tanto; si sigue en la reemplazada, pasa a la siguiente
    await loadInbox(true, nextItem ? nextItem.id : null);
  } catch (err) {
    showToast(err.message, "error", 5000);
  }
}

/* Salto Inbox -> versión en Spotify para editarla, con vuelta atrás */
function updateBackToInboxButton() {
  $("btn-back-inbox").classList.toggle("hidden", !(state.sourceMode === "spotify" && state.returnToInbox));
}

async function editActiveSpotifyVariant() {
  const rel = state.activeSpotifyRel;
  if (!rel) return;
  const inboxId = state.sourceMode === "inbox" ? state.activeId : null;
  state._jumpingToSpotify = true;
  try {
    await switchSourceMode("spotify");
  } finally {
    state._jumpingToSpotify = false;
  }
  state.returnToInbox = inboxId;
  if (!state.items.some((it) => it.id === rel)) {
    showToast("No encuentro esa versión en la biblioteca de Spotify (¿se movió o borró?)", "error");
  } else {
    $("inbox-search").value = "";
    $("inbox-folder-filter").value = "__all__";
    renderTrackList();
    await selectTrack(rel, true);
    document.querySelector(`.track-item[data-id="${CSS.escape(rel)}"]`)?.scrollIntoView({ block: "center" });
  }
  updateBackToInboxButton();
}

async function backToInbox() {
  const target = state.returnToInbox;
  await switchSourceMode("inbox");
  if (target && state.items.some((it) => it.id === target)) {
    await selectTrack(target, true);
    document.querySelector(`.track-item[data-id="${CSS.escape(target)}"]`)?.scrollIntoView({ block: "center" });
  }
}

function renderVariants(variants) {
  const banner = $("variants-banner");
  const list = $("variants-list");
  if (!variants || !variants.length) {
    banner.classList.add("hidden");
    list.innerHTML = "";
    closeSpotifyComparator();
    return;
  }

  const sp = $("spotify-audio-player");
  banner.classList.remove("hidden");
  list.innerHTML = variants
    .map((v, idx) => {
      const sz = v.size_bytes ? ` · ${formatSize(v.size_bytes)}` : "";
      const isPlaying = state.activeSpotifyRel === v.rel_path && !sp.paused;
      const iconHtml = isPlaying
        ? `<span class="eq-bars"><i></i><i></i><i></i></span>`
        : `<span>▶</span>`;
      const reasonsHtml =
        v.reasons && v.reasons.length
          ? `<small class="variant-reasons">${escapeHtml(v.reasons.join(" · "))}</small>`
          : "";
      return `
        <button type="button" class="variant-btn ${isPlaying ? "playing" : ""}" data-idx="${idx}" data-rel="${escapeHtml(v.rel_path)}" title="Haz clic para escuchar y comparar esta versión de Spotify">
          ${iconHtml}
          <span>${escapeHtml(v.name)}</span>
          <small>${escapeHtml(v.folder)}${escapeHtml(sz)}</small>
          ${reasonsHtml}
        </button>
      `;
    })
    .join("");

  list.querySelectorAll(".variant-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const chosen = variants[Number(btn.dataset.idx)];
      if (chosen) playSpotifyVariant(chosen);
    });
  });
}

/* ==================== SELECCIÓN Y EDITOR ==================== */

async function selectTrack(id, loadAudio = true) {
  const item = state.items.find((it) => it.id === id);
  if (!item) return;

  const changedTrack = state.activeId !== id;
  state.activeId = id;

  // En modo Biblioteca Spotify cargamos tags/duración/cover embebido bajo demanda al abrir la canción
  if (state.sourceMode === "spotify" && !item._infoLoaded) {
    try {
      const info = await api(`/api/spotify/info?rel=${encodeURIComponent(item.id)}`);
      item.duration = info.duration || 0;
      item.bitrate = info.bitrate || 0;
      item.has_embedded_cover = Boolean(info.has_cover);
      item.suggested = info.suggested || {};
      item._infoLoaded = true;
      delete state.drafts[draftKey(item.id)];
    } catch (_) {}
  }

  const d = getDraft(item);
  updateUndoButton();

  $("editor-empty").classList.add("hidden");
  const edEl = $("editor-content");
  edEl.classList.remove("hidden");

  if (changedTrack) {
    closeSpotifyComparator();
    edEl.classList.remove("animate-enter");
    void edEl.offsetWidth;
    edEl.classList.add("animate-enter");
  }

  $("ed-filename").textContent = item.subfolder ? `${item.subfolder}\\${item.filename}` : item.filename;
  const metaBadges = [
    `<span class="badge">${escapeHtml(item.ext.toUpperCase())}</span>`,
    `<span class="badge">${formatSize(item.size_bytes)}</span>`,
  ];
  if (item.duration) metaBadges.push(`<span class="badge">${formatDuration(item.duration)}</span>`);
  if (item.bitrate) metaBadges.push(`<span class="badge">${Math.round(item.bitrate / 1000)} kbps</span>`);
  $("ed-file-badges").innerHTML = metaBadges.join("");

  $("cloud-banner").classList.toggle("hidden", state.sourceMode === "spotify" || !item.cloud_only);

  const player = $("audio-player");
  const streamUrl =
    state.sourceMode === "spotify"
      ? `/api/spotify/stream?rel=${encodeURIComponent(item.id)}`
      : `/api/audio/stream?rel=${encodeURIComponent(item.id)}`;
  const playerKey = `${state.sourceMode}:${item.id}`;
  if (loadAudio || player.dataset.rel !== playerKey) {
    player.pause();
    player.src = streamUrl;
    player.dataset.rel = playerKey;
  }

  $("quick-parse-input").value = "";
  $("f-title").value = d.title;
  $("f-version").value = d.version;
  $("f-artist").value = d.artist;
  $("f-featured").value = d.featured;
  $("f-album").value = d.album;
  $("f-album-artist").value = d.album_artist;
  $("f-year").value = d.year;
  $("f-track").value = d.track_number;
  $("f-genre").value = d.genre;
  $("f-comment").value = d.comment;
  $("f-dest-folder").value = d.dest_folder || d.album || "";
  $("f-include-track").checked = Boolean(d.include_track_in_filename);
  $("f-move-file").checked = d.file_action === "move";

  const eraQuery = [d.artist, d.album].filter(Boolean).join(" ") || d.album || d.title;
  $("cover-search-input").value = eraQuery;

  setDestModeUI(d.dest_mode);
  syncVersionChips(d.version);
  renderCoverPreview(item, d);
  renderVariants(state.sourceMode === "spotify" ? [] : (item.existing_variants || []));
  // Siempre refinar: usa el título/artista del editor y añade la coincidencia por huella acústica
  if (state.sourceMode === "inbox") scheduleVariantCheck();
  updateLivePreview();

  document.querySelectorAll(".track-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.id === id);
  });
}

function setDestModeUI(mode) {
  document.querySelectorAll("#dest-mode-group .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === mode);
  });
  $("dest-folder-wrap").classList.toggle("hidden", mode !== "album");
}

function syncVersionChips(versionValue) {
  const cur = (versionValue || "").trim().toLowerCase();
  document.querySelectorAll("#version-chips .chip").forEach((chip) => {
    const v = (chip.dataset.ver || "").toLowerCase();
    chip.classList.toggle("active", Boolean(v) && cur === v);
  });
}

function renderCoverPreview(item, d) {
  const img = $("cover-preview");
  const placeholder = $("cover-placeholder");

  let src = "";
  if (d.cover_data_url) {
    src = d.cover_data_url;
  } else if (d.cover_id) {
    src = `/api/covers/saved/${encodeURIComponent(d.cover_id)}`;
  } else if (d.keep_embedded_cover && item.has_embedded_cover) {
    src =
      state.sourceMode === "spotify"
        ? `/api/spotify/cover?rel=${encodeURIComponent(item.id)}`
        : `/api/audio/cover?rel=${encodeURIComponent(item.id)}`;
  }

  if (src) {
    const isNewSrc = img.getAttribute("src") !== src;
    img.onload = () => {
      extractAccentFromImg(img);
    };
    img.onerror = () => {
      updateDynamicBackdrop("");
    };
    img.src = src;
    img.classList.remove("hidden");
    placeholder.classList.add("hidden");
    if (isNewSrc) {
      img.classList.remove("pop-in");
      void img.offsetWidth;
      img.classList.add("pop-in");
    }
    updateDynamicBackdrop(src);
    if (img.complete && img.naturalWidth > 0) {
      extractAccentFromImg(img);
    }
  } else {
    img.onload = null;
    img.removeAttribute("src");
    img.classList.add("hidden");
    placeholder.classList.remove("hidden");
    updateDynamicBackdrop("");
  }
}

function scheduleVariantCheck() {
  if (state.sourceMode === "spotify") return;
  clearTimeout(state.variantTimer);
  state.variantTimer = setTimeout(async () => {
    const item = getActiveItem();
    if (!item) return;
    const d = getDraft(item);
    const rawStem = (item.filename || "").replace(/\.[^.]+$/, "");
    // Sin título aún se puede buscar por artistas del nombre de archivo y por duración
    if ((!d.title || d.title.trim().length < 2) && !rawStem && !item.duration) {
      renderVariants([]);
      return;
    }
    try {
      const data = await api(
        `/api/variants?title=${encodeURIComponent(d.title)}&artist=${encodeURIComponent(d.artist)}` +
          `&raw=${encodeURIComponent(rawStem)}&duration=${encodeURIComponent(item.duration || 0)}` +
          `&rel=${encodeURIComponent(item.id)}`
      );
      item.existing_variants = data.variants || [];
      if (item.id === state.activeId) renderVariants(item.existing_variants);
    } catch (_) {}
  }, 260);
}

function syncFormToDraft() {
  const item = getActiveItem();
  if (!item) return;
  const d = getDraft(item);

  const prevAlbum = d.album;
  d.title = $("f-title").value;
  d.version = $("f-version").value;
  d.artist = $("f-artist").value;
  d.featured = $("f-featured").value;
  d.album = $("f-album").value;
  d.album_artist = $("f-album-artist").value;
  d.year = $("f-year").value;
  d.track_number = $("f-track").value;
  d.genre = $("f-genre").value;
  d.comment = $("f-comment").value;
  d.dest_folder = $("f-dest-folder").value;
  d.include_track_in_filename = $("f-include-track").checked;
  d.file_action = $("f-move-file").checked ? "move" : "copy";

  if (d.album !== prevAlbum && (!d.dest_folder || d.dest_folder === prevAlbum)) {
    d.dest_folder = d.album;
    $("f-dest-folder").value = d.dest_folder;
  }

  syncVersionChips(d.version);
  updateLivePreview();
}

function formatDisplayTitleClient(title, featured, version) {
  let out = (title || "").trim();
  const feat = (featured || "").trim();
  const ver = (version || "").trim();
  const fmt = state.config.version_format || "parens";

  if (feat && !/feat\.|ft\./i.test(out)) {
    out = `${out} (feat. ${feat})`;
  }
  if (ver && fmt !== "filename_only") {
    out = fmt === "brackets" ? `${out} [${ver}]` : `${out} (${ver})`;
  }
  return out || "(Sin título)";
}

function sanitizeClientFilename(name) {
  return name.replace(/[<>:"/\\|?*]/g, "").replace(/\s{2,}/g, " ").trim() || "Sin titulo";
}

function updateLivePreview() {
  const item = getActiveItem();
  if (!item) return;
  const d = getDraft(item);

  const displayTitle = formatDisplayTitleClient(d.title || item.filename, d.featured, d.version);
  $("hero-title").textContent = displayTitle;
  $("preview-title").textContent = displayTitle;

  const fmt = state.config.version_format || "parens";
  let fileTitle = (d.title || item.filename).trim();
  if (d.featured.trim() && !/feat\.|ft\./i.test(fileTitle)) {
    fileTitle += ` (feat. ${d.featured.trim()})`;
  }
  if (d.version.trim()) {
    fileTitle += fmt === "brackets" ? ` [${d.version.trim()}]` : ` (${d.version.trim()})`;
  }

  let base = d.artist.trim() ? `${d.artist.trim()} - ${fileTitle}` : fileTitle;
  if (d.include_track_in_filename && /^\d+$/.test(d.track_number.trim())) {
    base = `${String(parseInt(d.track_number.trim(), 10)).padStart(2, "0")} ${base}`;
  }

  const ext = item.ext.toLowerCase();
  const keepM4a = state.config.keep_m4a !== false;
  const convertNonMp3 = state.config.convert_non_mp3 !== false;
  let outExt = ext;
  let willConvert = false;
  if (ext === ".mp3") {
    outExt = ".mp3";
  } else if (ext === ".m4a" && keepM4a) {
    outExt = ".m4a";
  } else if (convertNonMp3) {
    outExt = ".mp3";
    willConvert = true;
  }

  const spotifyRoot = (state.config.spotify_dir || "Spotify Local Files").replace(/[\\\/]+$/, "");
  const folder = d.dest_mode === "album" ? sanitizeClientFilename(d.dest_folder || d.album || "") : "";
  const fullPath = folder
    ? `${spotifyRoot}\\${folder}\\${sanitizeClientFilename(base)}${outExt}`
    : `${spotifyRoot}\\${sanitizeClientFilename(base)}${outExt}`;

  $("preview-path").textContent = fullPath;

  const modeEl = $("preview-audio-mode");
  if (willConvert) {
    modeEl.textContent = `${ext.toUpperCase()} → MP3 320k`;
    modeEl.className = "preview-audio-mode convert";
  } else {
    modeEl.textContent = "Sin recodificar";
    modeEl.className = "preview-audio-mode";
  }
}

/* ==================== PARSER RÁPIDO ==================== */

async function runQuickParse(rawText, folderHint = "") {
  const item = getActiveItem();
  if (!item || !rawText.trim()) return;
  try {
    const res = await api("/api/parse", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        text: rawText,
        folder_hint: folderHint,
        use_ai: $("toggle-ai").checked,
      }),
    });

    const d = getDraft(item);
    if (res.title) d.title = res.title;
    if (res.artist) d.artist = res.artist;
    if (res.featured !== undefined) d.featured = res.featured;
    if (res.album) {
      d.album = res.album;
      d.dest_folder = res.album;
      d.dest_mode = "album";
    }
    if (res.album_artist) d.album_artist = res.album_artist;
    if (res.year) d.year = res.year;
    if (res.track_number) d.track_number = res.track_number;
    if (res.version !== undefined) d.version = res.version;

    selectTrack(item.id, false);
    scheduleVariantCheck();
    renderTrackList();

    if (res.ai_message) showToast(res.ai_message, "warn", 4500);
    else showToast("Metadatos ordenados.");
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== CARÁTULAS ==================== */

async function handleCoverFile(file) {
  const item = getActiveItem();
  if (!item || !file) return;
  const form = new FormData();
  form.append("file", file);
  try {
    const res = await api("/api/covers/upload", { method: "POST", body: form });
    const d = getDraft(item);
    d.cover_data_url = res.data_url;
    d.cover_id = "";
    d.keep_embedded_cover = false;
    renderCoverPreview(item, d);
    showToast("Carátula aplicada (1:1 para Spotify).");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function handleClipboardPaste(e) {
  const items = e.clipboardData?.items || [];
  for (const ci of items) {
    if (ci.type.startsWith("image/")) {
      const file = ci.getAsFile();
      if (file) {
        e.preventDefault();
        await handleCoverFile(file);
        return;
      }
    }
  }
}

async function pasteFromClipboardButton() {
  if (!navigator.clipboard || !navigator.clipboard.read) {
    showToast("Pulsa Ctrl+V directamente en la ventana para pegar la imagen.", "warn");
    return;
  }
  try {
    const clipItems = await navigator.clipboard.read();
    for (const ci of clipItems) {
      const imgType = ci.types.find((t) => t.startsWith("image/"));
      if (imgType) {
        const blob = await ci.getType(imgType);
        await handleCoverFile(new File([blob], "clipboard.png", { type: imgType }));
        return;
      }
    }
    showToast("No hay ninguna imagen en el portapapeles.", "warn");
  } catch (_) {
    showToast("Pulsa Ctrl+V directamente en la ventana para pegar la imagen.", "warn");
  }
}

async function searchEraCovers() {
  const query = $("cover-search-input").value.trim();
  if (!query) {
    showToast("Escribe el nombre de la era o álbum (ej: Yandhi).", "warn");
    return;
  }
  const container = $("cover-results");
  container.innerHTML = `<div class="mini-empty">Buscando portadas de "${escapeHtml(query)}"...</div>`;

  try {
    const data = await api("/api/covers/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query, limit: 40 }),
    });
    const results = data.results || [];
    if (!results.length) {
      container.innerHTML = `<div class="mini-empty">Sin resultados. Prueba otro término o pega con Ctrl+V.</div>`;
      return;
    }

    container.innerHTML = results
      .map(
        (r, idx) => `
          <div class="cover-thumb" data-idx="${idx}" title="${escapeHtml(r.title)}"
               style="--rot:${(Math.random() * 5 - 2.5).toFixed(2)}deg;--dx:${(Math.random() * 6 - 3).toFixed(1)}px">
            <div class="cover-card">
              <img src="${escapeHtml(r.thumbnail)}" loading="lazy" alt="${escapeHtml(r.title)}" />
              <span class="cover-thumb-tag">${escapeHtml(r.source)}</span>
            </div>
          </div>
        `
      )
      .join("");

    container.querySelectorAll(".cover-thumb").forEach((el) => {
      el.addEventListener("click", async () => {
        const chosen = results[Number(el.dataset.idx)];
        const item = getActiveItem();
        if (!item || !chosen) return;
        showToast("Aplicando carátula...");
        try {
          const fetched = await api("/api/covers/fetch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url: chosen.url }),
          });
          const d = getDraft(item);
          d.cover_data_url = fetched.data_url;
          d.cover_id = "";
          d.keep_embedded_cover = false;
          renderCoverPreview(item, d);
          showToast("Carátula aplicada.");
        } catch (err) {
          showToast(`No se pudo cargar esa imagen, prueba otra.`, "error");
        }
      });
    });
  } catch (err) {
    container.innerHTML = `<div class="mini-empty">Error: ${escapeHtml(err.message)}</div>`;
  }
}

/* ==================== PRESETS DE ERAS ==================== */

function renderPresets() {
  $("presets-count-badge").textContent = String(state.presets.length);
  const container = $("presets-list");
  if (!state.presets.length) {
    container.innerHTML = `<div class="mini-empty">Guarda una Era (artista, álbum, año, carpeta y cover) para aplicarla en 1 clic o en lote.</div>`;
    return;
  }

  container.innerHTML = state.presets
    .map((p) => {
      const thumb = p.cover_id
        ? `<img class="preset-thumb" src="/api/covers/saved/${encodeURIComponent(p.cover_id)}" alt="" />`
        : `<div class="preset-thumb"></div>`;
      const sub = [p.artist, p.year, p.dest_mode === "album" ? p.dest_folder || p.album : "Raíz"]
        .filter(Boolean)
        .join(" · ");
      return `
        <div class="preset-card" data-id="${escapeHtml(p.id)}">
          ${thumb}
          <div class="preset-info" title="Clic para aplicar a la canción actual">
            <div class="preset-name">${escapeHtml(p.name)}</div>
            <div class="preset-sub">${escapeHtml(sub)}</div>
          </div>
          <div class="preset-actions">
            <button class="btn btn-xs btn-secondary btn-preset-batch" title="Aplicar a las marcadas">Lote</button>
            <button class="btn btn-xs btn-ghost btn-preset-del" title="Borrar preset">✕</button>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".preset-card").forEach((card) => {
    const preset = state.presets.find((p) => p.id === card.dataset.id);
    if (!preset) return;

    card.querySelector(".preset-info").addEventListener("click", () => {
      const item = getActiveItem();
      if (!item) return;
      applyPresetToDraft(item, preset);
      selectTrack(item.id, false);
      renderTrackList();
      showToast(`Preset "${preset.name}" aplicado.`);
    });

    card.querySelector(".btn-preset-batch").addEventListener("click", () => {
      if (state.selectedIds.size === 0) {
        showToast("Marca primero las canciones con las casillas de la izquierda.", "warn");
        return;
      }
      let count = 0;
      for (const sid of state.selectedIds) {
        const it = state.items.find((x) => x.id === sid);
        if (it) {
          applyPresetToDraft(it, preset);
          count++;
        }
      }
      if (state.activeId) selectTrack(state.activeId, false);
      renderTrackList();
      showToast(`Preset "${preset.name}" aplicado a ${count} canciones.`);
    });

    card.querySelector(".btn-preset-del").addEventListener("click", async () => {
      try {
        const res = await api(`/api/presets/${encodeURIComponent(preset.id)}`, { method: "DELETE" });
        state.presets = res.presets || [];
        renderPresets();
        showToast("Preset eliminado.");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

function applyPresetToDraft(item, preset) {
  const d = getDraft(item);
  if (preset.artist) d.artist = preset.artist;
  if (preset.album_artist) d.album_artist = preset.album_artist;
  if (preset.album) d.album = preset.album;
  if (preset.year) d.year = preset.year;
  if (preset.genre) d.genre = preset.genre;
  d.dest_mode = preset.dest_mode || "album";
  d.dest_folder = preset.dest_folder || preset.album || "";
  if (preset.cover_id) {
    d.cover_id = preset.cover_id;
    d.cover_data_url = "";
    d.keep_embedded_cover = false;
  }
}

async function saveCurrentAsPreset() {
  const item = getActiveItem();
  if (!item) {
    showToast("Selecciona una canción primero.", "warn");
    return;
  }
  syncFormToDraft();
  const d = getDraft(item);
  const name = prompt("Nombre del Preset de Era / Álbum:", d.album || d.artist || "Mi Era");
  if (!name || !name.trim()) return;

  try {
    const res = await api("/api/presets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: name.trim(),
        artist: d.artist,
        album_artist: d.album_artist || d.artist,
        album: d.album || name.trim(),
        year: d.year,
        genre: d.genre,
        dest_mode: d.dest_mode,
        dest_folder: d.dest_folder || d.album || name.trim(),
        cover_id: d.cover_id,
        cover_data_url: d.cover_data_url,
        source_rel: d.keep_embedded_cover && item.has_embedded_cover ? item.id : "",
        source_mode: state.sourceMode,
      }),
    });
    state.presets = res.presets || [];
    renderPresets();
    showToast(`Preset "${name.trim()}" guardado.`);
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== DESCARGA DESDE ENLACE ==================== */

async function downloadFromUrl() {
  const input = $("url-download-input");
  const url = input.value.trim();
  if (!url) {
    showToast("Pega primero un enlace de SoundCloud, YouTube, pillows.su, TikTok, X...", "warn");
    return;
  }

  const btn = $("btn-url-download");
  const statusEl = $("url-download-status");
  btn.disabled = true;
  btn.textContent = "...";
  statusEl.textContent = "Descargando audio...";

  try {
    const res = await api("/api/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url,
        allow_playlist: $("chk-url-playlist").checked,
      }),
    });
    const items = res.items || [];
    input.value = "";
    statusEl.textContent = "";
    if (items.length === 1) {
      const fmt = items[0].source === "yt-dlp" ? "MP3 320k" : (items[0].filename.split(".").pop() || "").toUpperCase();
      showToast(`Descargado: ${items[0].filename}${fmt ? ` (${fmt})` : ""}`);
    } else {
      showToast(`Descargadas ${items.length} canciones en el Inbox.`);
    }

    await loadInbox(false);
    if (items[0]?.rel && state.items.some((x) => x.id === items[0].rel)) {
      selectTrack(items[0].rel, true);
    }
  } catch (err) {
    statusEl.textContent = "";
    if (/cookies\.txt/i.test(err.message)) {
      $("btn-yt-cookies").classList.add("attention");
      showToast(`${err.message} (pulsa 🍪 para ver cómo)`, "warn", 9000);
    } else {
      showToast(`Error al descargar: ${err.message}`, "error", 5500);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "Bajar";
  }
}

/* ---- Cookies de YouTube (restricción de edad / anti-bot) ---- */

function setYtCookiesState(has) {
  state.youtubeCookies = has;
  const b = $("btn-yt-cookies");
  b.classList.toggle("active", has);
  if (has) b.classList.remove("attention");
  b.title = has
    ? "Cookies de YouTube cargadas: se usan solo si YouTube pide iniciar sesión. Clic para reemplazarlas o quitarlas."
    : "Sin cookies de YouTube. Clic para subir tu cookies.txt (necesario para vídeos con restricción de edad).";
}

function onYtCookiesClick() {
  if (state.youtubeCookies) {
    if (confirm("Ya tienes cookies de YouTube cargadas.\n\nAceptar = subir unas nuevas (reemplazar)\nCancelar = quitarlas")) {
      $("yt-cookies-file").click();
    } else if (confirm("¿Quitar las cookies de YouTube guardadas?")) {
      api("/api/youtube-cookies", { method: "DELETE" })
        .then(() => { setYtCookiesState(false); showToast("Cookies de YouTube eliminadas."); })
        .catch((e) => showToast(e.message, "error"));
    }
    return;
  }
  showToast(
    "Cómo sacar el cookies.txt: 1) Instala en Chrome la extensión «Get cookies.txt LOCALLY». " +
      "2) Abre youtube.com con tu cuenta iniciada. 3) Pulsa la extensión → Export. 4) Elige aquí ese archivo.",
    "warn",
    14000,
  );
  $("yt-cookies-file").click();
}

async function uploadYtCookies(file) {
  const fd = new FormData();
  fd.append("file", file);
  try {
    const res = await api("/api/youtube-cookies", { method: "POST", body: fd });
    setYtCookiesState(true);
    showToast(`Cookies de YouTube guardadas (${res.count}). Vuelve a pulsar Bajar.`);
  } catch (err) {
    showToast(err.message, "error", 7000);
  }
}

/* ==================== EXPORTACIÓN A SPOTIFY ==================== */

// El navegador deja la descarga del audio a medias y el servidor mantiene el archivo abierto:
// Windows no deja moverlo, renombrarlo ni mandarlo a la Papelera. Hay que soltarlo antes.
function releaseMainAudio() {
  const p = $("audio-player");
  p.pause();
  p.removeAttribute("src");
  p.load();
  p.dataset.rel = "";
}

// Vuelve a cargar en el reproductor la canción abierta si se soltó y sigue existiendo
function restoreMainAudio() {
  const p = $("audio-player");
  const item = getActiveItem();
  if (!item || p.getAttribute("src")) return;
  const base = state.sourceMode === "spotify" ? "/api/spotify/stream" : "/api/audio/stream";
  p.src = `${base}?rel=${encodeURIComponent(item.id)}`;
  p.dataset.rel = `${state.sourceMode}:${item.id}`;
}

function buildExportPayload(item) {
  const d = getDraft(item);
  return {
    rel: item.id,
    title: d.title,
    artist: d.artist,
    featured: d.featured,
    album: d.album,
    album_artist: d.album_artist || d.artist,
    year: d.year,
    track_number: d.track_number,
    version: d.version,
    genre: d.genre,
    comment: d.comment,
    dest_mode: d.dest_mode,
    dest_folder: d.dest_folder || d.album,
    include_track_in_filename: d.include_track_in_filename,
    file_action: d.file_action,
    cover_data_url: d.cover_data_url,
    cover_id: d.cover_id,
    keep_embedded_cover: d.keep_embedded_cover,
  };
}

async function exportCurrent(goNext = false) {
  const item = getActiveItem();
  if (!item) return;
  syncFormToDraft();

  const btn1 = $("btn-save-track");
  const btn2 = $("btn-save-next");
  btn1.disabled = true;
  btn2.disabled = true;

  const isSpoti = state.sourceMode === "spotify";
  const endpoint = isSpoti ? "/api/spotify/update" : "/api/export";
  releaseMainAudio();
  closeSpotifyComparator();

  try {
    const res = await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(buildExportPayload(item)),
    });

    btn1.classList.remove("pulse-ok");
    void btn1.offsetWidth;
    btn1.classList.add("pulse-ok");

    const filtered = getFilteredItems();
    const curIdx = filtered.findIndex((x) => x.id === item.id);
    const nextItem = curIdx >= 0 && curIdx + 1 < filtered.length ? filtered[curIdx + 1] : null;

    if (isSpoti) {
      showToast(`Actualizada en Spotify: ${res.output_name}`);
      const stillOnItem = state.activeId === item.id;
      await loadSpotifyLibrary(!stillOnItem);
      if (!stillOnItem) {
        // el usuario ya abrió otra canción mientras se guardaba: no moverle
      } else if (goNext && nextItem && state.items.some((x) => x.id === nextItem.id)) {
        await selectTrack(nextItem.id, true);
      } else if (res.new_rel && state.items.some((x) => x.id === res.new_rel)) {
        await selectTrack(res.new_rel, false);
      }
    } else {
      state.exportedIds.add(item.id);
      updateUndoButton();
      const convText = res.converted ? " (convertida a MP3 320k)" : "";
      showToast(`Guardada: ${res.output_name}${convText}`);
      if (res.move_error) showToast(`No se pudo quitar del Inbox: ${res.move_error}. Usa el botón "Mover del Inbox" de la tarjeta.`, "warn", 7000);
      if (res.removed_source) {
        await loadInbox(true, nextItem ? nextItem.id : null);
      } else {
        renderTrackList();
        if (goNext && nextItem && state.activeId === item.id) {
          await selectTrack(nextItem.id, true);
        }
      }
    }
  } catch (err) {
    showToast(`Error al guardar: ${err.message}`, "error", 5000);
  } finally {
    btn1.disabled = false;
    btn2.disabled = false;
    restoreMainAudio();
  }
}

async function exportBatchSelected() {
  const ids = [...state.selectedIds];
  if (!ids.length) return;
  if (state.activeId) syncFormToDraft();

  const isSpoti = state.sourceMode === "spotify";
  const itemsToExport = ids
    .map((id) => state.items.find((x) => x.id === id))
    .filter(Boolean)
    .map((item) => buildExportPayload(item));

  const btn = $("btn-batch-export");
  btn.disabled = true;
  btn.textContent = "Guardando...";

  releaseMainAudio();
  closeSpotifyComparator();
  try {
    const endpoint = isSpoti ? "/api/spotify/update/batch" : "/api/export/batch";
    const res = await api(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: itemsToExport }),
    });
    if (isSpoti) {
      showToast(`Lote actualizado: ${res.succeeded}/${res.total} canciones editadas en Spotify.`);
      await loadSpotifyLibrary(false);
    } else {
      let anyMoved = false;
      for (const r of res.results || []) {
        if (r.ok) {
          state.exportedIds.add(r.rel);
          if (r.removed_source) anyMoved = true;
        }
      }
      updateUndoButton();
      showToast(`Lote completado: ${res.succeeded}/${res.total} guardadas en Spotify.`);
      const stuck = (res.results || []).filter((r) => r.ok && r.move_error).length;
      if (stuck) showToast(`${stuck} no se pudieron quitar del Inbox (archivo en uso). Usa "Mover del Inbox" en sus tarjetas.`, "warn", 7000);
      if (anyMoved) await loadInbox(true);
      else renderTrackList();
    }
  } catch (err) {
    showToast(`Error en lote: ${err.message}`, "error");
  } finally {
    updateBatchBar();
    restoreMainAudio();
  }
}

function updateUndoButton() {
  const btn = $("btn-undo-save");
  if (!btn) return;
  const show = state.sourceMode !== "spotify" && !!state.activeId && state.exportedIds.has(state.activeId);
  btn.classList.toggle("hidden", !show);
}

async function undoSaves(rels) {
  if (!rels || !rels.length) return;
  const ok = confirm(
    `¿Deshacer el guardado de ${rels.length} canción(es)?\n\nLas copias guardadas en Spotify (E:) se enviarán a la Papelera de reciclaje. Los archivos del Inbox no se tocan.`
  );
  if (!ok) return;
  closeSpotifyComparator();
  try {
    const res = await api("/api/export/undo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rels }),
    });
    for (const r of rels) state.exportedIds.delete(r);
    showToast(`Deshecho: ${res.undone} canción(es). Copias enviadas a la Papelera.`);
    renderTrackList();
    updateBatchBar();
    if (state.activeId) await selectTrack(state.activeId, false);
    else updateUndoButton();
  } catch (err) {
    showToast(`No se pudo deshacer: ${err.message}`, "error", 5000);
  }
}

/* ==================== EDICIÓN EN LOTE ==================== */

const BATCH_EDIT_FIELDS = [
  ["be-album", "album"],
  ["be-album-artist", "album_artist"],
  ["be-artist", "artist"],
  ["be-year", "year"],
  ["be-genre", "genre"],
  ["be-version", "version"],
  ["be-comment", "comment"],
  ["be-dest-folder", "dest_folder"],
];

function openBatchEditModal() {
  const items = [...state.selectedIds].map((id) => state.items.find((x) => x.id === id)).filter(Boolean);
  if (!items.length) return;
  if (state.activeId) syncFormToDraft();
  const drafts = items.map((it) => getDraft(it));
  $("batch-edit-title").textContent = `Editar ${items.length} canciones a la vez`;
  for (const [elId, key] of BATCH_EDIT_FIELDS) {
    const vals = new Set(drafts.map((d) => String(d[key] ?? "").trim()));
    const el = $(elId);
    if (vals.size === 1 && [...vals][0]) {
      el.value = [...vals][0];
      el.placeholder = "";
    } else {
      el.value = "";
      el.placeholder = vals.size > 1 ? "(varios)" : "";
    }
    el.dataset.orig = el.value; // para saber luego si el usuario lo cambió
  }
  $("be-dest-mode").value = "";
  $("be-album-as-folder").checked = true;
  $("be-file-action").value = "";
  $("be-include-track").value = "";
  $("be-cover").value = "";
  $("be-renumber").checked = false;
  // "Mover del Inbox" no aplica en Biblioteca Spotify (ahí se edita en su sitio)
  $("be-file-action-field").classList.toggle("hidden", state.sourceMode === "spotify");
  $("batch-edit-modal").classList.remove("hidden");
}

function closeBatchEditModal() {
  $("batch-edit-modal").classList.add("hidden");
}

async function applyBatchEdit() {
  // Orden de la lista visible (para numerar pistas)
  const order = new Map(getFilteredItems().map((it, i) => [it.id, i]));
  const items = [...state.selectedIds]
    .map((id) => state.items.find((x) => x.id === id))
    .filter(Boolean)
    .sort((a, b) => (order.get(a.id) ?? 1e9) - (order.get(b.id) ?? 1e9));

  const fileAction = $("be-file-action").value;
  const includeTrack = $("be-include-track").value;
  const coverMode = $("be-cover").value;
  const renumber = $("be-renumber").checked;

  // Carátula de la canción abierta -> data URL / cover_id para copiarla a todas
  let activeCover = null;
  if (coverMode === "active") {
    const act = getActiveItem();
    if (!act) {
      showToast("Abre primero la canción cuya carátula quieres usar.", "warn");
      return;
    }
    syncFormToDraft();
    const ad = getDraft(act);
    if (ad.cover_data_url || ad.cover_id) {
      activeCover = { cover_data_url: ad.cover_data_url, cover_id: ad.cover_id };
    } else if (ad.keep_embedded_cover && act.has_embedded_cover) {
      try {
        const url =
          state.sourceMode === "spotify"
            ? `/api/spotify/cover?rel=${encodeURIComponent(act.id)}`
            : `/api/audio/cover?rel=${encodeURIComponent(act.id)}`;
        const blob = await (await fetch(url)).blob();
        const dataUrl = await new Promise((resolve, reject) => {
          const fr = new FileReader();
          fr.onload = () => resolve(fr.result);
          fr.onerror = reject;
          fr.readAsDataURL(blob);
        });
        activeCover = { cover_data_url: dataUrl, cover_id: "" };
      } catch (_) {}
    }
    if (!activeCover) {
      showToast("La canción abierta no tiene carátula para copiar.", "warn");
      return;
    }
  }

  const vals = {};
  for (const [elId, key] of BATCH_EDIT_FIELDS) vals[key] = $(elId).value.trim();
  const destMode = $("be-dest-mode").value;
  const albumAsFolder = $("be-album-as-folder").checked;
  // Si cambió el álbum pero dejó la carpeta tal cual venía rellenada, la carpeta sigue al álbum nuevo
  const albumChanged = vals.album && vals.album !== ($("be-album").dataset.orig || "");
  const folderUntouched = vals.dest_folder === ($("be-dest-folder").dataset.orig || "");
  if (albumAsFolder && albumChanged && folderUntouched) vals.dest_folder = "";
  for (const it of items) {
    const d = getDraft(it);
    for (const key of ["album", "album_artist", "artist", "year", "genre", "version", "comment"]) {
      if (vals[key]) d[key] = vals[key];
    }
    if (fileAction && state.sourceMode !== "spotify") d.file_action = fileAction;
    if (includeTrack) d.include_track_in_filename = includeTrack === "yes";
    if (coverMode === "active") {
      d.cover_data_url = activeCover.cover_data_url || "";
      d.cover_id = activeCover.cover_id || "";
      d.keep_embedded_cover = false;
    } else if (coverMode === "embedded") {
      d.cover_data_url = "";
      d.cover_id = "";
      d.keep_embedded_cover = Boolean(it.has_embedded_cover);
    } else if (coverMode === "none") {
      d.cover_data_url = "";
      d.cover_id = "";
      d.keep_embedded_cover = false;
    }
    if (renumber) d.track_number = String(items.indexOf(it) + 1);
    if (destMode) d.dest_mode = destMode;
    if (vals.dest_folder) {
      d.dest_folder = vals.dest_folder;
      if (!destMode) d.dest_mode = "album";
    } else if (vals.album && albumAsFolder) {
      d.dest_mode = "album";
      d.dest_folder = vals.album;
    }
  }
  closeBatchEditModal();
  if (state.activeId) selectTrack(state.activeId, false);
  renderTrackList();
  showToast(`Cambios aplicados a ${items.length} canciones. Revisa y pulsa Guardar.`);
}

// Biblioteca Spotify → Inbox iCloud: saca el archivo de E: y lo deja en la raíz del Inbox tal cual
async function moveSpotifyToInbox(rels) {
  if (!rels || !rels.length || state.sourceMode !== "spotify") return;
  const label = rels.length === 1 ? `"${rels[0]}"` : `${rels.length} canciones`;
  const ok = confirm(
    `¿Mover ${label} de tu carpeta de Spotify (E:) al Inbox de iCloud?\n\n` +
      "Dejarán de estar en Spotify hasta que las vuelvas a guardar. Se mueven tal cual, con sus datos y carátula."
  );
  if (!ok) return;

  const gone = new Set(rels);
  const filteredNow = getFilteredItems();
  const curIdx = filteredNow.findIndex((x) => x.id === state.activeId);
  const nextAfter = gone.has(state.activeId)
    ? filteredNow.slice(curIdx + 1).find((x) => !gone.has(x.id)) ||
      filteredNow.slice(0, Math.max(curIdx, 0)).reverse().find((x) => !gone.has(x.id))
    : null;

  releaseMainAudio();
  closeSpotifyComparator();
  for (const b of ["btn-batch-to-inbox", "btn-to-inbox-current"]) $(b).disabled = true;
  try {
    const res = await api("/api/spotify/move-to-inbox", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rels }),
    });
    const moved = res.moved || [];
    const errors = res.errors || [];
    for (const m of moved) {
      state.selectedIds.delete(m.rel);
      delete state.drafts[`spotify:${m.rel}`];
    }
    if (moved.length) {
      showToast(
        moved.length === 1
          ? `Movida al Inbox: ${moved[0].inbox_rel}`
          : `${moved.length} canciones movidas al Inbox.`
      );
    }
    if (errors.length) {
      const enUso = errors.some((e) => e.error === "archivo en uso");
      showToast(
        `No se pudieron mover ${errors.length}: ${errors[0].error}` + (enUso ? " (ciérrala en Spotify y reinténtalo)" : ""),
        "error",
        6000
      );
    }
    if (nextAfter) state.activeId = nextAfter.id;
    await loadSpotifyLibrary(true);
    // Refrescar el Inbox por detrás (contador de pendientes); al cambiar de pestaña se vuelve a escanear
    loadInbox(true).catch(() => {});
  } catch (err) {
    showToast(`No se pudo mover: ${err.message}`, "error", 5000);
  } finally {
    $("btn-to-inbox-current").disabled = false;
    updateBatchBar();
    restoreMainAudio();
  }
}

async function trashTracks(rels) {
  if (!rels || !rels.length) return;
  const where = state.sourceMode === "spotify" ? "tu carpeta de Spotify (E:)" : "tu Inbox de iCloud";
  const label = rels.length === 1 ? `"${rels[0]}"` : `${rels.length} canciones`;
  const ok = confirm(
    `¿Enviar ${label} de ${where} a la Papelera de reciclaje?\n\nPodrás recuperarlas desde la Papelera de Windows si cambias de opinión.`
  );
  if (!ok) return;

  // Capturar contexto ahora: el usuario puede cambiar de canción o de pestaña mientras se borra
  const mode = state.sourceMode;
  const gone = new Set(rels);
  const filteredNow = getFilteredItems();
  const curIdx = filteredNow.findIndex((x) => x.id === state.activeId);
  const nextAfter = curIdx >= 0 ? filteredNow.slice(curIdx + 1).find((x) => !gone.has(x.id)) : null;

  // Pausar reproductor antes de borrar para liberar el archivo en Windows
  $("audio-player").pause();
  $("audio-player").removeAttribute("src");
  $("audio-player").load();
  closeSpotifyComparator();

  try {
    const res = await api("/api/files/trash", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: mode, rels }),
    });
    showToast(`Enviado a la Papelera: ${res.removed_files} archivo(s) (${formatSize(res.freed_bytes)}).`);
    for (const r of rels) state.selectedIds.delete(r);
    if (mode === "spotify") {
      await loadSpotifyLibrary(true);
    } else {
      await loadInbox(true, nextAfter ? nextAfter.id : null);
    }
  } catch (err) {
    showToast(`No se pudo borrar: ${err.message}`, "error", 5000);
  }
}

/* ==================== AJUSTES ==================== */

function openSettingsModal() {
  const c = state.config;
  $("cfg-inbox-dir").value = c.inbox_dir || "";
  $("cfg-spotify-dir").value = c.spotify_dir || "";
  $("cfg-file-action").value = c.file_action || "copy";
  $("cfg-version-format").value = c.version_format || "parens";
  $("cfg-convert-non-mp3").checked = c.convert_non_mp3 !== false;
  $("cfg-keep-m4a").checked = c.keep_m4a !== false;
  $("cfg-auto-square").checked = c.auto_square_cover !== false;
  $("cfg-ai-url").value = c.ai_base_url || "http://localhost:11434";
  $("cfg-ai-model").value = c.ai_model || "qwen2.5:7b";
  $("settings-modal").classList.remove("hidden");
}

function closeSettingsModal() {
  $("settings-modal").classList.add("hidden");
}

async function saveSettingsModal() {
  try {
    const res = await api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        inbox_dir: $("cfg-inbox-dir").value.trim(),
        spotify_dir: $("cfg-spotify-dir").value.trim(),
        file_action: $("cfg-file-action").value,
        version_format: $("cfg-version-format").value,
        convert_non_mp3: $("cfg-convert-non-mp3").checked,
        keep_m4a: $("cfg-keep-m4a").checked,
        auto_square_cover: $("cfg-auto-square").checked,
      }),
    });
    state.config = res.config;
    closeSettingsModal();
    showToast("Ajustes guardados.");
    await loadInbox(true);
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ==================== EVENTOS ==================== */

function wireEvents() {
  $("btn-edit-ab").addEventListener("click", editActiveSpotifyVariant);
  $("btn-clear-selection").addEventListener("click", () => {
    state.selectedIds.clear();
    renderTrackList();
    updateBatchBar();
  });
  $("btn-replace-ab").addEventListener("click", replaceWithInbox);
  $("btn-fill-from-spoti-ab").addEventListener("click", () => {
    const txt = describeFill(fillDraftFromSpotify(getActiveItem(), false));
    showToast(txt || "Nada que cambiar: los datos ya coinciden (o la versión de Spotify no tiene tags).", "ok", 5000);
  });
  $("btn-discard-inbox-ab").addEventListener("click", () => {
    const it = getActiveItem();
    if (it) trashTracks([it.id]);
  });
  $("btn-back-inbox").addEventListener("click", backToInbox);
  $("btn-refresh").addEventListener("click", () =>
    state.sourceMode === "spotify" ? loadSpotifyLibrary(true) : loadInbox(true)
  );
  document.querySelectorAll("#source-switch .source-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchSourceMode(btn.dataset.source));
  });
  $("btn-trash-current").addEventListener("click", () => {
    const item = getActiveItem();
    if (item) trashTracks([item.id]);
  });
  $("btn-batch-trash").addEventListener("click", () => {
    if (state.selectedIds.size > 0) trashTracks([...state.selectedIds]);
  });
  $("btn-batch-to-inbox").addEventListener("click", () => {
    if (state.selectedIds.size > 0) moveSpotifyToInbox([...state.selectedIds]);
  });
  $("btn-to-inbox-current").addEventListener("click", () => {
    const item = getActiveItem();
    if (item) moveSpotifyToInbox([item.id]);
  });
  $("btn-open-inbox").addEventListener("click", () =>
    api("/api/open-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: "inbox" }),
    }).catch((e) => showToast(e.message, "error"))
  );
  $("btn-open-spotify").addEventListener("click", () =>
    api("/api/open-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target: "spotify" }),
    }).catch((e) => showToast(e.message, "error"))
  );

  // Botón + Enlace (despliega/cierra el cajón de descarga)
  $("btn-toggle-url").addEventListener("click", () => {
    const drawer = $("url-drawer");
    drawer.classList.toggle("hidden");
    if (!drawer.classList.contains("hidden")) {
      $("url-download-input").focus();
    }
  });

  // Auto-pausa mutua entre reproductor Inbox (A) y reproductor Spotify (B) + ecualizador animado
  $("audio-player").addEventListener("play", () => {
    $("spotify-audio-player").pause();
  });
  const refreshVariantPlayState = () => {
    const item = getActiveItem();
    if (item && item.existing_variants) renderVariants(item.existing_variants);
  };
  $("spotify-audio-player").addEventListener("play", () => {
    $("audio-player").pause();
    refreshVariantPlayState();
  });
  $("spotify-audio-player").addEventListener("pause", refreshVariantPlayState);
  $("spotify-audio-player").addEventListener("ended", refreshVariantPlayState);
  $("btn-close-ab").addEventListener("click", closeSpotifyComparator);

  $("btn-edit-audio").addEventListener("click", () => {
    const item = getActiveItem();
    if (!item || state.sourceMode !== "inbox") return;
    releaseMainAudio();
    closeSpotifyComparator();
    const title = $("hero-title").textContent || item.filename;
    AudioEditor.open(item.id, title, onAudioEdited, restoreMainAudio);
  });

  // Toggle IA local
  $("toggle-ai").addEventListener("change", async (e) => {
    const enabled = e.target.checked;
    await api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ai_enabled: enabled }),
    }).catch(() => {});
    if (enabled) {
      showToast(
        "IA Local (Ollama / Qwen) en modo espera: aún no está instalada, seguirá usando reglas.",
        "warn",
        4500
      );
    } else {
      showToast("Usando organizador rápido por reglas.");
    }
  });

  // Descarga desde enlace
  $("btn-url-download").addEventListener("click", downloadFromUrl);
  $("btn-yt-cookies").addEventListener("click", onYtCookiesClick);
  $("yt-cookies-file").addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) uploadYtCookies(f);
  });
  $("url-download-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      downloadFromUrl();
    }
  });

  // Filtros Inbox + Limpiar repetidas
  $("inbox-search").addEventListener("input", renderTrackList);
  $("inbox-folder-filter").addEventListener("change", renderTrackList);
  $("chk-hide-existing").addEventListener("change", renderTrackList);
  $("btn-clean-dups").addEventListener("click", async () => {
    const count = state.alreadyInSpotifyCount || 0;
    if (!count) return;
    const sizeTxt = formatSize(state.exactDuplicateBytes || 0);
    const ok = confirm(
      `¿Enviar a la Papelera de reciclaje ${count} canciones repetidas exactas (${sizeTxt})?\n\n` +
        `Solo se eliminan las que tienen exactamente el mismo nombre y el mismo tamaño en bytes en tu carpeta de Spotify. ` +
        `Las de distinto tamaño NO se tocan y todo es recuperable desde la Papelera.`
    );
    if (!ok) return;
    const btn = $("btn-clean-dups");
    btn.disabled = true;
    btn.textContent = "...";
    try {
      const res = await api("/api/inbox/clean-duplicates", { method: "POST" });
      showToast(
        `Limpieza lista: ${res.removed_files} archivos (${formatSize(res.freed_bytes)}) enviados a la Papelera.`,
        "ok",
        5500
      );
      await loadInbox(true);
    } catch (err) {
      showToast(`Error al limpiar: ${err.message}`, "error", 5000);
    } finally {
      btn.disabled = false;
    }
  });

  $("chk-select-all").addEventListener("change", (e) => {
    const filtered = getFilteredItems();
    if (e.target.checked) filtered.forEach((it) => state.selectedIds.add(it.id));
    else filtered.forEach((it) => state.selectedIds.delete(it.id));
    renderTrackList();
  });
  $("btn-batch-export").addEventListener("click", exportBatchSelected);

  // Quick parse
  $("btn-quick-parse").addEventListener("click", () => {
    const item = getActiveItem();
    runQuickParse($("quick-parse-input").value, item?.subfolder || "");
  });
  $("quick-parse-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      const item = getActiveItem();
      runQuickParse($("quick-parse-input").value, item?.subfolder || "");
    }
  });
  $("btn-reparse-filename").addEventListener("click", () => {
    const item = getActiveItem();
    if (item) runQuickParse(item.filename, item.subfolder || "");
  });

  // Campos formulario
  [
    "f-title",
    "f-version",
    "f-artist",
    "f-featured",
    "f-album",
    "f-album-artist",
    "f-year",
    "f-track",
    "f-genre",
    "f-comment",
    "f-dest-folder",
  ].forEach((id) => {
    $(id).addEventListener("input", () => {
      syncFormToDraft();
      if (id === "f-title" || id === "f-artist") scheduleVariantCheck();
    });
  });
  $("f-include-track").addEventListener("change", syncFormToDraft);
  $("f-move-file").addEventListener("change", syncFormToDraft);

  document.querySelectorAll("#version-chips .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("f-version").value = chip.dataset.ver || "";
      syncFormToDraft();
    });
  });

  document.querySelectorAll("#dest-mode-group .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = getActiveItem();
      if (!item) return;
      const d = getDraft(item);
      d.dest_mode = btn.dataset.mode;
      if (d.dest_mode === "album" && !$("f-dest-folder").value && d.album) {
        $("f-dest-folder").value = d.album;
        d.dest_folder = d.album;
      }
      setDestModeUI(d.dest_mode);
      updateLivePreview();
    });
  });

  $("btn-save-track").addEventListener("click", () => exportCurrent(false));
  $("btn-save-next").addEventListener("click", () => exportCurrent(true));

  // Carátulas (con stopPropagation en botones flotantes para no disparar el selector de archivo)
  const dropzone = $("cover-dropzone");
  const fileInput = $("cover-file-input");
  dropzone.addEventListener("click", () => fileInput.click());
  $("btn-cover-upload").addEventListener("click", (e) => {
    e.stopPropagation();
    fileInput.click();
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files?.[0]) handleCoverFile(fileInput.files[0]);
    fileInput.value = "";
  });

  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file && file.type.startsWith("image/")) handleCoverFile(file);
  });

  document.addEventListener("paste", handleClipboardPaste);
  $("btn-cover-paste").addEventListener("click", (e) => {
    e.stopPropagation();
    pasteFromClipboardButton();
  });
  $("btn-cover-clear").addEventListener("click", (e) => {
    e.stopPropagation();
    const item = getActiveItem();
    if (!item) return;
    const d = getDraft(item);
    d.cover_data_url = "";
    d.cover_id = "";
    d.keep_embedded_cover = false;
    renderCoverPreview(item, d);
  });

  // Pestañas derecha (Buscar por Era vs Presets)
  document.querySelectorAll(".art-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.tab;
      document.querySelectorAll(".art-tab").forEach((t) => t.classList.toggle("active", t === tab));
      $("tab-search").classList.toggle("hidden", target !== "search");
      $("tab-presets").classList.toggle("hidden", target !== "presets");
    });
  });

  $("btn-cover-search").addEventListener("click", searchEraCovers);
  $("cover-search-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      searchEraCovers();
    }
  });

  $("btn-save-preset").addEventListener("click", saveCurrentAsPreset);

  // Ajustes modal
  $("btn-settings").addEventListener("click", openSettingsModal);
  $("btn-close-settings").addEventListener("click", closeSettingsModal);
  $("btn-cancel-settings").addEventListener("click", closeSettingsModal);
  $("settings-backdrop").addEventListener("click", closeSettingsModal);
  $("btn-save-settings").addEventListener("click", saveSettingsModal);

  // Edición en lote y deshacer guardado
  $("btn-batch-edit").addEventListener("click", openBatchEditModal);
  $("btn-close-batch-edit").addEventListener("click", closeBatchEditModal);
  $("btn-cancel-batch-edit").addEventListener("click", closeBatchEditModal);
  $("batch-edit-backdrop").addEventListener("click", closeBatchEditModal);
  $("btn-apply-batch-edit").addEventListener("click", applyBatchEdit);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !$("batch-edit-modal").classList.contains("hidden")) closeBatchEditModal();
  });
  $("btn-batch-undo").addEventListener("click", () =>
    undoSaves([...state.selectedIds].filter((id) => state.exportedIds.has(id)))
  );
  $("btn-undo-save").addEventListener("click", () => {
    if (state.activeId) undoSaves([state.activeId]);
  });
}

/* ==================== ARRANQUE ==================== */

function startHeartbeat() {
  const ping = () => fetch("/api/heartbeat", { method: "POST" }).catch(() => {});
  ping();
  setInterval(ping, 2500);
}

(async function init() {
  startHeartbeat();
  wireEvents();
  state.waveMain = new WaveformPlayer($("main-wave"), $("audio-player"), {
    getPeaksUrl: () => peaksUrlFromSrc($("audio-player").currentSrc || $("audio-player").getAttribute("src")),
  });
  state.waveSpotify = new WaveformPlayer($("spotify-wave"), $("spotify-audio-player"), {
    getPeaksUrl: () => peaksUrlFromSrc($("spotify-audio-player").currentSrc || $("spotify-audio-player").getAttribute("src")),
    color: () => "rgb(192, 132, 252)",
  });
  updateSourceModeChrome();
  await loadStatus();
  await loadPresets();
  await loadInbox(false);
})();
