/* phoniebox-modern web UI
 *
 * A dependency-free client for the REST API in src/phoniebox/web.py.
 * No build step, no CDN: it must work offline on a home LAN.
 *
 * Two areas:
 *   kid    - the home screen: big buttons, no system settings.
 *   parent - library, cards, settings, audio, timers, Wi-Fi, diagnostics,
 *            backup, behind the parent PIN.
 *
 * All text that comes from the server (folder names, titles, log lines) is
 * inserted with textContent, never innerHTML.
 */

'use strict';

// ---------------------------------------------------------------- utilities

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'html') node.innerHTML = value; // only for our own static markup
    else if (key.startsWith('on') && typeof value === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === 'dataset') {
      Object.assign(node.dataset, value);
    } else {
      node.setAttribute(key, value === true ? '' : String(value));
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const pad = (n) => String(n).padStart(2, '0');

function formatTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

function formatBytes(bytes) {
  const value = Number(bytes) || 0;
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(0)} kB`;
  if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`;
  return `${(value / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

/** Plain-language message for any failure. Never leaves a blank screen. */
function describeError(error) {
  if (!error) return 'Something went wrong.';
  if (error.offline) {
    return 'Cannot reach the box. Check that the Raspberry Pi is on and on the same Wi-Fi.';
  }
  const status = error.status;
  if (status === 403) return 'The parent PIN is needed for this.';
  if (status === 404) return 'That was not found on the box.';
  if (status === 413) return 'That file is too large to upload.';
  if (status === 422) return 'The box did not understand that request.';
  if (status >= 500) return `The box reported an error (${status}). Open Diagnostics for the log.`;
  if (error.message) return error.message;
  return `Request failed (${status || 'no answer'}).`;
}

class ApiError extends Error {
  constructor(message, status, detail, offline) {
    super(message);
    this.status = status;
    this.detail = detail;
    this.offline = !!offline;
  }
}

/** Tiny toast queue - every error is visible somewhere. */
function toast(message, kind = 'info', timeout = 4200) {
  const host = $('#toasts');
  if (!host) return;
  const node = el('div', { class: `toast ${kind}`, role: kind === 'error' ? 'alert' : 'status', text: message });
  host.append(node);
  setTimeout(() => {
    node.classList.add('leaving');
    setTimeout(() => node.remove(), 300);
  }, timeout);
}

// ---------------------------------------------------------------------- api

const api = {
  // Set window.PB_API_BASE to point the UI at another origin (preview.html
  // does that to show this UI against a daemon running on another port).
  base: (typeof window !== 'undefined' && window.PB_API_BASE) || '',
  async request(method, path, { body, query, form, signal } = {}) {
    let url = this.base + path;
    if (query) {
      const params = new URLSearchParams();
      for (const [key, value] of Object.entries(query)) {
        if (value !== undefined && value !== null) params.set(key, value);
      }
      const qs = params.toString();
      if (qs) url += `?${qs}`;
    }
    const options = {
      method,
      headers: {},
      signal,
      credentials: this.base ? 'include' : 'same-origin',
    };
    if (form) {
      options.body = form;
    } else if (body !== undefined) {
      options.headers['content-type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(url, options);
    } catch (error) {
      if (error.name === 'AbortError') throw error;
      throw new ApiError('Cannot reach the box', 0, String(error), true);
    }
    if (!response.ok) {
      let detail = '';
      try {
        const data = await response.json();
        detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail ?? data);
      } catch {
        detail = await response.text().catch(() => '');
      }
      throw new ApiError(detail || response.statusText, response.status, detail, false);
    }
    const type = response.headers.get('content-type') || '';
    if (type.includes('application/json')) return response.json();
    return response;
  },
  get(path, options) { return this.request('GET', path, options); },
  post(path, body, options = {}) { return this.request('POST', path, { ...options, body }); },
  put(path, body) { return this.request('PUT', path, { body }); },
  patch(path, body) { return this.request('PATCH', path, { body }); },
  del(path, body) { return this.request('DELETE', path, { body }); },
  form(path, formData, options = {}) { return this.request('POST', path, { ...options, form: formData }); },
};

// -------------------------------------------------------------------- state

const state = {
  info: null,
  player: null,
  kid: null,
  settings: null,
  audio: null,
  timers: null,
  lastUid: null,
  recentUids: [],
  lastPlayed: null,
  scanTick: 0,
  tree: [],
  playlists: [],
  cards: [],
  libraryPath: '',
  online: false,
  connected: false,
  ws: null,
  pollTimer: null,
  tickTimer: null,
  view: 'kid',
  adminUnlocked: false,
};

// ------------------------------------------------------------------- router

const VIEWS = {
  kid: { title: 'Phoniebox', parent: false, render: renderKid },
  library: { title: 'Music library', parent: true, render: renderLibrary },
  cards: { title: 'Cards', parent: true, render: renderCards },
  settings: { title: 'Settings', parent: true, render: renderSettings },
  audio: { title: 'Audio output', parent: true, render: renderAudio },
  timers: { title: 'Timers', parent: true, render: renderTimers },
  wifi: { title: 'Wi-Fi', parent: true, render: renderWifi },
  diagnostics: { title: 'Diagnostics', parent: true, render: renderDiagnostics },
  backup: { title: 'Backup & restore', parent: true, render: renderBackup },
  test: { title: 'Test mode', parent: true, render: renderTest },
};

function navigate(view) {
  if (!VIEWS[view]) view = 'kid';
  if (VIEWS[view].parent && !state.adminUnlocked) {
    view = 'login';
  }
  state.view = view;
  if (location.hash.slice(1) !== view) {
    history.replaceState(null, '', `#${view}`);
  }
  render();
  window.scrollTo({ top: 0 });
}

function render() {
  const main = $('#main');
  const nav = $('#nav');
  main.replaceChildren();
  $$('.navlink', nav).forEach((link) => {
    link.classList.toggle('active', link.dataset.view === state.view);
  });
  $('#header-title').textContent = state.view === 'login' ? 'Parent area' : (VIEWS[state.view]?.title || 'Phoniebox');
  $('#header-sub').textContent = state.info ? (state.info.box_name || '') : '';

  let view = state.view;
  if (view !== 'login' && VIEWS[view]?.parent && !state.adminUnlocked) view = 'login';
  if (view === 'login') {
    renderLogin(main);
    return;
  }
  try {
    VIEWS[view].render(main);
  } catch (error) {
    main.append(el('div', { class: 'card' },
      el('h2', { text: 'This screen could not be drawn' }),
      el('p', { class: 'muted', text: describeError(error) })));
    console.error(error);
  }
}

// -------------------------------------------------------------- connection

function setBanner(visible, text) {
  const banner = $('#banner');
  if (!banner) return;
  banner.hidden = !visible;
  if (text) banner.textContent = text;
}

async function refreshCore() {
  try {
    const [info, player, kid] = await Promise.all([
      api.get('/api/info'), api.get('/api/player'), api.get('/api/kid/state'),
    ]);
    state.info = info;
    state.player = player;
    state.kid = kid;
    state.lastUid = player.last_scanned_uid || null;
  state.recentUids = loadRecentUids();
  if (state.lastUid) noteScan(state.lastUid);
    state.adminUnlocked = !!info.is_admin;
    if (!state.online) {
      state.online = true;
      setBanner(false);
      if (state.view === 'login' && state.adminUnlocked) navigate('library');
      else render();
    } else {
      updateLive();
    }
    return true;
  } catch (error) {
    if (error.offline || error.status >= 500) {
      state.online = false;
      setBanner(true, 'Cannot reach the box — retrying…');
    }
    return false;
  }
}

/** Update the parts of the screen that change with playback, without a redraw. */
function updateLive() {
  if (state.view === 'kid') updateKidLive();
  const chip = $('#conn');
  if (chip) {
    chip.textContent = state.connected ? 'live' : 'polling';
    chip.className = `chip ${state.connected ? 'ok' : 'warn'}`;
  }
}

/** Remember the cards seen since the page opened (newest first). */
function noteScan(uid) {
  if (!uid) return;
  const clean = String(uid).trim().toUpperCase();
  if (!clean) return;
  state.lastUid = clean;
  state.recentUids = [clean, ...state.recentUids.filter((item) => item !== clean)].slice(0, 5);
  state.scanTick += 1;
  try {
    localStorage.setItem('pb.recentUids', JSON.stringify(state.recentUids));
  } catch {
    /* private mode: the list just does not survive a reload */
  }
}

function loadRecentUids() {
  try {
    const raw = JSON.parse(localStorage.getItem('pb.recentUids') || '[]');
    return Array.isArray(raw) ? raw.filter((item) => typeof item === 'string') : [];
  } catch {
    return [];
  }
}

function connectWebSocket() {
  if (!('WebSocket' in window)) {
    startPolling();
    return;
  }
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  let socket;
  try {
    // Same origin by default; api.base points at another host (preview).
    const origin = api.base || `${scheme}://${location.host}`;
    const wsScheme = origin.startsWith('https:') ? 'wss' : 'ws';
    const host = origin.replace(/^https?:\/\//, '');
    socket = new WebSocket(`${wsScheme}://${host}/api/ws`);
  } catch {
    startPolling();
    return;
  }
  state.ws = socket;
  socket.addEventListener('open', () => {
    state.connected = true;
    stopPolling();
    updateLive();
  });
  socket.addEventListener('message', (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    if (payload.type === 'status' && payload.data) {
      state.player = payload.data;
      if (payload.data.last_scanned_uid) noteScan(payload.data.last_scanned_uid);
      updateLive();
    } else if (payload.type === 'card' || payload.type === 'unknown_card') {
      noteScan(payload.uid || (payload.data && payload.data.uid));
      if (state.view === 'cards') render();
      updateLive();
    } else if (payload.type === 'cards_changed') {
      if (state.view === 'cards') render();
    }
  });
  const retry = () => {
    state.connected = false;
    state.ws = null;
    startPolling();
    updateLive();
    setTimeout(connectWebSocket, 5000);
  };
  socket.addEventListener('close', retry);
  socket.addEventListener('error', () => socket.close());
}

function startPolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(refreshCore, 2000);
}

