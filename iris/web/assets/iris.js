// Interface d'IRIS : l'orbe, les cartes, le micro et le lien avec le serveur local.

const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const wide = matchMedia('(min-width: 720px)');
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');

const store = {
  get(key, fallback) {
    try { const v = localStorage.getItem('iris.' + key); return v == null ? fallback : JSON.parse(v); } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem('iris.' + key, JSON.stringify(value)); } catch { /* stockage indisponible */ }
  },
};

let assistantName = 'IRIS';

/* ====================================================================== */
/* État                                                                   */
/* ====================================================================== */

// idle | connecting | listening | hearing | transcribing | thinking | speaking
let state = 'idle';
let micOn = false;
let notice = null;

const STATE_TEXT = {
  idle: 'En veille',
  connecting: 'Connexion du micro',
  listening: 'À l\'écoute',
  hearing: 'Je t\'entends',
  transcribing: 'Transcription',
  thinking: 'Réflexion',
  speaking: 'Réponse',
};
const STATE_DOT = { idle: '', connecting: 'connecting', listening: 'listening', hearing: 'listening', transcribing: 'connecting', thinking: 'connecting', speaking: 'speaking' };

function renderStatus() {
  $('state-dot').dataset.state = notice ? 'error' : STATE_DOT[state];
  $('state-text').textContent = notice || STATE_TEXT[state];
  document.body.classList.toggle('is-live', state !== 'idle');
  document.body.dataset.state = state;
  const orbLabel = state === 'idle' ? 'Démarrer la conversation'
    : (state === 'listening' || state === 'hearing') ? 'Arrêter la conversation' : 'Couper la parole';
  $('orb').setAttribute('aria-label', orbLabel);
}

function setState(next) {
  state = next;
  renderStatus();
}

let noticeTimer = 0;
function showNotice(message, ms = 7000) {
  notice = message;
  renderStatus();
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice = null; renderStatus(); }, ms);
}

/* ====================================================================== */
/* Historique                                                             */
/* ====================================================================== */

function log(who, text) {
  if (!text) return;
  $('history-empty').hidden = true;
  const li = el('li', null, text);
  li.dataset.who = who;
  const list = $('history-list');
  list.append(li);
  while (list.children.length > 300) list.firstElementChild.remove();
  list.scrollTop = list.scrollHeight;
}

const TOOL_LABEL = {
  show_note: 'note', show_stat: 'chiffre', show_chart: 'graphique', show_image: 'image',
  search_wikipedia: 'recherche Wikipédia', show_weather: 'météo', show_clock: 'horloge',
  start_timer: 'minuteur', toggle_camera: 'caméra', tidy_workspace: 'rangement', clear_workspace: 'écran vidé',
  disk_space: 'espace disque', battery: 'batterie', open_app: 'ouverture d\'application', set_volume: 'volume',
  remember: 'mémoire', forget: 'oubli', show_memory: 'mémoire',
  add_reminder: 'rappel', list_reminders: 'rappels', cancel_reminder: 'rappel annulé',
  hang_up: 'fin de conversation',
};

/* ====================================================================== */
/* Cartes                                                                 */
/* ====================================================================== */

const cardsEl = $('cards');
const cards = [];
let cardSeq = 0;
let topZ = 1;
const MAX_CARDS = 14;
const KIND_TAG = { note: 'NOTE', stat: 'DATA', chart: 'GRAPH', image: 'IMG', wiki: 'WIKI', weather: 'MÉTÉO', clock: 'HEURE', timer: 'CHRONO', camera: 'CAM' };

let layoutQueued = false;
function queueLayout() {
  if (layoutQueued) return;
  layoutQueued = true;
  requestAnimationFrame(() => { layoutQueued = false; layout(); });
}

// Dispose les cartes en colonnes, chacune sous la colonne la plus courte.
function layout() {
  if (!wide.matches) {
    for (const c of cards) { c.el.style.left = ''; c.el.style.top = ''; }
    cardsEl.style.minHeight = '';
    return;
  }
  const W = 300, G = 16, PAD = 20;
  const avail = cardsEl.clientWidth - PAD * 2;
  const n = Math.max(1, Math.floor((avail + G) / (W + G)));
  const offset = PAD + Math.max(0, (avail - (n * W + (n - 1) * G)) / 2);
  const heights = new Array(n).fill(PAD);
  for (const c of cards) {
    if (c.free) continue;
    const i = heights.indexOf(Math.min(...heights));
    c.el.style.left = (offset + i * (W + G)) + 'px';
    c.el.style.top = heights[i] + 'px';
    heights[i] += c.el.offsetHeight + G;
  }
  cardsEl.style.minHeight = (Math.max(...heights) + 150) + 'px';
}

const resizeWatch = new ResizeObserver(queueLayout);
resizeWatch.observe(cardsEl);
wide.addEventListener('change', queueLayout);