function stopPolling() {
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

// ---------------------------------------------------------------- kid view

function renderKid(main) {
  const kid = state.kid || { allowed: {}, playback: {}, player: state.player || {} };
  const player = state.player || { player: {}, max_volume: 60 };
  const allowed = kid.allowed || {};
  const playback = kid.playback || {};

  const status = el('div', { class: 'now-playing' },
    el('div', { class: 'np-title', id: 'np-title', text: player.active_title || (player.player && player.player.title) || 'Swipe a card' }),
    el('div', { class: 'np-sub', id: 'np-sub', text: player.active_target || 'Hold or tap a card on the box' }),
    el('div', { class: 'progress' },
      el('div', { class: 'bar' }, el('div', { class: 'fill', id: 'np-fill' })),
      el('div', { class: 'times' },
        el('span', { id: 'np-elapsed', text: formatTime(player.player?.elapsed || 0) }),
        el('span', { id: 'np-duration', text: formatTime(player.player?.duration || 0) }))));

  const playing = (player.player || {}).state === 'play';
  const toggleButton = button(playing ? '⏸' : '▶', 'Play or pause',
    () => playerAction('/api/player/toggle'), 'big round primary', 'play-toggle');
  toggleButton.dataset.state = playing ? 'play' : 'pause';
  const controls = el('div', { class: 'transport' },
    button('⏮', 'Previous track', () => playerAction('/api/player/previous'), 'big round'),
    toggleButton,
    button('⏭', 'Next track', () => playerAction('/api/player/next'), 'big round'));

  // Shuffle and repeat: the same two options a card can have, reachable with
  // the phone in your hand. They show the player's own state, not a guess.
  const shuffleButton = el('button', {
    class: 'button small toggle', type: 'button', id: 'shuffle-toggle',
    'aria-pressed': player.controls && player.controls.shuffle ? 'true' : 'false',
    text: 'Shuffle',
    onclick: () => playerAction('/api/player/shuffle', {}),
  });
  const repeatButton = el('button', {
    class: 'button small toggle', type: 'button', id: 'repeat-toggle',
    'aria-pressed': player.controls && player.controls.repeat ? 'true' : 'false',
    text: 'Repeat',
    onclick: () => playerAction('/api/player/repeat', {}),
  });
  const modeRow = el('div', { class: 'row wrap gap mode-row' }, shuffleButton, repeatButton);

  const volumeMax = Math.min(Number(player.max_volume ?? 60), 100);
  const volumeRow = el('div', { class: 'volume-row' },
    el('label', { for: 'kid-volume', class: 'muted', text: 'Volume' }),
    el('input', {
      id: 'kid-volume', type: 'range', min: '0', max: String(volumeMax), step: '1',
      value: String(Math.min(Number(player.player?.volume ?? 40), volumeMax)),
      disabled: allowed.allow_volume === false,
      oninput: (event) => {
        const value = Number(event.target.value);
        $('#kid-volume-value').textContent = `${value}`;
        scheduleVolume(value);
      },
    }),
    el('span', { id: 'kid-volume-value', class: 'mono', text: String(Math.min(Number(player.player?.volume ?? 40), volumeMax)) }));

  const modeChoices = el('div', { class: 'choice-group', role: 'group', 'aria-label': 'How a card behaves' },
    choice('Hold the card on the box', 'Pauses when you lift it, continues when you put it back',
      playback.default_mode === 'hold' || playback.default_mode === 'hold_restart',
      allowed.allow_mode_toggle !== false,
      (on) => kidPatch({ default_mode: on ? 'hold' : 'swipe' })),
    choice('Just tap', 'Starts the music and keeps playing after you take the card away',
      !(playback.default_mode === 'hold' || playback.default_mode === 'hold_restart'),
      allowed.allow_mode_toggle !== false,
      (on) => { if (on) kidPatch({ default_mode: 'swipe' }); }));

  const resumeChoices = el('div', { class: 'choice-group', role: 'group', 'aria-label': 'Where to start' },
    choice('Continue where I stopped', 'Audiobooks and stories pick up at the same place',
      playback.default_resume === 'resume',
      allowed.allow_resume_toggle !== false,
      (on) => { if (on) kidPatch({ default_resume: 'resume' }); }),
    choice('Start from the beginning', 'Every card starts at the first track',
      playback.default_resume !== 'resume',
      allowed.allow_resume_toggle !== false,
      (on) => { if (on) kidPatch({ default_resume: 'restart' }); }));

  main.append(
    status,
    controls,
    modeRow,
    volumeRow,
    el('div', { class: 'card' },
      el('h2', { text: 'Cards' }),
      modeChoices,
      el('h2', { class: 'spaced', text: 'Where to start' }),
      resumeChoices),
    el('div', { class: 'row gap' },
      el('a', { class: 'button ghost', href: '#login', text: 'Parent area' })));
}

function choice(label, hint, active, enabled, onToggle) {
  return el('button', {
    class: `choice ${active ? 'active' : ''}`,
    type: 'button',
    'aria-pressed': active ? 'true' : 'false',
    disabled: !enabled,
    onclick: () => onToggle(true),
  },
  el('span', { class: 'choice-label', text: label }),
  el('span', { class: 'choice-hint', text: enabled ? hint : 'Locked by the parent' }));
}

function updateKidLive() {
  const player = state.player;
  if (!player) return;
  const p = player.player || {};
  const title = $('#np-title');
  if (title) title.textContent = player.active_title || p.title || 'Swipe a card';
  const sub = $('#np-sub');
  if (sub) sub.textContent = player.active_target || (p.state === 'play' ? 'Playing' : 'Hold or tap a card on the box');
  const elapsed = $('#np-elapsed');
  if (elapsed) elapsed.textContent = formatTime(p.elapsed);
  const duration = $('#np-duration');
  if (duration) duration.textContent = formatTime(p.duration);
  const fill = $('#np-fill');
  if (fill) fill.style.width = p.duration ? `${Math.min(100, (p.elapsed / p.duration) * 100)}%` : '0%';
  const shuffleButton = $('#shuffle-toggle');
  if (shuffleButton) shuffleButton.setAttribute('aria-pressed', player.controls && player.controls.shuffle ? 'true' : 'false');
  const repeatButton = $('#repeat-toggle');
  if (repeatButton) repeatButton.setAttribute('aria-pressed', player.controls && player.controls.repeat ? 'true' : 'false');
  const toggle = $('#play-toggle');
  if (toggle) {
    // Show what pressing it does: a pause sign while it plays, a play sign while paused.
    const playing = p.state === 'play';
    toggle.textContent = playing ? '⏸' : '▶';
    toggle.setAttribute('aria-label', playing ? 'Pause' : 'Play');
    toggle.dataset.state = playing ? 'play' : 'pause';
  }
  const slider = $('#kid-volume');
  if (slider && document.activeElement !== slider) {
    slider.max = String(Math.min(Number(player.max_volume ?? 60), 100));
    slider.value = String(p.volume ?? 0);
    const label = $('#kid-volume-value');
    if (label) label.textContent = String(p.volume ?? 0);
  }
}

let volumeTimer = null;
function scheduleVolume(value) {
  clearTimeout(volumeTimer);
  volumeTimer = setTimeout(async () => {
    try {
      const result = await api.post('/api/player/volume', { volume: value });
      const slider = $('#kid-volume');
      if (slider && result.volume !== value) {
        slider.value = String(result.volume);
        $('#kid-volume-value').textContent = String(result.volume);
        toast(`Volume is capped at ${result.volume}`, 'info');
      }
    } catch (error) {
      toast(describeError(error), 'error');
    }
  }, 180);
}

async function kidPatch(patch) {
  try {
    state.kid = await api.patch('/api/kid/playback', patch);
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

async function playerAction(path, body = {}) {
  try {
    state.player = await api.post(path, body || {});
    updateLive();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

// -------------------------------------------------------------- parent login

function renderLogin(main) {
  const needsPin = state.info ? state.info.pin_required : true;
  const form = el('form', { class: 'card stack', onsubmit: (event) => { event.preventDefault(); submitPin(); } },
    el('h2', { text: needsPin ? 'Enter the parent PIN' : 'Create a parent PIN' }),
    el('p', { class: 'muted', text: needsPin
      ? 'The parent area holds the library, cards and system settings.'
      : 'Choose a 4 to 8 digit PIN. It protects the parent area; a child can still swipe cards.' }),
    el('input', {
      id: 'pin-input', type: 'password', inputmode: 'numeric', pattern: '[0-9]*',
      autocomplete: 'off', maxlength: '8', 'aria-label': 'Parent PIN', class: 'pin-input', required: true,
    }),
    el('div', { id: 'pin-error', class: 'error', hidden: true }),
    el('div', { class: 'row gap' },
      el('button', { class: 'button primary', type: 'submit', text: needsPin ? 'Unlock' : 'Set PIN' }),
      el('a', { class: 'button ghost', href: '#kid', text: 'Back to the music' })));
  main.append(form);
  setTimeout(() => $('#pin-input')?.focus(), 30);
}

async function submitPin() {
  const input = $('#pin-input');
  const errorBox = $('#pin-error');
  const pin = (input?.value || '').trim();
  errorBox.hidden = true;
  if (!/^\d{4,8}$/.test(pin)) {
    errorBox.textContent = 'The PIN must be 4 to 8 digits.';
    errorBox.hidden = false;
    return;
  }
  try {
    if (state.info && state.info.pin_required) {
      await api.post('/api/session', { pin });
    } else {
      await api.post('/api/settings/pin', { pin });
      await api.post('/api/session', { pin });
    }
    await refreshCore();
    navigate('library');
  } catch (error) {
    errorBox.textContent = describeError(error);
    errorBox.hidden = false;
    input.value = '';
    input.focus();
  }
}

async function logout() {
  try {
    await api.del('/api/session');
  } catch {
    /* the cookie is gone either way */
  }
  state.adminUnlocked = false;
  navigate('kid');
  await refreshCore();
}

// ------------------------------------------------------------------ library

async function renderLibrary(main) {
  main.append(el('p', { class: 'muted', text: 'Loading the library…' }));
  try {
    const [listing, tree, playlists] = await Promise.all([
      api.get('/api/library', { query: { path: state.libraryPath } }),
      api.get('/api/library/tree'),
      api.get('/api/library/playlists'),
    ]);
    state.tree = tree.folders || [];
    state.playlists = playlists.playlists || [];
    main.replaceChildren();
    main.append(buildLibrary(listing));
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' },
      el('h2', { text: 'The library could not be loaded' }),
      el('p', { class: 'muted', text: describeError(error) }),
      el('button', { class: 'button', text: 'Try again', onclick: () => render() })));
  }
}

function crumbs(path) {
  const parts = path ? path.split('/') : [];
  const nodes = [el('button', { class: 'crumb', text: 'Music', onclick: () => openFolder('') })];
  let current = '';
  for (const part of parts) {
    current = current ? `${current}/${part}` : part;
    const target = current;
    nodes.push(el('span', { class: 'crumb-sep', text: '/' }));
    nodes.push(el('button', { class: 'crumb', text: part, onclick: () => openFolder(target) }));
  }
  return el('div', { class: 'crumbs' }, nodes);
}

function openFolder(path) {
  state.libraryPath = path;
  render();
}

function buildLibrary(listing) {
  const wrapper = el('div', { class: 'stack' });
  wrapper.append(crumbs(listing.path === '.' ? '' : listing.path));

  const panel = el('div', { id: 'play-panel-slot' });
  wrapper.append(panel);
  buildPlayPanel().then((node) => panel.replaceWith(node)).catch(() => panel.remove());

  const actions = el('div', { class: 'row wrap gap' },
    el('button', { class: 'button', text: 'New folder', onclick: newFolder }),
    el('button', { class: 'button', text: 'Upload music', onclick: () => $('#upload-input')?.click() }),
    el('button', { class: 'button ghost', text: 'Rescan', onclick: rescanNow }));
  wrapper.append(actions);

  // Upload zone: drag and drop or the file picker, several files at a time.
  const drop = el('div', { class: 'dropzone', id: 'dropzone', tabindex: '0',
    onclick: () => $('#upload-input')?.click() },
    el('strong', { text: 'Drop music here' }),
    el('span', { class: 'muted', text: 'or tap to choose files — mp3, flac, ogg, m4a, wav' }));
  const input = el('input', {
    id: 'upload-input', type: 'file', multiple: true, accept: 'audio/*,.m3u',
    class: 'hidden', onchange: (event) => uploadFiles(Array.from(event.target.files || [])) });
  const progress = el('div', { class: 'upload-progress', id: 'upload-progress', hidden: true },
    el('div', { class: 'bar' }, el('div', { class: 'fill', id: 'upload-fill' })),
    el('div', { class: 'mono', id: 'upload-label', text: '' }));
  wrapper.append(drop, input, progress);

  for (const handler of ['dragenter', 'dragover']) {
    drop.addEventListener(handler, (event) => { event.preventDefault(); drop.classList.add('over'); });
  }
  for (const handler of ['dragleave', 'drop']) {
    drop.addEventListener(handler, () => drop.classList.remove('over'));
  }
  drop.addEventListener('drop', (event) => {
    event.preventDefault();
    const files = Array.from(event.dataTransfer?.files || []);
    if (files.length) uploadFiles(files);
  });

  if (state.libraryPath === '' && (listing.files || []).length) {
    wrapper.append(el('div', { class: 'card warn-card' },
      el('strong', { text: 'These files sit in the top level' }),
      el('p', { class: 'muted', text: 'A card is assigned to a folder, so put these files into a folder to use them on a card.' })));
  }

  const list = el('ul', { class: 'listing' });
  for (const folder of listing.folders || []) {
    list.append(el('li', {},
      el('button', { class: 'entry folder', onclick: () => openFolder(folder.path) },
        el('span', { class: 'icon', text: '📁' }),
        el('span', { class: 'name', text: folder.name })),
      el('div', { class: 'row gap small' },
        el('button', { class: 'icon-button play', title: 'Play this folder', 'aria-label': `Play ${folder.name}`, text: '▶', onclick: () => playSource('folder', folder.path, folder.name) }),
        el('button', { class: 'icon-button', title: 'Rename', 'aria-label': `Rename ${folder.name}`, text: '✎', onclick: () => renameEntry(folder) }),
        el('button', { class: 'icon-button', title: 'Move', 'aria-label': `Move ${folder.name}`, text: '➜', onclick: () => moveEntry(folder) }),
        el('button', { class: 'icon-button danger', title: 'Delete', 'aria-label': `Delete ${folder.name}`, text: '🗑', onclick: () => deleteEntry(folder) }))));
  }
  for (const file of listing.files || []) {
    list.append(el('li', {},
      el('div', { class: 'entry file' },
        el('span', { class: 'icon', text: '🎵' }),
        el('span', { class: 'name', text: file.name }),
        el('span', { class: 'muted small', text: formatBytes(file.size) })),
      el('div', { class: 'row gap small' },
        el('button', { class: 'icon-button play', title: 'Play this track', 'aria-label': `Play ${file.name}`, text: '▶', onclick: () => playSource('file', file.path, file.name) }),
        el('button', { class: 'icon-button', title: 'Rename', 'aria-label': `Rename ${file.name}`, text: '✎', onclick: () => renameEntry(file) }),
        el('button', { class: 'icon-button', title: 'Move', 'aria-label': `Move ${file.name}`, text: '➜', onclick: () => moveEntry(file) }),
        el('button', { class: 'icon-button danger', title: 'Delete', 'aria-label': `Delete ${file.name}`, text: '🗑', onclick: () => deleteEntry(file) }))));
  }
  if (!list.children.length) {
    list.append(el('li', { class: 'empty', text: 'This folder is empty. Upload music or make a subfolder.' }));
  }
  wrapper.append(el('div', { class: 'card' }, list));

  if (state.playlists.length) {
    wrapper.append(el('div', { class: 'card' },
      el('h2', { text: 'Playlists' }),
      el('ul', { class: 'listing' }, state.playlists.map((item) => el('li', {},
        el('div', { class: 'entry file' },
          el('span', { class: 'icon', text: '📃' }),
          el('span', { class: 'name', text: item.name }),
          el('span', { class: 'muted small', text: `${item.tracks} tracks` })),
        el('div', { class: 'row gap small' },
          el('button', { class: 'icon-button play', title: 'Play this playlist', 'aria-label': `Play ${item.name}`, text: '▶', onclick: () => playSource('playlist', item.path || item.name, item.name) })))))));
  }
  return wrapper;
}

/**
 * Play a folder, playlist or file on the box's own speaker.
 * This is how a parent checks the audio output without a card: no card is
 * touched, so a child's saved position stays where it was.
 */
async function playSource(kind, target, label) {
  if (!target) {
    toast('Pick something to play first', 'error');
    return;
  }
  const name = label || target;
  try {
    const answer = await api.post('/api/player/play-source', { kind, target, label: name });
    const count = answer.tracks === 1 ? '1 track' : `${answer.tracks} tracks`;
    toast(`Playing ${name} (${count})`, 'info');
    state.lastPlayed = { kind, target, label: name, at: Date.now() };
    render();
  } catch (error) {
    toast(`Could not play ${name}: ${describeError(error)}`, 'error', 8000);
  }
}

/** The "does the speaker work?" panel: pick anything and press Play. */
async function buildPlayPanel() {
  let data;
  try {
    data = await api.get('/api/player/audio');
  } catch (error) {
    return el('div', { class: 'card' },
      el('h2', { text: 'Play something' }),
      el('p', { class: 'muted small', text: `The list of folders could not be loaded: ${describeError(error)}` }));
  }
  const folders = data.folders || [];
  const files = data.files || [];
  const playlists = data.playlists || [];

  if (!folders.length && !files.length && !playlists.length) {
    return el('div', { class: 'card' },
      el('h2', { text: 'Play something' }),
      el('p', { class: 'muted small', text: 'There is no music yet. Upload some below, then come back to test the speaker.' }));
  }

  const select = el('select', { class: 'input', id: 'play-source' });
  if (playlists.length) {
    select.append(el('optgroup', { label: 'Playlists' }, playlists.map((item) =>
      el('option', { value: `playlist|${item.path || item.name}`, text: `📃 ${item.name} (${item.tracks} tracks)` }))));
  }
  if (folders.length) {
    select.append(el('optgroup', { label: 'Folders' }, folders.map((folder) =>
      el('option', { value: `folder|${folder.path}`, text: `📁 ${folder.path}` }))));
  }
  if (files.length) {
    select.append(el('optgroup', { label: 'Single tracks (top level)' }, files.map((file) =>
      el('option', { value: `file|${file.path}`, text: `🎵 ${file.name}` }))));
  }

  const go = () => {
    const [kind, ...rest] = String(select.value || '').split('|');
    const target = rest.join('|');
    const label = kind === 'playlist'
      ? (playlists.find((item) => (item.path || item.name) === target) || {}).name
      : target.split('/').pop();
    playSource(kind, target, label);
  };

  const last = state.lastPlayed;
  return el('div', { class: 'card stack', id: 'play-panel' },
    el('h2', { text: 'Play something' }),
    el('p', { class: 'muted small', text: 'Pick music and press Play to check the speaker. Cards are not changed by this.' }),
    el('div', { class: 'row wrap gap' },
      el('label', { class: 'field grow' }, el('span', { text: 'Music' }), select),
      el('button', { class: 'button primary', text: '▶ Play', onclick: go })),
    last ? el('p', { class: 'muted small', text: `Last played from here: ${last.label}` }) : null);
}

async function uploadFiles(files) {
  if (!files.length) return;
  const progress = $('#upload-progress');
  const fill = $('#upload-fill');
  const label = $('#upload-label');
  if (progress) progress.hidden = false;
  let done = 0;
  let failed = 0;
  for (const file of files) {
    const form = new FormData();
    form.append('files', file, file.name);
    if (label) label.textContent = `${done + failed + 1} of ${files.length}: ${file.name}`;
    try {
      await api.form('/api/library/upload', form, { query: { path: state.libraryPath } });
      done += 1;
    } catch (error) {
      failed += 1;
      toast(`${file.name}: ${describeError(error)}`, 'error', 7000);
    }
    if (fill) fill.style.width = `${Math.round(((done + failed) / files.length) * 100)}%`;
  }
  if (label) label.textContent = failed
    ? `${done} uploaded, ${failed} failed`
    : `${done} file${done === 1 ? '' : 's'} uploaded`;
  toast(failed ? `${failed} file(s) could not be uploaded` : 'Upload finished — updating the music index', failed ? 'error' : 'info');
  await watchRescan();
  const input = $('#upload-input');
  if (input) input.value = '';
  render();
}

/** Trigger a rescan and poll its progress until it is done. */
async function watchRescan() {
  try {
    await api.post('/api/library/rescan', {});
  } catch (error) {
    toast(describeError(error), 'error');
    return;
  }
  const label = $('#upload-label');
  for (let i = 0; i < 60; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 700));
    let status;
    try {
      status = await api.get('/api/library/rescan');
    } catch {
      return;
    }
    if (label) {
      const songs = status.songs !== undefined ? ` (${status.songs} tracks in the index)` : '';
      label.textContent = `Updating the music index… ${status.state}${songs}`;
    }
    if (status.state === 'idle' || status.state === 'finished') {
      if (label) label.textContent = 'Music index updated';
      return;
    }
  }
}

async function rescanNow() {
  toast('Updating the music index…', 'info');
  await watchRescan();
  render();
}

function askText(title, value, hint) {
  return new Promise((resolve) => {
    const dialog = el('dialog', { class: 'dialog' },
      el('form', { method: 'dialog', class: 'stack' },
        el('h2', { text: title }),
        hint ? el('p', { class: 'muted', text: hint }) : null,
        el('input', { class: 'text-input', value: value || '', 'aria-label': title }),
        el('div', { class: 'row gap end' },
          el('button', { class: 'button ghost', value: 'cancel', text: 'Cancel' }),
          el('button', { class: 'button primary', value: 'ok', text: 'Save' }))));
    document.body.append(dialog);
    dialog.addEventListener('close', () => {
      const input = $('input', dialog);
      const accepted = dialog.returnValue === 'ok';
      resolve(accepted ? input.value.trim() : null);
      dialog.remove();
    });
    dialog.showModal();
    setTimeout(() => $('input', dialog)?.select(), 30);
  });
}

/**
 * A modal built the same way as the other dialogs here: a <dialog> holding a
 * <form method="dialog">, so Escape closes it and buttons carry a value.
 * actions: [{ label, class, onclick }] - onclick runs, then the dialog closes
 * unless it calls event.preventDefault().
 */
function openDialog({ title, body, actions }) {
  const buttons = (actions || []).map((action) => {
    const node = el('button', { class: action.class || 'button', type: 'button', text: action.label });
    node.addEventListener('click', (event) => {
      if (action.onclick) action.onclick(event);
      if (!event.defaultPrevented) node.closest('dialog')?.close();
    });
    return node;
  });
  const dialog = el('dialog', { class: 'dialog wide' },
    el('form', { method: 'dialog', class: 'stack' },
      el('h2', { text: title }),
      body,
      el('div', { class: 'row gap end' }, buttons)));
  document.body.append(dialog);
  dialog.addEventListener('close', () => dialog.remove());
  dialog.showModal();
  return dialog;
}

function closeDialog() {
  const open = document.querySelector('dialog[open]');
  if (open) open.close();
}

function askChoice(title, options, hint) {
  return new Promise((resolve) => {
    const select = el('select', { class: 'text-input', 'aria-label': title },
      options.map((option) => el('option', { value: option.value, text: option.label })));
    const dialog = el('dialog', { class: 'dialog' },
      el('form', { method: 'dialog', class: 'stack' },
        el('h2', { text: title }),
        hint ? el('p', { class: 'muted', text: hint }) : null,
        select,
        el('div', { class: 'row gap end' },
          el('button', { class: 'button ghost', value: 'cancel', text: 'Cancel' }),
          el('button', { class: 'button primary', value: 'ok', text: 'OK' }))));
    document.body.append(dialog);
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'ok' ? select.value : null);
      dialog.remove();
    });
    dialog.showModal();
  });
}

async function newFolder() {
  const name = await askText('New folder', '', 'Inside the current folder. Use a name a child can recognise.');
  if (!name) return;
  try {
    await api.post('/api/library/folder', { parent: state.libraryPath, name });
    toast('Folder created', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

async function renameEntry(entry) {
  const name = await askText('Rename', entry.name);
  if (!name || name === entry.name) return;
  try {
    await api.post('/api/library/rename', { path: entry.path, name });
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

async function moveEntry(entry) {
  const options = [{ value: '', label: '/ (top level)' }].concat(
    state.tree.filter((folder) => folder.path && folder.path !== entry.path)
      .map((folder) => ({ value: folder.path, label: `${'—'.repeat(folder.depth || 0)} ${folder.name}` })));
  const destination = await askChoice('Move to', options, 'Choose the destination folder.');
  if (destination === null) return;
  try {
    await api.post('/api/library/move', { path: entry.path, destination });
    toast('Moved', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

async function deleteEntry(entry) {
  const ok = await confirmDialog('Delete?', `"${entry.name}" will be removed from the box. This cannot be undone.`, 'Delete');
  if (!ok) return;
  try {
    await api.post('/api/library/delete', { path: entry.path, confirm: true });
    toast('Deleted', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

function confirmDialog(title, message, confirmLabel = 'OK') {
  return new Promise((resolve) => {
    const dialog = el('dialog', { class: 'dialog' },
      el('form', { method: 'dialog', class: 'stack' },
        el('h2', { text: title }),
        el('p', { text: message }),
        el('div', { class: 'row gap end' },
          el('button', { class: 'button ghost', value: 'cancel', text: 'Cancel' }),
          el('button', { class: 'button danger', value: 'ok', text: confirmLabel }))));
    document.body.append(dialog);
    dialog.addEventListener('close', () => {
      resolve(dialog.returnValue === 'ok');
      dialog.remove();
    });
    dialog.showModal();
  });
}

// -------------------------------------------------------------------- cards

const ACTION_LABELS = {
  volume_up: 'Volume up', volume_down: 'Volume down', play_pause: 'Start / Pause',
  next_track: 'Next track', previous_track: 'Previous track', shuffle: 'Shuffle', repeat: 'Repeat',
};
const ACTION_KIND_LIST = ['volume_up', 'volume_down', 'play_pause', 'next_track', 'previous_track', 'shuffle', 'repeat'];
/** What each action card does, in one line - used in the dialog and on the row. */
const ACTION_HELP = {
  volume_up: 'Turns the volume up every time it is swiped. It needs no music of its own.',
  volume_down: 'Turns the volume down every time it is swiped. It needs no music of its own.',
  play_pause: 'Starts and pauses whatever is playing. It needs no music of its own.',
  next_track: 'Skips to the next track. It needs no music of its own.',
  previous_track: 'Goes back to the previous track. It needs no music of its own.',
  shuffle: 'Switches shuffle on and off. It needs no music of its own.',
  repeat: 'Switches repeat on and off. It needs no music of its own.',
};
const KIND_LABELS = { folder: 'Music folder', playlist: 'Playlist', radio: 'Web radio', podcast: 'Podcast', ...ACTION_LABELS };
/** One line describing what an action card does. */
function actionDescription(card) {
  const step = card.volume_step || 10;
  if (card.kind === 'volume_up') return `Swiping this card turns the volume up by ${step}%.`;
  if (card.kind === 'volume_down') return `Swiping this card turns the volume down by ${step}%.`;
  if (card.kind === 'play_pause') return 'Swiping this card starts and pauses what is playing.';
  if (card.kind === 'next_track') return 'Swiping this card skips to the next track.';
  if (card.kind === 'previous_track') return 'Swiping this card goes back to the previous track.';
  if (card.kind === 'shuffle') return 'Swiping this card switches shuffle on and off.';
  if (card.kind === 'repeat') return 'Swiping this card switches repeat on and off.';
  return '';
}

const MODE_LABELS = { swipe: 'Swipe to start', hold: 'Hold on the box', hold_restart: 'Hold, restart track' };
const RESUME_LABELS = { restart: 'Start from the beginning', resume: 'Continue where it stopped' };
const SECOND_LABELS = { toggle_pause: 'Pause / continue', restart: 'Start again', next_track: 'Next track', ignore: 'Do nothing' };

async function renderCards(main) {
  main.append(el('p', { class: 'muted', text: 'Loading cards…' }));
  try {
    const [cards, last] = await Promise.all([api.get('/api/cards'), api.get('/api/cards/last')]);
    state.cards = cards.cards || [];
    state.lastUid = last.uid || state.lastUid;
    main.replaceChildren();
    main.append(buildLastCard(), buildCardList());
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' },
      el('h2', { text: 'Cards could not be loaded' }),
      el('p', { class: 'muted', text: describeError(error) }),
      el('button', { class: 'button', text: 'Try again', onclick: () => render() })));
  }
}

function buildLastCard() {
  const uid = state.lastUid;
  const known = uid ? state.cards.find((card) => card.uid === uid) : null;
  const unassigned = state.recentUids.filter((item) => !state.cards.some((card) => card.uid === item));

  const body = el('div', { class: 'stack' },
    el('div', { class: 'big-uid mono', text: uid || 'No card scanned yet' }),
    el('p', { class: 'muted', text: uid
      ? (known ? `Assigned to: ${known.title || known.target}` : 'This card has no content yet.')
      : 'Swipe a card on the reader and it appears here, ready to add.' }));

  // The main way to add a card: swipe, then press this.
  body.append(el('div', { class: 'row wrap gap' },
    el('button', {
      class: 'button primary',
      text: uid && !known ? 'Add this card' : 'Add a card',
      onclick: () => addCardDialog(uid && !known ? uid : ''),
    }),
    el('button', {
      class: 'button',
      text: 'Waiting for a card…',
      onclick: (event) => watchForCard(event.currentTarget),
    })));

  if (uid) {
    body.append(el('div', { class: 'row wrap gap' },
      el('button', { class: 'button', text: known ? 'Change content' : 'Assign to a folder', onclick: () => assignCard(uid) }),
      known ? el('button', { class: 'button', text: 'Edit card', onclick: () => editCard(known) }) : null,
      known ? el('button', { class: 'button danger ghost', text: 'Delete card', onclick: () => removeCard(uid) }) : null,
      el('button', { class: 'button ghost', text: 'Refresh', onclick: () => render() })));
  }

  if (unassigned.length) {
    const list = el('ul', { class: 'listing' });
    for (const item of unassigned) {
      list.append(el('li', { class: 'card-row' },
        el('div', { class: 'card-main' },
          el('div', { class: 'mono', text: item }),
          el('div', { class: 'muted small', text: 'Seen on the reader, not added yet' })),
        el('button', { class: 'button small primary', text: 'Add', onclick: () => addCardDialog(item) })));
    }
    body.append(el('h3', { class: 'spaced', text: 'Cards seen but not added' }), list);
  }

  return el('div', { class: 'card highlight' },
    el('h2', { text: 'Add a card' }),
    el('p', { class: 'muted', text: 'Swipe a card, then give it music.' }),
    body);
}

/**
 * Turn the "Waiting for a card…" button into a live prompt: the moment the
 * reader reports a UID that is not in the library yet, offer to add it.
 */
function watchForCard(buttonEl) {
  const started = state.scanTick;
  const original = buttonEl.textContent;
  buttonEl.textContent = 'Waiting for a card… (tap to cancel)';
  buttonEl.classList.add('primary');
  const stop = () => {
    clearInterval(timer);
    buttonEl.textContent = original;
    buttonEl.classList.remove('primary');
    buttonEl.onclick = () => watchForCard(buttonEl);
  };
  const timer = setInterval(() => {
    if (state.scanTick === started) return;
    const uid = state.lastUid;
    const known = uid && state.cards.some((card) => card.uid === uid);
    stop();
    if (!uid) return;
    if (known) {
      toast(`Card ${uid} is already added.`, 'info');
      return;
    }
    addCardDialog(uid);
  }, 400);
  buttonEl.onclick = stop;
  setTimeout(stop, 60000);
}

/**
 * Create a card: the UID (typed, or filled in from a swipe), what it plays,
 * and a name. Uses only the existing PUT /api/cards/{uid}.
 */
async function addCardDialog(presetUid = '') {
  let folders = [];
  let playlists = [];
  try {
    folders = await folderOptions();
    playlists = (await api.get('/api/library/playlists')).playlists || [];
  } catch (error) {
    toast(describeError(error), 'error');
    return;
  }

  const uidInput = el('input', {
    class: 'text-input mono', id: 'add-uid', value: presetUid || state.lastUid || '',
    placeholder: 'A1B2C3D4', autocomplete: 'off', 'aria-label': 'Card ID',
  });
  const uidHint = el('p', { class: 'muted small', text: 'Swipe the card on the reader and the ID fills in by itself, or type it.' });

  const kindSelect = el('select', { class: 'text-input', id: 'add-kind', 'aria-label': 'What the card plays' },
    [['folder', 'Music folder'], ['playlist', 'Playlist'], ['radio', 'Web radio'], ['podcast', 'Podcast'],
      ['volume_up', 'Volume up (no music)'], ['volume_down', 'Volume down (no music)'],
      ['play_pause', 'Start / Pause (no music)'], ['next_track', 'Next track (no music)'],
      ['previous_track', 'Previous track (no music)'], ['shuffle', 'Shuffle on / off (no music)'],
      ['repeat', 'Repeat on / off (no music)']]
      .map(([value, label]) => el('option', { value, text: label })));

  // Only a volume card has a step; it is hidden for every other kind.
  const stepSelect = el('select', { class: 'text-input', id: 'add-step', 'aria-label': 'Volume change per swipe' },
    [[5, '5%'], [10, '10% (recommended)'], [15, '15%'], [20, '20%'], [25, '25%']]
      .map(([value, label]) => el('option', { value: String(value), text: label })));
  stepSelect.value = '10';
  const stepWrap = labeled('Each swipe changes the volume by', stepSelect);
  stepWrap.hidden = true;

  const folderSelect = el('select', { class: 'text-input', id: 'add-folder', 'aria-label': 'Folder' },
    folders.map((folder) => el('option', {
      value: folder.value,
      text: folder.value === '' ? '/ (the whole music library)' : `${'—'.repeat(Math.max(0, folder.depth - 1))} ${folder.label}`,
    })));
  const playlistSelect = el('select', { class: 'text-input', id: 'add-playlist', 'aria-label': 'Playlist' },
    playlists.map((item) => el('option', { value: item.path || item.name, text: item.name || item.path })));
  const urlInput = el('input', { class: 'text-input', id: 'add-url', placeholder: 'https://stream.example.com/live.mp3', 'aria-label': 'Stream or feed URL' });
  const targetWrap = el('div', { class: 'stack' }, labeled('Folder', folderSelect));

  const titleInput = el('input', { class: 'text-input', id: 'add-title', placeholder: 'Peppa', 'aria-label': 'Name shown on the screen' });
  const resumeSelect = el('select', { class: 'text-input', id: 'add-resume', 'aria-label': 'Where to start' },
    [['restart', 'Start from the beginning (music)'], ['resume', 'Continue where it stopped (audiobooks, podcasts)']]
      .map(([value, label]) => el('option', { value, text: label })));
  const modeSelect = el('select', { class: 'text-input', id: 'add-mode', 'aria-label': 'Card behaviour' },
    [['swipe', 'Swipe to start (keeps playing)'], ['hold', 'Play only while the card is on the box'], ['hold_restart', 'Hold, and restart the track when put back']]
      .map(([value, label]) => el('option', { value, text: label })));
  const resumeWrap = labeled('Where to start', resumeSelect);
  const modeWrap = labeled('When the card comes off the box', modeSelect);

  const ACTION_KINDS = ACTION_KIND_LIST;
  const renderTarget = () => {
    const kind = kindSelect.value;
    targetWrap.replaceChildren();
    const isAction = ACTION_KINDS.includes(kind);
    stepWrap.hidden = !(kind === 'volume_up' || kind === 'volume_down');
    // An action card has no source and no play settings, so hide what it ignores.
    resumeWrap.hidden = isAction;
    modeWrap.hidden = isAction;
    if (isAction) {
      targetWrap.append(el('p', { class: 'muted small', text: ACTION_HELP[kind] || '' }));
    } else if (kind === 'folder') {
      targetWrap.append(folders.length ? labeled('Folder', folderSelect)
        : el('p', { class: 'warn-card small', text: 'The library has no folders yet. Create one on the Library page first.' }));
    } else if (kind === 'playlist') {
      targetWrap.append(playlists.length ? labeled('Playlist', playlistSelect)
        : el('p', { class: 'warn-card small', text: 'There are no playlists yet. Create one on the Library page.' }));
    } else {
      targetWrap.append(labeled(kind === 'radio' ? 'Stream URL' : 'Podcast feed URL', urlInput));
    }
    if (kind === 'podcast') resumeSelect.value = 'resume';
  };
  kindSelect.addEventListener('change', renderTarget);
  renderTarget();

  // A swipe while this dialog is open fills the ID in.
  const watch = setInterval(() => {
    if (state.scanTick && !uidInput.value.trim()) {
      uidInput.value = state.lastUid || '';
      uidHint.textContent = `Filled in from the reader: ${uidInput.value}`;
    }
  }, 500);

  const save = async () => {
    const uid = uidInput.value.trim().toUpperCase();
    const kind = kindSelect.value;
    const isAction = ['volume_up', 'volume_down', 'play_pause'].includes(kind);
    let target = '';
    if (isAction) target = '';
    else if (kind === 'folder') target = folderSelect.value || '';
    else if (kind === 'playlist') target = playlistSelect.value || '';
    else target = urlInput.value.trim();
    if (!uid) {
      uidHint.textContent = 'A card ID is needed. Swipe the card, or type the ID from Test mode.';
      uidInput.focus();
      return;
    }
    if (!target && !isAction) {
      targetWrap.append(el('p', { class: 'error small', text: kind === 'folder'
        ? 'Pick a folder (or create one on the Library page).'
        : kind === 'playlist' ? 'Pick a playlist.' : 'Paste the stream or feed address.' }));
      return;
    }
    try {
      const body = {
        kind,
        target,
        title: titleInput.value.trim() || (isAction
          ? ACTION_LABELS[kind]
          : (target.split('/').filter(Boolean).pop() || uid)),
      };
      if (isAction) {
        if (kind !== 'play_pause') body.volume_step = Number(stepSelect.value);
      } else {
        body.mode = modeSelect.value;
        body.resume = resumeSelect.value;
        body.second_swipe = 'toggle_pause';
      }
      await api.put(`/api/cards/${uid}`, body);
      clearInterval(watch);
      closeDialog();
      toast(`Card ${uid} added`, 'info');
      render();
    } catch (error) {
      // Keep the dialog open so the user can fix the input.
      targetWrap.append(el('p', { class: 'error small', text: describeError(error) }));
    }
  };

  openDialog({
    title: 'Add a card',
    body: el('div', { class: 'stack' },
      labeled('Card ID', uidInput), uidHint,
      labeled('What it plays', kindSelect), targetWrap,
      labeled('Name on the screen', titleInput),
      resumeWrap,
      modeWrap,
      stepWrap),
    actions: [
      { label: 'Cancel', class: 'button ghost', onclick: () => { clearInterval(watch); closeDialog(); } },
      { label: 'Add card', class: 'button primary', onclick: save },
    ],
  });
  uidInput.focus();
}

function buildCardList() {
  const list = el('ul', { class: 'listing' });
  for (const card of state.cards) {
    const warnings = card.warnings || [];
    list.append(el('li', { class: 'card-row' },
      el('div', { class: 'card-main' },
        el('div', { class: 'row between' },
          el('strong', { text: card.title || card.target || card.uid }),
          el('span', { class: 'chip', text: KIND_LABELS[card.kind] || card.kind })),
        el('div', { class: 'muted small mono', text: card.uid }),
        el('div', { class: 'muted small', text: card.is_action
          ? actionDescription(card)
          : `${MODE_LABELS[card.mode] || card.mode} · ${RESUME_LABELS[card.resume] || card.resume} · 2nd swipe: ${SECOND_LABELS[card.second_swipe] || card.second_swipe}${card.shuffle ? ' · shuffle' : ''}${card.repeat ? ' · repeat' : ''}` }),
        card.progress && (card.progress.position || card.progress.track_index)
          ? el('div', { class: 'muted small', text: `Saved: track ${(card.progress.track_index || 0) + 1}, ${formatTime(card.progress.position)}` })
          : null,
        card.target_problem ? el('div', { class: 'warn-card small', text: `⚠ ${card.target_problem} — edit the card to fix it.` }) : null,
        warnings.length ? el('div', { class: 'warn-card small' }, warnings.map((warning) => el('div', { text: warning.message }))) : null),
      el('div', { class: 'row gap small' },
        el('button', { class: 'button small', text: 'Edit', onclick: () => editCard(card) }),
        el('button', { class: 'icon-button danger', title: 'Delete', 'aria-label': `Delete card ${card.uid}`, text: '🗑', onclick: () => removeCard(card.uid) }))));
  }
  if (!list.children.length) {
    list.append(el('li', { class: 'empty', text: 'No cards yet. Use “Add a card” above: swipe the card on the reader, or type its ID.' }));
  }
  return el('div', { class: 'card' }, el('h2', { text: `Cards (${state.cards.length})` }), list);
}

/** The folder picker: always populated from the real library tree. */
async function folderOptions() {
  const data = await api.get('/api/library/tree');
  state.tree = data.folders || [];
  return state.tree.map((folder) => ({
    value: folder.path,
    label: folder.path === '' ? '/ (the whole music library)' : `${'—'.repeat(Math.max(0, folder.depth - 1))} ${folder.name}`,
  }));
}

async function assignCard(uid) {
  let options;
  try {
    options = await folderOptions();
  } catch (error) {
    toast(describeError(error), 'error');
    return;
  }
  if (options.length <= 1) {
    toast('The library has no folders yet — create one on the Library page first.', 'error', 6000);
    navigate('library');
    return;
  }
  const target = await askChoice('Assign this card to a folder', options,
    'A card plays everything inside the folder you pick.');
  if (!target) return;
  const folder = state.tree.find((item) => item.path === target);
  try {
    await api.put(`/api/cards/${uid}`, {
      kind: 'folder', target, title: folder ? folder.name : target,
      mode: 'swipe', resume: 'restart', second_swipe: 'toggle_pause',
    });
    toast('Card assigned', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

async function editCard(card) {
  const uid = card.uid;
  let folders = [];
  let playlists = [];
  try {
    folders = await folderOptions();
    playlists = (await api.get('/api/library/playlists')).playlists || [];
  } catch (error) {
    toast(describeError(error), 'error');
    return;
  }

  // An action card's kind is its whole job, so it is chosen here too - a card
  // that was saved as "volume up" can be turned into a "next track" card.
  const kindSelect = el('select', { class: 'text-input', id: 'card-kind', 'aria-label': 'Kind of content' },
    Object.entries(KIND_LABELS).map(([value, label]) => el('option', { value, text: label, selected: card.kind === value })));
  const targetWrap = el('div', { class: 'stack' });
  const warningBox = el('div', { class: 'warn-card small', hidden: true });
  const titleInput = el('input', { class: 'text-input', value: card.title || '', 'aria-label': 'Name shown on the screen', placeholder: 'Name, e.g. Peppa' });
  const modeSelect = selectFrom(MODE_LABELS, card.mode, 'Card behaviour');
  const resumeSelect = selectFrom(RESUME_LABELS, card.resume, 'Where to start');
  const secondSelect = selectFrom(SECOND_LABELS, card.second_swipe, 'Second swipe');
  const shuffleBox = el('input', { type: 'checkbox', checked: !!card.shuffle, id: 'card-shuffle' });
  const repeatBox = el('input', { type: 'checkbox', checked: !!card.repeat, id: 'card-repeat' });
  const stepSelect = el('select', { class: 'text-input', 'aria-label': 'Volume change per swipe' },
    [[5, '5%'], [10, '10%'], [15, '15%'], [20, '20%'], [25, '25%']]
      .map(([value, label]) => el('option', { value: String(value), text: label, selected: (card.volume_step || 10) === value })));
  const stepWrap = labeled('Each swipe changes the volume by', stepSelect);
  const modeWrap = labeled('When the card is put on', modeSelect);
  const resumeWrap = labeled('Where to start', resumeSelect);
  const secondWrap = labeled('Second swipe', secondSelect);
  const playOptions = el('div', { class: 'row wrap gap' },
    el('label', { class: 'check', for: 'card-shuffle' }, shuffleBox, ' Shuffle'),
    el('label', { class: 'check', for: 'card-repeat' }, repeatBox, ' Repeat'));

  function drawTarget() {
    const kind = kindSelect.value;
    targetWrap.replaceChildren();
    const isAction = ACTION_KIND_LIST.includes(kind);
    stepWrap.hidden = !(kind === 'volume_up' || kind === 'volume_down');
    modeWrap.hidden = isAction;
    resumeWrap.hidden = isAction;
    secondWrap.hidden = isAction;
    playOptions.hidden = isAction;
    if (isAction) {
      targetWrap.append(el('p', { class: 'muted small', text: actionDescription({ kind, volume_step: Number(stepSelect.value) }) }));
      checkWarnings();
      return;
    }
    if (kind === 'folder') {
      targetWrap.append(labeled('Folder', el('select', { class: 'text-input', id: 'card-target' },
        folders.map((folder) => el('option', { value: folder.value, text: folder.label, selected: folder.value === card.target })))));
    } else if (kind === 'playlist') {
      targetWrap.append(labeled('Playlist', el('select', { class: 'text-input', id: 'card-target' },
        playlists.length
          ? playlists.map((item) => el('option', { value: item.path, text: `${item.name} (${item.tracks} tracks)`, selected: item.path === card.target }))
          : [el('option', { value: '', text: 'No playlists yet — add .m3u files on the box' })])));
    } else if (kind === 'radio') {
      targetWrap.append(labeled('Stream address', el('input', { class: 'text-input', id: 'card-target', type: 'url',
        placeholder: 'https://example.org/stream.mp3', value: kind === card.kind ? card.target : '' })));
    } else {
      targetWrap.append(labeled('Podcast feed address', el('input', { class: 'text-input', id: 'card-target', type: 'url',
        placeholder: 'https://example.org/feed.rss', value: kind === card.kind ? card.target : '' })));
    }
    checkWarnings();
  }

  function checkWarnings() {
    const messages = [];
    if (resumeSelect.value === 'resume' && secondSelect.value === 'restart') {
      messages.push('This card continues where it stopped, but the second swipe starts it again — the second swipe will look like it does nothing. Choose "Pause / continue" or "Next track" instead.');
    }
    if (modeSelect.value === 'hold_restart' && resumeSelect.value === 'resume') {
      messages.push('"Hold, restart track" rewinds the track when the card is lifted, which undoes "Continue where it stopped". Pick one.');
    }
    if ((kindSelect.value === 'radio' || kindSelect.value === 'podcast') && resumeSelect.value === 'resume') {
      messages.push('A live stream has no position to continue — "Continue where it stopped" is ignored.');
    }
    warningBox.replaceChildren(...messages.map((text) => el('div', { text })));
    warningBox.hidden = messages.length === 0;
  }

  kindSelect.addEventListener('change', drawTarget);
  resumeSelect.addEventListener('change', checkWarnings);
  modeSelect.addEventListener('change', checkWarnings);
  secondSelect.addEventListener('change', checkWarnings);
  drawTarget();

  const dialog = el('dialog', { class: 'dialog wide' },
    el('form', { method: 'dialog', class: 'stack' },
      el('h2', { text: `Card ${uid}` }),
      labeled('Name', titleInput),
      labeled('Content', kindSelect),
      targetWrap,
      modeWrap,
      resumeWrap,
      secondWrap,
      stepWrap,
      playOptions,
      warningBox,
      el('div', { class: 'row gap end' },
        el('button', { class: 'button ghost', value: 'cancel', text: 'Cancel' }),
        el('button', { class: 'button primary', value: 'ok', text: 'Save card' }))));
  document.body.append(dialog);
  dialog.addEventListener('close', async () => {
    const accepted = dialog.returnValue === 'ok';
    const kind = kindSelect.value;
    const isAction = ACTION_KIND_LIST.includes(kind);
    const payload = {
      kind,
      target: isAction ? '' : ($('#card-target', dialog)?.value || '').trim(),
      title: titleInput.value.trim() || (isAction ? ACTION_LABELS[kind] : ''),
    };
    if (isAction) {
      if (kind !== 'play_pause') payload.volume_step = Number(stepSelect.value);
    } else {
      payload.mode = modeSelect.value;
      payload.resume = resumeSelect.value;
      payload.second_swipe = secondSelect.value;
      payload.shuffle = shuffleBox.checked;
      payload.repeat = repeatBox.checked;
    }
    dialog.remove();
    if (!accepted) return;
    if (!payload.target && !isAction) {
      toast('Choose the content for this card first.', 'error');
      return;
    }
    try {
      const saved = await api.put(`/api/cards/${uid}`, payload);
      if (saved.warnings && saved.warnings.length) {
        toast(saved.warnings[0].message, 'info', 8000);
      } else {
        toast('Card saved', 'info');
      }
      render();
    } catch (error) {
      toast(describeError(error), 'error', 7000);
    }
  });
  dialog.showModal();
}

function selectFrom(labels, value, label) {
  const select = el('select', { class: 'text-input', 'aria-label': label },
    Object.entries(labels).map(([key, text]) => el('option', { value: key, text, selected: key === value })));
  return select;
}

function labeled(text, control) {
  return el('label', { class: 'field' }, el('span', { class: 'field-label', text }), control);
}

async function removeCard(uid) {
  const ok = await confirmDialog('Delete this card?', `Card ${uid} will be removed. The music stays on the box.`, 'Delete card');
  if (!ok) return;
  try {
    await api.del(`/api/cards/${uid}`);
    toast('Card deleted', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

// ----------------------------------------------------------------- settings

async function renderSettings(main) {
  main.append(el('p', { class: 'muted', text: 'Loading settings…' }));
  let settings;
  try {
    settings = await api.get('/api/settings');
    state.settings = settings;
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' }, el('h2', { text: 'Settings could not be loaded' }), el('p', { class: 'muted', text: describeError(error) })));
    return;
  }
  main.replaceChildren();
  const playback = settings.playback || {};
  const kid = settings.kid_mode || {};

  const problems = (settings.problems || []).map((problem) => el('div', { text: problem }));
  const warnings = (settings.warnings || []).map((warning) => el('div', { text: warning.message }));

  const form = el('form', { class: 'stack', onsubmit: (event) => { event.preventDefault(); saveSettings(form); } },
    (problems.length || warnings.length)
      ? el('div', { class: 'card warn-card' },
        problems.length ? el('strong', { text: 'Problems in the settings file' }) : null,
        problems,
        warnings.length ? el('strong', { text: 'Check these combinations' }) : null,
        warnings)
      : null,
    el('div', { class: 'card stack' },
      el('h2', { text: 'Playback defaults' }),
      el('p', { class: 'muted', text: 'These apply to every card that does not set its own behaviour.' }),
      labeled('When a card is put on', selectNamed('default_mode', MODE_LABELS, playback.default_mode)),
      labeled('Where to start', selectNamed('default_resume', RESUME_LABELS, playback.default_resume)),
      labeled('Second swipe', selectNamed('default_second_swipe', SECOND_LABELS, playback.default_second_swipe)),
      el('div', { class: 'row wrap gap' },
        el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'default_shuffle', checked: !!playback.default_shuffle }), ' Shuffle by default'),
        el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'default_repeat', checked: !!playback.default_repeat }), ' Repeat by default'))),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Volume' }),
      labeled('Volume at start-up', numberNamed('startup_volume', playback.startup_volume, 0, 100)),
      labeled('Maximum volume', numberNamed('max_volume', playback.max_volume, 0, 100))),
    el('div', { class: 'card stack' },
      el('h2', { text: 'What a child may change' }),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'kid_allow_mode_toggle', checked: kid.allow_mode_toggle !== false }), ' Card behaviour (hold / tap)'),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'kid_allow_resume_toggle', checked: kid.allow_resume_toggle !== false }), ' Continue / start from the beginning'),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'kid_allow_second_swipe_toggle', checked: !!kid.allow_second_swipe_toggle }), ' Second swipe action'),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'kid_allow_shuffle_toggle', checked: kid.allow_shuffle_toggle !== false }), ' Shuffle'),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'kid_allow_volume', checked: kid.allow_volume !== false }), ' Volume'),
      labeled('Volume limit for the child screen', numberNamed('kid_volume_limit', kid.volume_limit, 0, 100)),
      el('p', { class: 'muted small', text: 'The box stops at the lower of the two numbers above, so changing either one moves both. Cards can be given their own limit in Cards.' })),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Box' }),
      labeled('Name', el('input', { class: 'text-input', name: 'box_name', value: settings.box?.name || '' })),
      labeled('Hostname (answers at <name>.local)', el('input', { class: 'text-input', name: 'box_mdns', value: settings.box?.mdns_hostname || '' }))),
    el('button', { class: 'button primary', type: 'submit', text: 'Save settings' }));

  main.append(form, buildPinCard(settings), el('div', { class: 'card stack' },
    el('h2', { text: 'Parent area' }),
    el('button', { class: 'button ghost', text: 'Lock the parent area', onclick: logout })));
}