function addCard(kind, title, build) {
  const card = { id: ++cardSeq, kind, free: false, cleanup: null, el: el('article', 'card card--' + kind) };
  const head = el('header', 'card__head');
  head.append(el('span', 'card__tag', `${KIND_TAG[kind] || 'INFO'} ${String(card.id).padStart(2, '0')}`));
  head.append(el('h2', 'card__title', title));
  const close = el('button', 'card__close', '×');
  close.type = 'button';
  close.setAttribute('aria-label', `Fermer la carte ${title}`);
  close.addEventListener('click', () => removeCard(card));
  head.append(close);
  const body = el('div', 'card__body');
  card.el.append(head, body);
  card.cleanup = build(body, card) || null;
  enableDrag(card, head);

  cards.push(card);
  cardsEl.append(card.el);
  resizeWatch.observe(card.el);
  while (cards.length > MAX_CARDS) removeCard(cards[0], true);
  document.body.classList.add('has-cards');
  layout();
  if (!wide.matches) card.el.scrollIntoView({ behavior: reduceMotion.matches ? 'auto' : 'smooth', block: 'nearest' });
  return card;
}

function removeCard(card, instant = false) {
  const i = cards.indexOf(card);
  if (i < 0) return;
  cards.splice(i, 1);
  try { card.cleanup && card.cleanup(); } catch { /* rien à nettoyer */ }
  resizeWatch.unobserve(card.el);
  if (instant) card.el.remove();
  else {
    card.el.classList.add('is-leaving');
    setTimeout(() => card.el.remove(), 250);
  }
  document.body.classList.toggle('has-cards', cards.length > 0);
  queueLayout();
}

function clearCards() {
  for (const card of cards.slice()) removeCard(card);
}

function tidyCards() {
  for (const card of cards) card.free = false;
  layout();
}

function enableDrag(card, handle) {
  handle.addEventListener('pointerdown', (e) => {
    if (!wide.matches || e.button !== 0 || e.target.closest('button')) return;
    const startX = e.clientX, startY = e.clientY;
    const left = card.el.offsetLeft, top = card.el.offsetTop;
    card.free = true;
    card.el.classList.add('is-dragging');
    card.el.style.zIndex = ++topZ;
    handle.setPointerCapture(e.pointerId);
    const move = (ev) => {
      card.el.style.left = Math.max(0, left + ev.clientX - startX) + 'px';
      card.el.style.top = Math.max(0, top + ev.clientY - startY) + 'px';
    };
    const up = () => {
      card.el.classList.remove('is-dragging');
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', up);
      handle.removeEventListener('pointercancel', up);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
    handle.addEventListener('pointercancel', up);
  });
}

function safeUrl(url) {
  try { const u = new URL(url); return u.protocol === 'https:' ? u.href : ''; } catch { return ''; }
}

function sourceLink(url, label, cls) {
  const href = safeUrl(url);
  if (!href) return null;
  const a = el('a', cls, label);
  a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
  return a;
}

const SVG = 'http://www.w3.org/2000/svg';
const svg = (tag, attrs, text) => {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs || {})) node.setAttribute(k, v);
  if (text != null) node.textContent = text;
  return node;
};
const fmtNumber = (v) => new Intl.NumberFormat('fr-FR', { maximumFractionDigits: 2 }).format(v);

const BUILDERS = {
  note(body, _card, d) {
    body.append(el('p', 'note__text', d.text || ''));
  },

  stat(body, _card, d) {
    const line = el('div');
    line.append(el('span', 'stat__value', d.value || '—'));
    if (d.unit) line.append(el('span', 'stat__unit', d.unit));
    body.append(line);
    if (d.caption) body.append(el('p', 'stat__caption', d.caption));
  },

  chart(body, _card, d) {
    const bars = (d.bars || []).filter((b) => Number.isFinite(b.value)).slice(0, 8);
    const wrap = el('div', 'chart');
    const W = 276, H = 150, top = 16, bottom = 22;
    const max = Math.max(...bars.map((b) => b.value), 0) || 1;
    const slot = W / bars.length, bw = Math.min(40, slot * 0.62);
    const root = svg('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': bars.map((b) => `${b.label} : ${fmtNumber(b.value)}`).join(', ') });
    root.append(svg('line', { x1: 0, x2: W, y1: H - bottom + 0.5, y2: H - bottom + 0.5 }));
    bars.forEach((b, i) => {
      const h = Math.max(2, (Math.max(0, b.value) / max) * (H - top - bottom));
      const x = slot * i + (slot - bw) / 2, y = H - bottom - h, cx = slot * i + slot / 2;
      const rect = svg('rect', { x, y, width: bw, height: h });
      if (b.value === max) rect.classList.add('is-max');
      root.append(rect);
      root.append(svg('text', { x: cx, y: y - 4, 'text-anchor': 'middle', class: 'chart__val' }, fmtNumber(b.value)));
      const label = b.label.length > 9 && bars.length > 4 ? b.label.slice(0, 8) + '…' : b.label;
      root.append(svg('text', { x: cx, y: H - 7, 'text-anchor': 'middle' }, label));
    });
    wrap.append(root);
    if (d.unit) wrap.append(el('p', 'chart__unit', d.unit));
    body.append(wrap);
  },

  image(body, _card, d) {
    const src = safeUrl(d.src);
    if (!src) { body.append(el('p', 'card__error', 'Image indisponible.')); return; }
    const img = el('img', 'media');
    img.alt = d.caption || ''; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
    img.addEventListener('load', queueLayout);
    img.src = src;
    body.append(img);
    const caption = el('p', 'media__caption');
    caption.append(sourceLink(d.url, 'Source : Wikipédia') || 'Source : Wikipédia');
    body.append(caption);
  },

  wiki(body, _card, d) {
    const thumb = safeUrl(d.thumb);
    if (thumb) {
      const img = el('img', 'wiki__thumb');
      img.alt = ''; img.loading = 'lazy'; img.referrerPolicy = 'no-referrer';
      img.addEventListener('load', queueLayout);
      img.src = thumb;
      body.append(img);
    }
    body.append(el('p', 'wiki__text', d.extract || ''));
    const link = sourceLink(d.url, 'Lire sur Wikipédia', 'wiki__link');
    if (link) body.append(link);
  },

  weather(body, _card, d) {
    const now = el('div', 'weather__now');
    now.append(el('span', 'weather__temp', `${d.temp}°`), el('span', 'weather__desc', d.desc || ''));
    body.append(now, el('p', 'weather__meta', `Ressenti ${d.feels}° · vent ${d.wind} km/h`));
    const list = el('ul', 'weather__days');
    for (const day of d.days || []) {
      const li = el('li');
      li.append(el('span', null, day.day), el('span', null, day.desc), el('span', null, `${day.min}° / ${day.max}°`));
      list.append(li);
    }
    body.append(list);
  },

  clock(body) {
    const time = el('div', 'clock__time');
    const date = el('p', 'clock__date');
    body.append(time, date);
    const tick = () => {
      const now = new Date();
      time.textContent = now.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      date.textContent = now.toLocaleDateString('fr-FR', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
    };
    tick();
    const timer = setInterval(tick, 1000);
    return () => clearInterval(timer);
  },

  timer(body, card, d, title) {
    const total = Math.max(1, Math.round(d.seconds));
    const end = Date.now() + total * 1000;
    const time = el('div', 'timer__time');
    const track = el('div', 'timer__track');
    const fill = el('div', 'timer__fill');
    track.append(fill);
    const cancel = el('button', 'timer__cancel', 'Annuler');
    cancel.type = 'button';
    cancel.addEventListener('click', () => removeCard(card));
    body.append(time, track, cancel);
    const fmt = (s) => {
      const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
      const mm = String(m).padStart(2, '0'), ss = String(sec).padStart(2, '0');
      return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
    };
    let interval = 0;
    const tick = () => {
      const left = Math.max(0, end - Date.now());
      time.textContent = fmt(Math.ceil(left / 1000));
      fill.style.transform = `scaleX(${left / (total * 1000)})`;
      if (left > 0) return;
      clearInterval(interval);
      card.el.classList.add('is-done');
      cancel.textContent = 'Fermer';
      beep();
      announceEvent(`Le minuteur « ${title} » est terminé.`);
    };
    tick();
    interval = setInterval(tick, 200);
    return () => clearInterval(interval);
  },
};

function showCard(kind, title, data) {
  const build = BUILDERS[kind];
  if (!build) return null;
  return addCard(kind, title || 'Carte', (body, card) => build(body, card, data || {}, title || 'Minuteur'));
}

/* ----- Caméra ----- */

let cameraCard = null;

async function setCamera(on) {
  if (!on) {
    if (cameraCard) removeCard(cameraCard);
    return;
  }
  if (cameraCard) return;
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
  } catch {
    showNotice('Caméra refusée ou indisponible.');
    return;
  }
  cameraCard = addCard('camera', 'Caméra', (body) => {
    const video = el('video', 'media');
    video.autoplay = true; video.muted = true; video.playsInline = true;
    video.srcObject = stream;
    video.addEventListener('loadedmetadata', queueLayout);
    body.append(video);
    $('btn-camera').setAttribute('aria-pressed', 'true');
    return () => {
      stream.getTracks().forEach((t) => t.stop());
      cameraCard = null;
      $('btn-camera').setAttribute('aria-pressed', 'false');
    };
  });
}

/* ====================================================================== */
/* Son : sortie                                                           */
/* ====================================================================== */

let outCtx = null;
let outAnalyser = null;