function selectNamed(name, labels, value) {
  return el('select', { class: 'text-input', name },
    Object.entries(labels).map(([key, text]) => el('option', { value: key, text, selected: key === value })));
}

function numberNamed(name, value, min, max) {
  return el('input', { class: 'text-input', type: 'number', name, min: String(min), max: String(max), value: String(value ?? '') });
}

function buildPinCard(settings) {
  const hasPin = settings.web?.parent_pin_hash === '***';
  const form = el('form', { class: 'card stack', onsubmit: async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const body = { pin: String(data.get('pin') || '') };
    if (hasPin) body.current_pin = String(data.get('current_pin') || '');
    try {
      await api.post('/api/settings/pin', body);
      toast(body.pin ? 'PIN saved' : 'PIN removed', 'info');
      await refreshCore();
      render();
    } catch (error) {
      toast(describeError(error), 'error');
    }
  } },
  el('h2', { text: hasPin ? 'Change the parent PIN' : 'Set a parent PIN' }),
  el('p', { class: 'muted', text: '4 to 8 digits. Needed for the parent area; a child can still swipe cards.' }),
  hasPin ? labeled('Current PIN', el('input', { class: 'text-input', type: 'password', name: 'current_pin', inputmode: 'numeric', autocomplete: 'off' })) : null,
  labeled(hasPin ? 'New PIN (empty removes it)' : 'PIN', el('input', { class: 'text-input', type: 'password', name: 'pin', inputmode: 'numeric', autocomplete: 'new-password' })),
  el('button', { class: 'button primary', type: 'submit', text: 'Save PIN' }));
  return form;
}