async function ensureOut() {
  if (!outCtx) {
    outCtx = new (window.AudioContext || window.webkitAudioContext)();
    outAnalyser = outCtx.createAnalyser();
    outAnalyser.fftSize = 256;
    outAnalyser.smoothingTimeConstant = 0.6;
    outAnalyser.connect(outCtx.destination);
  }
  if (outCtx.state === 'suspended') await outCtx.resume();
  return outCtx;
}

async function beep() {
  try {
    const ctx = await ensureOut();
    for (let i = 0; i < 3; i++) {
      const osc = ctx.createOscillator(), gain = ctx.createGain();
      const t = ctx.currentTime + i * 0.28;
      osc.frequency.value = 880;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.2);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t); osc.stop(t + 0.22);
    }
  } catch { /* pas de son disponible */ }
}

const playQueue = [];
let playing = null;

async function playNext() {
  if (playing) return;
  const item = playQueue.shift();
  if (!item) {
    if (!turnOpen) finishTurn();
    return;
  }
  const me = { cancelled: false, stop: null };
  playing = me;
  setState('speaking');
  const done = () => {
    if (playing !== me) return;
    playing = null;
    playNext();
  };

  if (item.speak) {
    // Pas de voix côté serveur : le navigateur lit le texte lui-même.
    if (!('speechSynthesis' in window)) { done(); return; }
    const u = new SpeechSynthesisUtterance(item.text);
    u.lang = 'fr-FR';
    u.onend = u.onerror = done;
    me.stop = () => speechSynthesis.cancel();
    speechSynthesis.speak(u);
    return;
  }

  try {
    const ctx = await ensureOut();
    const buffer = await ctx.decodeAudioData(item.buf.slice(0));
    if (me.cancelled) return;
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(outAnalyser);
    src.onended = done;
    me.stop = () => { src.onended = null; try { src.stop(); } catch { /* déjà arrêté */ } };
    src.start();
  } catch {
    done();
  }
}

function stopPlayback() {
  playQueue.length = 0;
  if (playing) {
    playing.cancelled = true;
    if (playing.stop) playing.stop();
    playing = null;
  }
}

/* ====================================================================== */
/* Lien avec le serveur                                                   */
/* ====================================================================== */

let ws = null;
let wsReady = false;
let wsRetry = 0;
let turnOpen = false;      // un tour de parole est en cours côté serveur
let dropAudio = false;     // après une interruption, ignore les sons encore en route
let pendingAudio = null;   // annonce reçue, son attendu juste après
let hangupPending = false;

function wsSend(obj) {
  if (!wsReady) return false;
  ws.send(obj instanceof ArrayBuffer ? obj : JSON.stringify(obj));
  return true;
}

function connect() {
  if (location.protocol === 'file:') { renderStatus(); return; }
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  ws.binaryType = 'arraybuffer';
  ws.onopen = () => { wsReady = true; wsRetry = 0; dropAudio = false; };
  ws.onmessage = onServerMessage;
  ws.onclose = () => {
    const wasReady = wsReady;
    wsReady = false;
    if (turnOpen) {
      turnOpen = false;
      pendingAudio = null;
      if (!playing && !playQueue.length) finishTurn();
    }
    if (wasReady) showNotice('Serveur hors ligne. Relance start.command.');
    setTimeout(connect, Math.min(5000, 500 * 2 ** wsRetry++));
  };
}

function onServerMessage(ev) {
  if (ev.data instanceof ArrayBuffer) {
    const meta = pendingAudio;
    pendingAudio = null;
    if (!meta || dropAudio) return;
    // Annonce spontanée (rappel) alors que le son n'a jamais été activé sur cette page : la carte suffit.
    if (!turnOpen && (!outCtx || outCtx.state !== 'running')) return;
    playQueue.push({ text: meta.text, buf: ev.data });
    playNext();
    return;
  }
  let m;
  try { m = JSON.parse(ev.data); } catch { return; }
  switch (m.type) {
    case 'hello':
      assistantName = String(m.name || 'IRIS').slice(0, 12);
      $('brand-name').textContent = assistantName;
      document.title = assistantName;
      break;
    case 'state':
      if (turnOpen && !playing) setState(m.state === 'transcribing' ? 'transcribing' : 'thinking');
      break;
    case 'user': log('user', m.text); break;
    case 'agent': log('agent', m.text); break;
    case 'tool': log('tool', '→ ' + (TOOL_LABEL[m.name] || m.name)); break;
    case 'card': showCard(m.kind, m.title, m.data); break;
    case 'ui':
      if (m.action === 'tidy') tidyCards();
      else if (m.action === 'clear') clearCards();
      else if (m.action === 'camera') setCamera(!!m.on);
      break;
    case 'audio': pendingAudio = m; break;
    case 'say':
      if (!dropAudio) { playQueue.push({ text: m.text, speak: true }); playNext(); }
      break;
    case 'turn_end':
      if (dropAudio) break;
      turnOpen = false;
      hangupPending = !!m.hangup;
      if (!playing && !playQueue.length) finishTurn();
      break;
    case 'interrupted': dropAudio = false; break;
    case 'error':
      log('system', m.message);
      showNotice(m.message, 10000);
      break;
  }
}