async function saveSettings(form) {
  const data = new FormData(form);
  const payload = {
    playback: {
      default_mode: data.get('default_mode'),
      default_resume: data.get('default_resume'),
      default_second_swipe: data.get('default_second_swipe'),
      default_shuffle: data.get('default_shuffle') === 'on',
      default_repeat: data.get('default_repeat') === 'on',
      startup_volume: Number(data.get('startup_volume')),
      max_volume: Number(data.get('max_volume')),
    },
    kid_mode: {
      allow_mode_toggle: data.get('kid_allow_mode_toggle') === 'on',
      allow_resume_toggle: data.get('kid_allow_resume_toggle') === 'on',
      allow_second_swipe_toggle: data.get('kid_allow_second_swipe_toggle') === 'on',
      allow_shuffle_toggle: data.get('kid_allow_shuffle_toggle') === 'on',
      allow_volume: data.get('kid_allow_volume') === 'on',
      volume_limit: Number(data.get('kid_volume_limit')),
    },
    box: {
      name: data.get('box_name'),
      mdns_hostname: data.get('box_mdns'),
    },
  };
  try {
    await api.patch('/api/settings', payload);
    toast('Settings saved', 'info');
    await refreshCore();
    render();
  } catch (error) {
    toast(describeError(error), 'error', 7000);
  }
}

// -------------------------------------------------------------------- audio

async function renderAudio(main) {
  main.append(el('p', { class: 'muted', text: 'Reading the sound cards…' }));
  let audio;
  try {
    audio = await api.get('/api/audio');
    state.audio = audio;
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' }, el('h2', { text: 'Audio settings could not be loaded' }), el('p', { class: 'muted', text: describeError(error) })));
    return;
  }
  main.replaceChildren();
  // The jack's hardware level is read separately: it is a different question
  // from which output is chosen.
  let jack = null;
  try {
    jack = await api.get('/api/audio/jack');
  } catch (error) {
    jack = { present: false, error: describeError(error) };
  }
  audio.jack = jack;
  const outputs = [
    ['jack', 'Headphone jack', 'The 3.5 mm socket on the Pi.'],
    ['usb', 'USB speaker or sound card', 'Plugged into a USB port.'],
    ['i2s', 'I2S amplifier (MAX98357A)', 'Wired to the GPIO header; needs a reboot.'],
    ['bluetooth', 'Bluetooth speaker', 'Pair it here; needs a reboot.'],
  ];
  const cards = audio.available?.alsa_cards || [];
  const bt = audio.available?.bluetooth || [];
  const overlays = audio.available?.i2s_overlays || [];

  const form = el('form', { class: 'stack', onsubmit: (event) => { event.preventDefault(); applyAudio(form); } },
    el('div', { class: 'card stack' },
      el('h2', { text: 'Output' }),
      outputs.map(([value, label, hint]) => el('label', { class: `radio-card ${audio.output === value ? 'active' : ''}` },
        el('input', { type: 'radio', name: 'output', value, checked: audio.output === value }),
        el('span', {},
          el('strong', { text: label }),
          el('span', { class: 'muted small', text: hint })))),
      labeled('USB device', cards.length
        ? el('select', { class: 'text-input', name: 'device_name' }, cards.map((card) => el('option', { value: card.name || card, text: card.name ? `${card.name} (${card.device || ''})` : String(card), selected: (card.name || card) === audio.device_name })))
        : el('input', { class: 'text-input', name: 'device_name', value: audio.device_name || '', placeholder: 'No sound card detected yet' })),
      labeled('I2S amplifier', el('select', { class: 'text-input', name: 'i2s_overlay' },
        overlays.map((overlay) => el('option', { value: overlay, text: overlay, selected: overlay === audio.i2s_overlay })))),
      el('div', { class: 'card stack', id: 'bt-panel' },
        el('h2', { text: 'Bluetooth headphones or speaker' }),
        el('p', { class: 'muted small', id: 'bt-hint', text: 'Looking for the Bluetooth adapter…' })),
      el('div', { class: 'card stack' },
        el('h2', { text: '3.5 mm jack volume' }),
        el('p', { class: 'muted small', text: 'The jack has its own hardware level, which the player never touches. If it sounds quiet, raise it here.' }),
        el('div', { class: 'row gap' },
          el('input', { type: 'range', id: 'jack-level', min: '0', max: '100', step: '1', value: String(audio.jack?.level ?? audio.jack?.recommended ?? 85), 'aria-label': 'Jack volume' }),
          el('span', { id: 'jack-level-value', class: 'mono', text: String(audio.jack?.level ?? '—') })),
        el('button', { class: 'button', type: 'button', id: 'jack-apply', text: 'Set jack volume' }),
        el('p', { class: 'muted small', id: 'jack-hint', text: '' })),
      el('label', { class: 'check' }, el('input', { type: 'checkbox', name: 'apply_now' }), ' Write the boot config now (a reboot is needed for I2S)'),
      el('p', { class: 'muted small', text: `Boot config: ${audio.config_file || 'not found'}` })),
    el('button', { class: 'button primary', type: 'submit', text: 'Use this output' }));
  main.append(form);

  // The jack level and the Bluetooth panel live outside the form: they act at
  // once, and must not be undone by pressing "Use this output".
  const jackButton = $('#jack-apply');
  const jackSlider = $('#jack-level');
  const jackValue = $('#jack-level-value');
  const jackHint = $('#jack-hint');
  if (!audio.jack || audio.jack.present === false) {
    jackHint.textContent = 'No 3.5 mm jack card found. Enable it with dtparam=audio=on in the boot config and reboot.';
    jackSlider.disabled = true;
    jackButton.disabled = true;
  } else {
    jackHint.textContent = `Card "${audio.jack.card}", control ${audio.jack.control}. ${audio.jack.level}% right now.`;
    jackSlider.addEventListener('input', () => { jackValue.textContent = jackSlider.value; });
    jackButton.addEventListener('click', async () => {
      jackButton.disabled = true;
      try {
        const result = await api.post('/api/audio/jack', { level: Number(jackSlider.value) });
        jackHint.textContent = (result.steps || []).join(' · ') || `Set to ${result.percent}%`;
        if (result.percent != null) {
          jackSlider.value = String(result.percent);
          jackValue.textContent = String(result.percent);
        }
        toast(`Jack volume set to ${result.percent ?? '?'}%`, 'info');
      } catch (error) {
        toast(describeError(error), 'error', 7000);
      } finally {
        jackButton.disabled = false;
      }
    });
  }
  buildBluetoothPanel($('#bt-panel'));
}