function finishTurn() {
  if (hangupPending) {
    hangupPending = false;
    stopSession();
    return;
  }
  resetVad();
  setState(micOn ? 'listening' : 'idle');
}

// Coupe la parole : arrête le son et annule le tour en cours côté serveur.
function interrupt() {
  stopPlayback();
  pendingAudio = null;
  hangupPending = false;
  if (turnOpen) {
    turnOpen = false;
    dropAudio = wsSend({ type: 'interrupt' });
  }
  resetVad();
  setState(micOn ? 'listening' : 'idle');
}

async function sendText(text) {
  if (!wsReady) { showNotice('Serveur hors ligne. Lance start.command sur le Mac.'); return; }
  await ensureOut().catch(() => {});
  if (turnOpen || playing) interrupt();
  log('user', text);
  turnOpen = true;
  wsSend({ type: 'text', text });
  setState('thinking');
}

// Signale au modèle un événement de l'écran (fin de minuteur), s'il n'est pas déjà occupé.
function announceEvent(text) {
  log('system', text);
  if (!wsReady || turnOpen || playing || !outCtx) return;
  if (state !== 'idle' && state !== 'listening') return;
  turnOpen = true;
  wsSend({ type: 'event', text });
  setState('thinking');
}

/* ====================================================================== */
/* Son : micro et détection de la parole                                  */
/* ====================================================================== */

const TARGET_RATE = 16000;
let capCtx = null;
let micStream = null;
let micLevel = 0;
let bargeIn = store.get('bargein', false);

const vad = { noise: 0.004, speaking: false, above: 0, silence: 0, speechMs: 0, pre: [], preMs: 0, chunks: [], totalMs: 0 };

function resetVad() {
  vad.speaking = false;
  vad.above = 0; vad.silence = 0; vad.speechMs = 0; vad.totalMs = 0;
  vad.pre = []; vad.preMs = 0; vad.chunks = [];
}

function onFrame(frame) {
  let sum = 0;
  for (let i = 0; i < frame.length; i++) sum += frame[i] * frame[i];
  const rms = Math.sqrt(sum / frame.length);
  micLevel = rms;

  const listening = state === 'listening' || state === 'hearing';
  const canBarge = bargeIn && state === 'speaking';
  if (!micOn || !(listening || canBarge)) return;

  const ms = (frame.length / capCtx.sampleRate) * 1000;
  // Pendant que l'assistante parle, il faut parler nettement plus fort pour la couper.
  const threshold = Math.max(0.015, vad.noise * 3.5) * (canBarge ? 3 : 1);

  if (!vad.speaking) {
    if (rms > threshold) vad.above += ms;
    else {
      vad.above = 0;
      vad.noise = vad.noise * 0.97 + rms * 0.03;
    }
    vad.pre.push(frame);
    vad.preMs += ms;
    while (vad.preMs > 400 && vad.pre.length > 1) { vad.pre.shift(); vad.preMs -= ms; }
    if (vad.above >= 120) {
      if (canBarge) interrupt();
      vad.speaking = true;
      vad.chunks = vad.pre; vad.totalMs = vad.preMs;
      vad.pre = []; vad.preMs = 0;
      vad.silence = 0; vad.speechMs = vad.above;
      setState('hearing');
    }
    return;
  }

  vad.chunks.push(frame);
  vad.totalMs += ms;
  if (rms > threshold * 0.6) { vad.silence = 0; vad.speechMs += ms; }
  else vad.silence += ms;
  if (vad.silence >= 800 || vad.totalMs >= 30000) finishUtterance();
}

function finishUtterance() {
  const chunks = vad.chunks, spoken = vad.speechMs;
  resetVad();
  if (spoken < 250) { setState('listening'); return; }

  let length = 0;
  for (const c of chunks) length += c.length;
  const samples = new Float32Array(length);
  let offset = 0;
  for (const c of chunks) { samples.set(c, offset); offset += c.length; }
  const pcm = toInt16(resample(samples, capCtx.sampleRate, TARGET_RATE));

  if (!wsSend(pcm.buffer)) {
    showNotice('Serveur hors ligne. Relance start.command.');
    setState('listening');
    return;
  }
  turnOpen = true;
  setState('transcribing');
}