// ------------------------------------------------------------- bluetooth

const BT_ICON = { audio: '🎧', headset: '🎧', 'audio-card': '🔊', keyboard: '⌨️', input: '🎮' };

async function buildBluetoothPanel(panel) {
  if (!panel) return;
  const hint = $('#bt-hint');
  let data;
  try {
    data = await api.get('/api/bluetooth');
  } catch (error) {
    hint.textContent = describeError(error);
    return;
  }
  panel.replaceChildren(el('h2', { text: 'Bluetooth headphones or speaker' }));
  if (!data.available) {
    panel.append(
      el('p', { class: 'warn-card small', text: data.error || 'Bluetooth is not available on this box.' }),
      el('p', { class: 'muted small', text: 'On the Pi: sudo apt install bluez dbus, then re-run the installer so the app can reach the Bluetooth service.' }));
    return;
  }
  const adapter = data.adapter || {};
  const powerBox = el('input', { type: 'checkbox', id: 'bt-power', checked: !!adapter.powered });
  powerBox.addEventListener('change', async () => {
    try {
      await api.post('/api/bluetooth/power', { on: powerBox.checked });
      toast(powerBox.checked ? 'Bluetooth switched on' : 'Bluetooth switched off', 'info');
      buildBluetoothPanel(panel);
    } catch (error) {
      toast(describeError(error), 'error', 7000);
      powerBox.checked = !powerBox.checked;
    }
  });

  const list = el('div', { class: 'stack' });
  const devices = (data.devices || []).slice().sort((a, b) => Number(b.connected) - Number(a.connected));
  if (!devices.length) {
    list.append(el('p', { class: 'muted small', text: 'No headphones known yet. Switch them on, put them in pairing mode, then press "Find headphones".' }));
  }
  for (const device of devices) {
    const name = device.alias || device.name || device.mac;
    const state = device.connected ? 'connected' : device.paired ? 'paired' : 'not paired';
    list.append(el('div', { class: 'bt-row' },
      el('span', { class: 'bt-icon', text: BT_ICON[device.icon] || '🎧' }),
      el('span', { class: 'bt-name' },
        el('strong', { text: name }),
        el('span', { class: 'muted small', text: ` ${device.mac} · ${state}` })),
      el('span', { class: 'row gap' },
        device.connected
          ? el('button', { class: 'button small ghost', type: 'button', text: 'Disconnect', onclick: () => btAction('/api/bluetooth/disconnect', device.mac, panel) })
          : device.paired
            ? el('button', { class: 'button small', type: 'button', text: 'Connect', onclick: () => btAction('/api/bluetooth/connect', device.mac, panel) })
            : el('button', { class: 'button small primary', type: 'button', text: 'Pair', onclick: () => btAction('/api/bluetooth/pair', device.mac, panel) }),
        el('button', { class: 'button small ghost', type: 'button', title: 'Forget this device', text: '✕', onclick: () => forgetBluetooth(device, panel) }))));
  }

  const findButton = el('button', { class: 'button', type: 'button', text: 'Find headphones' });
  findButton.addEventListener('click', async () => {
    findButton.disabled = true;
    findButton.textContent = 'Searching (12 s)…';
    try {
      const found = await api.post('/api/bluetooth/scan', { seconds: 12 });
      toast(`${(found.devices || []).length} device(s) known to the Pi`, 'info');
      buildBluetoothPanel(panel);
    } catch (error) {
      toast(describeError(error), 'error', 7000);
      findButton.disabled = false;
      findButton.textContent = 'Find headphones';
    }
  });

  panel.append(
    el('label', { class: 'check' }, powerBox, ' Bluetooth switched on'),
    el('p', { class: 'muted small', text: 'Put the headphones in pairing mode, press "Find headphones", then "Pair". The box remembers them and connects on its own after a reboot.' }),
    el('div', { class: 'row gap' }, findButton),
    list);
}

async function btAction(path, mac, panel) {
  toast('Talking to the headphones…', 'info');
  try {
    const result = await api.post(path, { mac });
    if (result.steps) toast(`Pairing: ${result.steps.join(', ')}`, 'info');
    else toast(result.connected ? 'Connected' : 'Disconnected', 'info');
    buildBluetoothPanel(panel);
  } catch (error) {
    toast(describeError(error), 'error', 9000);
  }
}

async function forgetBluetooth(device, panel) {
  const name = device.alias || device.name || device.mac;
  const ok = await confirmDialog('Forget this device?', `${name} will be removed from the box. You can pair it again at any time.`, 'Forget');
  if (!ok) return;
  try {
    await api.post('/api/bluetooth/forget', { mac: device.mac });
    toast('Device forgotten', 'info');
    buildBluetoothPanel(panel);
  } catch (error) {
    toast(describeError(error), 'error', 7000);
  }
}

async function applyAudio(form) {
  const data = new FormData(form);
  try {
    await api.post('/api/audio', {
      output: data.get('output'),
      device_name: data.get('device_name') || '',
      i2s_overlay: data.get('i2s_overlay') || 'max98357a',
      bluetooth_mac: data.get('bluetooth_mac') || '',
      apply_now: data.get('apply_now') === 'on',
    });
    toast('Audio output saved', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error', 7000);
  }
}

// ------------------------------------------------------------------- timers

async function renderTimers(main) {
  let timers;
  try {
    timers = await api.get('/api/timers');
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' }, el('h2', { text: 'Timers could not be loaded' }), el('p', { class: 'muted', text: describeError(error) })));
    return;
  }
  const remaining = timers.sleep_timer_remaining_sec;
  main.replaceChildren(el('div', { class: 'card stack' },
    el('h2', { text: 'Sleep timer' }),
    el('p', { class: 'muted', text: remaining ? `Stopping in ${formatTime(remaining)}.` : 'The music keeps playing until the timer runs out.' }),
    el('div', { class: 'row wrap gap' },
      [0, 15, 30, 60, 90].map((minutes) => el('button', {
        class: 'button', text: minutes === 0 ? 'Off' : `${minutes} min`,
        onclick: () => setSleep(minutes) }))),
    el('p', { class: 'muted small', text: 'A sleep timer fades nothing — it stops playback when it ends.' })));
}

async function setSleep(minutes) {
  try {
    await api.post('/api/timers/sleep', { minutes });
    toast(minutes ? `Sleep timer set to ${minutes} minutes` : 'Sleep timer off', 'info');
    render();
  } catch (error) {
    toast(describeError(error), 'error');
  }
}

// --------------------------------------------------------------------- wifi

async function renderWifi(main) {
  let status;
  try {
    status = await api.get('/api/wifi/status');
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' }, el('h2', { text: 'Network status unavailable' }), el('p', { class: 'muted', text: describeError(error) })));
    return;
  }
  const body = el('div', { class: 'stack' },
    el('div', { class: 'card stack' },
      el('h2', { text: 'This box' }),
      el('div', { class: 'kv' }, el('span', { text: 'Hostname' }), el('span', { class: 'mono', text: status.hostname || '—' })),
      el('div', { class: 'kv' }, el('span', { text: 'Reachable at' }), el('span', { class: 'mono', text: status.mdns_hostname || '—' })),
      el('div', { class: 'kv' }, el('span', { text: 'Addresses' }), el('span', { class: 'mono', text: (status.addresses || []).join(', ') || 'none' })),
      el('div', { class: 'kv' }, el('span', { text: 'NetworkManager' }), el('span', { text: status.networkmanager ? 'yes' : 'no' }))),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Join a Wi-Fi network' }),
      status.networkmanager
        ? el('button', { class: 'button', text: 'Scan for networks', onclick: scanWifi })
        : el('p', { class: 'muted', text: 'NetworkManager is not running on this box, so Wi-Fi cannot be changed here.' }),
      el('div', { id: 'wifi-list', class: 'stack' })));
  main.replaceChildren(body);
}

async function scanWifi() {
  const host = $('#wifi-list');
  if (!host) return;
  host.replaceChildren(el('p', { class: 'muted', text: 'Scanning…' }));
  try {
    const data = await api.get('/api/wifi/networks');
    const networks = data.networks || [];
    host.replaceChildren(...(networks.length ? networks.map((network) => el('div', { class: 'row between wifi-row' },
      el('div', {}, el('strong', { text: network.ssid }), el('div', { class: 'muted small', text: `${network.security || 'open'} · signal ${network.signal}` })),
      el('button', { class: 'button small', text: 'Connect', onclick: () => connectWifi(network.ssid) }))) : [el('p', { class: 'muted', text: 'No networks found.' })]));
  } catch (error) {
    host.replaceChildren(el('p', { class: 'error', text: describeError(error) }));
  }
}

async function connectWifi(ssid) {
  const password = await askText(`Password for ${ssid}`, '', 'Leave empty for an open network.');
  if (password === null) return;
  try {
    await api.post('/api/wifi/connect', { ssid, password });
    toast(`Connected to ${ssid}`, 'info');
  } catch (error) {
    toast(describeError(error), 'error', 7000);
  }
}

// -------------------------------------------------------------- diagnostics

async function renderDiagnostics(main) {
  main.append(el('p', { class: 'muted', text: 'Collecting diagnostics…' }));
  let data;
  try {
    data = await api.get('/api/diagnostics');
  } catch (error) {
    main.replaceChildren(el('div', { class: 'card' }, el('h2', { text: 'Diagnostics could not be loaded' }), el('p', { class: 'muted', text: describeError(error) })));
    return;
  }
  const os = data.os || {};
  const arch = data.architecture || {};
  const spi = data.spi || {};
  const reader = data.reader || {};
  const audio = data.audio || {};
  const services = data.services || {};
  const disk = data.disk || {};

  const row = (label, value, kind) => el('div', { class: 'kv' },
    el('span', { text: label }),
    el('span', { class: kind || 'mono', text: value === undefined || value === null || value === '' ? '—' : String(value) }));

  const logLines = Object.entries(data.logs || {}).map(([name, lines]) =>
    el('div', { class: 'stack' },
      el('strong', { text: name }),
      el('pre', { class: 'log', text: Array.isArray(lines) ? lines.slice(-80).join('\n') : String(lines) })));

  main.replaceChildren(
    el('div', { class: 'card stack' },
      el('h2', { text: 'System' }),
      row('Version', data.app_version),
      row('OS', `${os.os || '?'} ${os.codename || ''}`),
      row('Model', os.model),
      row('Kernel', `${os.kernel || '?'} (${os.kernel_arch || '?'})`),
      row('Userland', os.userland_arch),
      row('Python', os.python),
      arch.mismatch
        ? el('div', { class: 'warn-card' }, el('strong', { text: 'Architecture mismatch' }),
          el('p', { class: 'small', text: `The kernel is ${arch.kernel_arch} but the userland is ${arch.userland_arch}. Audio and GPIO libraries will fail until the images match.` }))
        : row('Architecture', 'kernel and userland match', 'ok-text'),
      row('Free space', disk.root ? `${disk.root.free_mb ?? '?'} MB free of ${disk.root.total_mb ?? '?'} MB` : '—')),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Card reader' }),
      row('Type', data.playback_rules?.reader?.type || '—'),
      row('SPI in boot config', spi.enabled_in_config ? 'enabled' : 'not enabled'),
      row('SPI devices', (spi.devices || []).join(', ') || 'none'),
      row('Boot config', spi.config_file),
      row('Reader', reader.ok ? 'responding' : 'not responding'),
      row('VersionReg', reader.version_reg),
      row('Antenna', reader.antenna_on === false ? 'off' : (reader.antenna_on ? 'on' : '—')),
      row('Cards seen since start', reader.scans_seen ?? '—'),
      row('Last frame', reader.last_frame_error || 'answered'),
      reader.note ? el('p', { class: 'muted small', text: reader.note }) : null,
      el('p', { class: 'muted small', text: 'The RC522 answers with VersionReg 0x91 or 0x92. Anything else means the wiring or SPI is wrong. FeliCa cards (Suica) are not supported.' })),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Audio' }),
      row('Configured output', audio.output),
      row('ALSA cards', (audio.cards || []).map((card) => (card.name || card)).join(', ') || 'none detected')),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Services' }),
      Object.entries(services).map(([name, info]) => row(name, `${info.active || '?'} (enabled: ${info.enabled || '?'})`))),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Recent log lines' }),
      logLines.length ? logLines : el('p', { class: 'muted', text: 'No log files found yet.' }),
      el('button', { class: 'button', text: 'Refresh', onclick: () => render() })));
}

// ------------------------------------------------------------------- backup

async function renderBackup(main) {
  const fileInput = el('input', { type: 'file', accept: '.gz,.tar.gz,application/gzip', class: 'text-input', 'aria-label': 'Backup file' });
  main.replaceChildren(
    el('div', { class: 'card stack' },
      el('h2', { text: 'Back up' }),
      el('p', { class: 'muted', text: 'Settings, cards and resume positions in one file. The parent PIN is not included, so a restore cannot lock you out.' }),
      el('a', { class: 'button primary', href: '/api/backup', download: 'phoniebox-backup.tar.gz', text: 'Download backup' })),
    el('div', { class: 'card stack' },
      el('h2', { text: 'Restore' }),
      el('p', { class: 'muted', text: 'Choose a backup file. You will see what would be replaced before anything is changed.' }),
      fileInput,
      el('div', { class: 'row gap' },
        el('button', { class: 'button', text: 'Check the file', onclick: () => restore(fileInput, true) }),
        el('button', { class: 'button danger', text: 'Restore now', onclick: () => restore(fileInput, false) })),
      el('div', { id: 'restore-result', class: 'stack' })));
}

async function restore(input, dryRun) {
  const file = input.files && input.files[0];
  const result = $('#restore-result');
  if (!file) {
    toast('Choose a backup file first.', 'error');
    return;
  }
  if (!dryRun) {
    const ok = await confirmDialog('Restore this backup?', 'The settings, cards and positions on the box will be replaced. A copy of the current files is kept.', 'Restore');
    if (!ok) return;
  }
  const form = new FormData();
  form.append('file', file, file.name);
  try {
    const summary = await api.form('/api/restore', form, { query: { dry_run: String(dryRun) } });
    const replaced = (summary.replaced || []).map((name) => el('div', { class: 'mono small', text: name }));
    const kept = (summary.kept || []).map((name) => el('div', { class: 'mono small muted', text: name }));
    result.replaceChildren(el('div', { class: dryRun ? 'card' : 'card ok-card' },
      el('strong', { text: dryRun ? 'This file contains:' : 'Restored' }),
      replaced,
      kept.length ? el('p', { class: 'muted small', text: 'Not in this backup, kept as they are:' }) : null,
      kept));
    if (!dryRun) {
      // The box reloads its config itself; a restart is still the clean path.
      toast('Backup restored — restart the box to be sure everything is loaded.', 'info', 9000);
      await refreshCore();
    }
  } catch (error) {
    result.replaceChildren(el('p', { class: 'error', text: describeError(error) }));
  }
}

// --------------------------------------------------------------- test mode

function renderTest(main) {
  const input = el('input', { class: 'text-input mono', id: 'test-uid', placeholder: 'A1B2C3D4', 'aria-label': 'Card ID' });
  const hold = el('input', { type: 'checkbox', id: 'test-hold' });
  const out = el('pre', { class: 'log', id: 'test-output', text: 'Nothing tested yet.' });
  main.replaceChildren(
    el('div', { class: 'card stack' },
      el('h2', { text: 'Test mode' }),
      el('p', { class: 'muted', text: 'Pretend a card was swiped, exactly as the reader would report it. Works without hardware.' }),
      labeled('Card ID', input),
      el('label', { class: 'check', for: 'test-hold' }, hold, ' Keep the card on the reader (hold mode)'),
      el('div', { class: 'row wrap gap' },
        el('button', { class: 'button primary', text: 'Scan this card', onclick: () => testScan(input.value, hold.checked, out) }),
        el('button', { class: 'button', text: 'Remove card', onclick: () => testRemove(out) }),
        el('button', { class: 'button ghost', text: 'Player status', onclick: () => showPlayer(out) })),
      out));
}

async function testScan(uid, isHold, out) {
  try {
    const result = await api.post('/api/test/card', { uid: uid.trim(), hold: isHold });
    out.textContent = JSON.stringify(result, null, 2);
    state.player = await api.get('/api/player');
    updateLive();
  } catch (error) {
    out.textContent = describeError(error);
    toast(describeError(error), 'error');
  }
}

async function testRemove(out) {
  try {
    const result = await api.post('/api/test/remove', {});
    out.textContent = JSON.stringify(result, null, 2);
    state.player = await api.get('/api/player');
    updateLive();
  } catch (error) {
    out.textContent = describeError(error);
    toast(describeError(error), 'error');
  }
}

async function showPlayer(out) {
  try {
    out.textContent = JSON.stringify(await api.get('/api/player'), null, 2);
  } catch (error) {
    out.textContent = describeError(error);
  }
}

// --------------------------------------------------------------------- boot

function button(label, ariaLabel, onclick, className = '', id) {
  return el('button', { class: `button ${className}`, type: 'button', 'aria-label': ariaLabel, onclick, id, text: label });
}

function buildShell() {
  const nav = $('#nav');
  const items = [
    ['kid', '🎵', 'Music'],
    ['library', '📚', 'Library'],
    ['cards', '💳', 'Cards'],
    ['settings', '⚙️', 'Settings'],
    ['audio', '🔊', 'Audio'],
    ['test', '🧪', 'Test'],
  ];
  nav.replaceChildren(...items.map(([view, icon, label]) => el('a', {
    class: 'navlink', href: `#${view}`, dataset: { view },
    'aria-label': label,
  }, el('span', { class: 'nav-icon', text: icon }), el('span', { class: 'nav-label', text: label }))));
}

async function boot() {
  buildShell();
  window.addEventListener('hashchange', () => navigate(location.hash.slice(1) || 'kid'));
  const ok = await refreshCore();
  const initial = location.hash.slice(1) || 'kid';
  navigate(initial);
  if (ok) connectWebSocket();
  else startPolling();
  state.tickTimer = setInterval(() => {
    if (!state.online) return;
    const p = state.player?.player;
    if (p && p.state === 'play') {
      p.elapsed = (Number(p.elapsed) || 0) + 1;
      updateLive();
    }
  }, 1000);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshCore();
  });
}

document.addEventListener('DOMContentLoaded', boot);