function resample(input, from, to) {
  if (from === to) return input;
  const ratio = from / to;
  const out = new Float32Array(Math.floor(input.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const pos = i * ratio, i0 = Math.floor(pos), i1 = Math.min(input.length - 1, i0 + 1);
    out[i] = input[i0] + (input[i1] - input[i0]) * (pos - i0);
  }
  return out;
}

function toInt16(input) {
  const out = new Int16Array(input.length);
  for (let i = 0; i < input.length; i++) {
    const s = Math.max(-1, Math.min(1, input[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

async function startSession() {
  if (!wsReady) {
    showNotice(location.protocol === 'file:' || !/^(localhost|127\.0\.0\.1)$/.test(location.hostname)
      ? 'Cette page doit être ouverte depuis le Mac : lance start.command.'
      : 'Serveur hors ligne. Lance start.command.');
    return;
  }
  setState('connecting');
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
    });
  } catch {
    showNotice('Micro refusé. Autorise le micro pour cette page dans le navigateur.');
    setState('idle');
    return;
  }
  try {
    await ensureOut();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    try { capCtx = new Ctx({ sampleRate: TARGET_RATE }); } catch { capCtx = new Ctx(); }
    await capCtx.audioWorklet.addModule('assets/capture-worklet.js');
    const source = capCtx.createMediaStreamSource(micStream);
    const node = new AudioWorkletNode(capCtx, 'iris-capture');
    node.port.onmessage = (e) => onFrame(e.data);
    // Le nœud ne produit que du silence : le relier à la sortie garantit qu'il est bien exécuté.
    source.connect(node).connect(capCtx.destination);
    if (capCtx.state === 'suspended') await capCtx.resume();
  } catch {
    stopMic();
    showNotice('Impossible de démarrer le micro dans ce navigateur.');
    setState('idle');
    return;
  }
  micOn = true;
  resetVad();
  setState('listening');
}

function stopMic() {
  micOn = false;
  micLevel = 0;
  if (micStream) micStream.getTracks().forEach((t) => t.stop());
  micStream = null;
  if (capCtx) capCtx.close().catch(() => {});
  capCtx = null;
}

function stopSession() {
  stopMic();
  interrupt();
}

function orbAction() {
  if (state === 'idle') startSession();
  else if (state === 'listening' || state === 'hearing') stopSession();
  else if (state !== 'connecting') interrupt();
}

/* ====================================================================== */
/* Orbe                                                                   */
/* ====================================================================== */

const canvas = $('orb-canvas');
const g = canvas.getContext('2d');
const freq = new Uint8Array(128);
let level = 0;
let spin = 0;
let lastFrame = performance.now();

const ORB_LABEL = { idle: 'EN VEILLE', connecting: 'CONNEXION', listening: 'ÉCOUTE', hearing: 'ÉCOUTE', transcribing: 'TRANSCRIPTION', thinking: 'RÉFLEXION', speaking: 'RÉPONSE' };

function drawOrb(now) {
  const dt = Math.min(0.05, (now - lastFrame) / 1000);
  lastFrame = now;
  const S = canvas.width, c = S / 2, u = S / 320;

  let target = 0;
  if (state === 'speaking' && outAnalyser) {
    outAnalyser.getByteFrequencyData(freq);
    let sum = 0;
    for (let i = 0; i < 48; i++) sum += freq[i];
    target = Math.min(1, sum / 48 / 150);
  } else if (state === 'listening' || state === 'hearing') {
    target = Math.min(1, micLevel * 9);
    freq.fill(0);
  } else {
    freq.fill(0);
  }
  level += (target - level) * (target > level ? 0.45 : 0.12);

  const busy = state === 'connecting' || state === 'transcribing' || state === 'thinking';
  if (!reduceMotion.matches) spin += dt * (busy ? 2.4 : state === 'idle' ? 0.12 : 0.35);

  const live = state !== 'idle';
  const accent = state === 'speaking' ? '#ffe9c4' : '#ffb347';
  const alpha = live ? 1 : 0.55;
  const breath = reduceMotion.matches ? 0 : Math.sin(now / 1400) * 0.5 + 0.5;

  g.clearRect(0, 0, S, S);
  g.save();
  g.translate(c, c);
  g.globalAlpha = alpha;

  // Graduations extérieures
  g.strokeStyle = '#7f8d9b';
  g.lineWidth = 1 * u;
  for (let i = 0; i < 72; i++) {
    const a = (i / 72) * Math.PI * 2 + spin * 0.4;
    const long = i % 6 === 0;
    const r0 = 148 * u, r1 = (long ? 138 : 143) * u;
    g.globalAlpha = alpha * (long ? 0.9 : 0.4);
    g.beginPath();
    g.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
    g.lineTo(Math.cos(a) * r1, Math.sin(a) * r1);
    g.stroke();
  }

  // Arcs tournants
  g.globalAlpha = alpha;
  g.strokeStyle = accent;
  g.lineWidth = 2 * u;
  g.lineCap = 'butt';
  for (let i = 0; i < 3; i++) {
    const a = -spin + (i * Math.PI * 2) / 3;
    g.beginPath();
    g.arc(0, 0, 128 * u, a, a + (busy ? 1.5 : 0.9));
    g.stroke();
  }
  g.globalAlpha = alpha * 0.35;
  g.lineWidth = 1 * u;
  g.beginPath();
  g.arc(0, 0, 128 * u, 0, Math.PI * 2);
  g.stroke();

  // Barres de voix
  g.globalAlpha = alpha;
  g.lineWidth = 2.4 * u;
  const BARS = 56;
  for (let i = 0; i < BARS; i++) {
    const a = (i / BARS) * Math.PI * 2 - Math.PI / 2;
    const mirrored = i < BARS / 2 ? i : BARS - i;
    const band = state === 'speaking' ? freq[2 + mirrored] / 255 : level * (0.55 + 0.45 * Math.sin(i * 1.7 + now / 130));
    const len = (3 + Math.max(0, band) * 20 + (live ? 0 : breath * 2)) * u;
    const r0 = 104 * u;
    g.beginPath();
    g.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
    g.lineTo(Math.cos(a) * (r0 + len), Math.sin(a) * (r0 + len));
    g.stroke();
  }

  // Disque central
  // Le halo d'abord, puis le disque sombre par-dessus pour garder un centre net.
  g.shadowColor = accent;
  g.shadowBlur = (10 + level * 40 + (live ? 6 : breath * 6)) * u;
  g.lineWidth = (2.5 + level * 3) * u;
  g.beginPath();
  g.arc(0, 0, 94 * u, 0, Math.PI * 2);
  g.stroke();
  g.shadowBlur = 0;
  g.globalAlpha = 1;
  g.fillStyle = '#0a0d12';
  g.fill();
  g.globalAlpha = alpha;
  g.stroke();

  // Nom et état
  g.fillStyle = '#ffffff';
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  const size = Math.min(44, 300 / Math.max(4, assistantName.length)) * u;
  g.font = `800 ${size}px system-ui, -apple-system, "Segoe UI", sans-serif`;
  drawSpaced(assistantName, 0, (document.body.classList.contains('has-cards') ? 2 : -4) * u, size * 0.16);
  // Rangé dans le coin, l'orbe est trop petit pour le libellé : la barre du bas l'affiche déjà.
  if (!document.body.classList.contains('has-cards')) {
    g.fillStyle = accent;
    g.font = `600 ${10 * u}px ui-monospace, "SF Mono", Menlo, Consolas, monospace`;
    drawSpaced(ORB_LABEL[state], 0, 30 * u, 2.2 * u);
  }

  g.restore();
  requestAnimationFrame(drawOrb);
}

function drawSpaced(text, x, y, spacing) {
  const chars = [...text];
  const widths = chars.map((ch) => g.measureText(ch).width);
  const total = widths.reduce((a, b) => a + b, 0) + spacing * (chars.length - 1);
  let cursor = x - total / 2;
  g.textAlign = 'left';
  chars.forEach((ch, i) => { g.fillText(ch, cursor, y); cursor += widths[i] + spacing; });
  g.textAlign = 'center';
}

/* ====================================================================== */
/* Réglages, démo et commandes                                            */
/* ====================================================================== */

async function refreshHealth() {
  const set = (key, ok, value) => {
    const li = document.querySelector(`#health li[data-key="${key}"]`);
    li.dataset.ok = ok == null ? '' : String(ok);
    li.querySelector('.health__value').textContent = value;
  };
  let h;
  try {
    const r = await fetch('api/health', { cache: 'no-store' });
    if (!r.ok) throw new Error();
    h = await r.json();
  } catch {
    set('server', false, 'hors ligne : lance start.command');
    for (const key of ['llm', 'stt', 'tts']) set(key, null, '—');
    renderKeyStatus(null);
    return;
  }
  set('server', true, 'en ligne');
  const brain = h.llm.provider === 'gemini' ? 'Gemini' : 'Local';
  set('llm', h.llm.ok, h.llm.ok ? `${brain} · ${h.llm.model}` : h.llm.error);
  renderKeyStatus(h);
  set('stt', h.stt.ready, h.stt.ready ? 'prête' : 'chargement du modèle…');
  const voiceOk = h.tts.backend !== 'navigateur';
  set('tts', voiceOk, voiceOk ? (h.tts.voice || 'voix par défaut du système') : 'voix du navigateur');
}

/* ----- Clé Gemini ----- */

let keyMessage = null;   // résultat du dernier enregistrement, affiché à la place de l'état

function renderKeyStatus(h) {
  const status = $('gemini-status');
  status.replaceChildren();
  status.dataset.ok = '';
  if (keyMessage) {
    status.dataset.ok = String(keyMessage.ok);
    status.textContent = keyMessage.text;
    return;
  }
  if (!h || !h.gemini_key) return;
  status.append('Une clé est enregistrée sur ce Mac. ');
  const remove = el('button', 'settings__link', 'La retirer');
  remove.type = 'button';
  remove.addEventListener('click', removeGeminiKey);
  status.append(remove);
}

async function saveGeminiKey() {
  const input = $('gemini-key');
  const key = input.value.trim();
  if (!key) { input.focus(); return; }
  $('gemini-save').disabled = true;
  keyMessage = { ok: '', text: 'Vérification auprès de Google…' };
  renderKeyStatus();
  try {
    const r = await fetch('api/gemini-key', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }) });
    const out = await r.json().catch(() => ({}));
    if (r.ok && out.ok) {
      input.value = '';
      keyMessage = { ok: true, text: 'Clé enregistrée. IRIS utilise maintenant Gemini.' };
    } else {
      keyMessage = { ok: false, text: out.error || 'La clé n\'a pas pu être enregistrée.' };
    }
  } catch {
    keyMessage = { ok: false, text: 'Serveur hors ligne : lance start.command.' };
  }
  $('gemini-save').disabled = false;
  await refreshHealth();
}

async function removeGeminiKey() {
  try {
    await fetch('api/gemini-key', { method: 'DELETE' });
    keyMessage = { ok: true, text: 'Clé retirée de ce Mac.' };
  } catch {
    keyMessage = { ok: false, text: 'Serveur hors ligne : lance start.command.' };
  }
  await refreshHealth();
}

function runDemo() {
  const steps = [
    () => showCard('stat', 'Espace disque libre', { value: '412', unit: 'Go', caption: 'Sur 994 Go, disque plein à 59 %.' }),
    () => showCard('chart', 'Autonomie par usage', { bars: [{ label: 'Veille', value: 22 }, { label: 'Web', value: 16 }, { label: 'Vidéo', value: 14 }, { label: 'Code', value: 9 }, { label: 'Local IA', value: 5 }], unit: 'heures' }),
    () => showCard('note', 'À faire ce soir', { text: 'Installer Ollama\nTélécharger le modèle\nChoisir une voix Premium\nDire bonjour' }),
    () => showCard('weather', 'Lyon', { temp: 7, feels: 4, desc: 'partiellement nuageux', wind: 14, days: [{ day: 'aujourd\'hui', desc: 'partiellement nuageux', min: 3, max: 8 }, { day: 'jeudi', desc: 'pluie faible', min: 4, max: 9 }, { day: 'vendredi', desc: 'ciel dégagé', min: 1, max: 7 }] }),
    () => showCard('clock', 'Horloge', {}),
    () => showCard('timer', 'Thé', { seconds: 180 }),
  ];
  steps.forEach((step, i) => setTimeout(step, reduceMotion.matches ? 0 : i * 450));
}

$('orb').addEventListener('click', orbAction);

$('say').addEventListener('submit', (e) => {
  e.preventDefault();
  const input = $('say-input');
  const text = input.value.trim();
  if (!text) return;
  input.value = '';
  sendText(text);
});

$('btn-history').addEventListener('click', () => { $('history').hidden = !$('history').hidden; });
$('history-close').addEventListener('click', () => { $('history').hidden = true; });
$('btn-tidy').addEventListener('click', tidyCards);
$('btn-clear').addEventListener('click', clearCards);
$('btn-camera').addEventListener('click', () => setCamera(!cameraCard));
$('gemini-save').addEventListener('click', saveGeminiKey);
$('gemini-key').addEventListener('keydown', (e) => {
  // Entrée enregistre la clé au lieu de fermer la fenêtre de réglages.
  if (e.key === 'Enter') { e.preventDefault(); saveGeminiKey(); }
});
$('btn-settings').addEventListener('click', () => {
  keyMessage = null;
  $('gemini-key').value = '';
  $('opt-bargein').checked = bargeIn;
  $('settings').showModal();
  refreshHealth();
});
$('opt-bargein').addEventListener('change', (e) => {
  bargeIn = e.target.checked;
  store.set('bargein', bargeIn);
});
$('settings-demo').addEventListener('click', () => { $('settings').close(); runDemo(); });
$('settings-reset').addEventListener('click', () => {
  stopPlayback();
  turnOpen = false;
  dropAudio = wsSend({ type: 'reset' });
  $('history-list').replaceChildren();
  $('history-empty').hidden = false;
  resetVad();
  setState(micOn ? 'listening' : 'idle');
  $('settings').close();
});

document.addEventListener('keydown', (e) => {
  if (e.target.closest('input, textarea, dialog')) return;
  if (e.code === 'Space' && !e.repeat) {
    // Sur un bouton, Espace garde son rôle habituel (activer le bouton).
    if (e.target.closest('button, a')) return;
    e.preventDefault();
    orbAction();
  }
  else if (e.code === 'Escape') {
    if (!$('history').hidden) $('history').hidden = true;
    else if (state !== 'idle') stopSession();
  }
});

renderStatus();
requestAnimationFrame(drawOrb);
connect();
if (new URLSearchParams(location.search).has('demo')) runDemo();
