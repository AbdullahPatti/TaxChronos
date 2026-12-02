/* ==========================================================================
   TaxChronos front-end logic
   Plain vanilla JS, no framework, no build step. Served by FastAPI at /app.js.

   Responsibilities:
     • Theme switcher (8 themes, persisted in localStorage)
     • Hash router for #home #ask #how #sources #evaluation
     • Static content injection (examples, docs, metrics, how-it-works)
     • The chat app: POST /chat, parse the Server-Sent Events stream, drive the
       live pipeline stepper, render the cited answer, open the citation drawer,
       handle 429 / server / network errors
     • A small, SAFE markdown-to-DOM renderer (no innerHTML of model output)

   The backend contract (read from api/main.py + pipeline/graph.py):
     POST /chat  body {question, as_of}  -> text/event-stream
       event: step   data {node, query}        (query set on route & rewrite)
       event: answer data {answer, citations[], as_of, language}
       event: error  data {message}
     429 is a normal HTTP error (not an SSE event) with {detail}.
     Language is NOT sent to the API; the router detects it and returns it.
   ========================================================================== */
'use strict';

/* --------------------------------------------------------------------------
   Tiny DOM helpers
   -------------------------------------------------------------------------- */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function svgIcon(id, cls) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  if (cls) svg.setAttribute('class', cls);
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#' + id);
  svg.appendChild(use);
  return svg;
}
const prettyDate = (iso) => {
  if (!iso) return '';
  const d = new Date(iso + 'T00:00:00');
  return isNaN(d) ? iso : d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
};
const LANG_NAME = { english: 'English', urdu: 'اردو · Urdu', roman_urdu: 'Roman Urdu' };

/* ==========================================================================
   1. Themes
   ========================================================================== */
const THEMES = [
  { id: 'midnight-gold', name: 'Midnight Gold', bg: '#0B0B0F', accent: '#FFC300' },
  { id: 'ember', name: 'Ember', bg: '#FFF6F2', accent: '#FF4500' },
  { id: 'pigeon-lime', name: 'Pigeon Lime', bg: '#EFE4D4', accent: '#B0FF1A' },
  { id: 'ivory-neon', name: 'Ivory Neon', bg: '#FFFDF2', accent: '#39FF14' },
  { id: 'sunset-powder', name: 'Sunset Powder', bg: '#F6F4FF', accent: '#FFB38A' },
  { id: 'teal-lime', name: 'Teal Lime', bg: '#082E38', accent: '#C6FF00' },
  { id: 'graphite-sun', name: 'Graphite Sun', bg: '#1F2124', accent: '#FFD93D' },
  { id: 'forest-coral', name: 'Forest Coral', bg: '#FFF8E7', accent: '#FF7F6B' },
  { id: 'cream-forest', name: 'Cream Forest', bg: '#F2E8D5', accent: '#1E5631' },
];
const DEFAULT_THEME = 'midnight-gold';
const THEME_KEY = 'taxchronos.theme';

function applyTheme(id, persist) {
  document.documentElement.setAttribute('data-theme', id);
  $$('#themeGrid .swatch').forEach((s) => s.setAttribute('aria-pressed', String(s.dataset.theme === id)));
  if (persist) { try { localStorage.setItem(THEME_KEY, id); } catch (_) { /* ignore */ } }
}
function initThemes() {
  const grid = $('#themeGrid');
  THEMES.forEach((t) => {
    const b = el('button', 'swatch');
    b.type = 'button';
    b.dataset.theme = t.id;
    b.setAttribute('role', 'menuitemradio');
    b.setAttribute('aria-label', t.name);
    b.title = t.name;
    const bg = el('span', 'swatch__bg'); bg.style.background = t.bg;
    const dot = el('span', 'swatch__accent'); dot.style.background = t.accent;
    b.append(bg, dot, svgIcon('i-check', 'swatch__check'));
    b.addEventListener('click', () => { applyTheme(t.id, true); closeMenus(); });
    grid.appendChild(b);
  });
  let saved = DEFAULT_THEME;
  try { const s = localStorage.getItem(THEME_KEY); if (s && THEMES.some((t) => t.id === s)) saved = s; } catch (_) { /* ignore */ }
  applyTheme(saved, false);

  const btn = $('#themeBtn'), menu = $('#themeMenu');
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const open = menu.classList.toggle('open');
    btn.setAttribute('aria-expanded', String(open));
  });
}

/* ==========================================================================
   2. Router
   ========================================================================== */
const PAGES = ['home', 'ask', 'how', 'sources', 'evaluation'];
let pendingQuestion = null;        // filled when arriving at #ask from an example
let evalAnimated = false;

function showPage(name) {
  if (!PAGES.includes(name)) name = 'home';
  PAGES.forEach((p) => $('#page-' + p).classList.toggle('is-active', p === name));
  $$('.nav__link').forEach((a) => a.classList.toggle('is-active', a.getAttribute('href') === '#' + name));
  closeMenus();
  $('#navLinks').classList.remove('open');
  $('#navToggle').setAttribute('aria-expanded', 'false');

  if (name !== 'ask') window.scrollTo({ top: 0, behavior: 'auto' });
  revealVisible($('#page-' + name));

  if (name === 'ask') {
    if (pendingQuestion != null) { setInput(pendingQuestion.text); pendingQuestion = null; }
    setTimeout(() => $('#input').focus(), 60);
  }
  if (name === 'evaluation' && !evalAnimated) { animateMetrics(); evalAnimated = true; }
}
function route() { showPage((location.hash || '#home').slice(1)); }

/* ==========================================================================
   3. Scroll-reveal
   ========================================================================== */
const revealObserver = new IntersectionObserver((entries) => {
  entries.forEach((e) => { if (e.isIntersecting) { e.target.classList.add('in'); revealObserver.unobserve(e.target); } });
}, { rootMargin: '0px 0px -8% 0px' });

function revealVisible(scope) {
  // Force-reveal anything already in the viewport (covers display:none -> block).
  $$('.reveal', scope).forEach((n) => {
    const r = n.getBoundingClientRect();
    if (r.top < window.innerHeight * 0.95 && r.bottom > 0) n.classList.add('in');
    else revealObserver.observe(n);
  });
}

/* ==========================================================================
   4. Static content
   ========================================================================== */
const EXAMPLES = [
  { lang: 'English', q: 'What is the withholding tax rate on dividends?' },
  { lang: 'Roman Urdu', q: 'freelancer ki income pe tax kitna hai?' },
  { lang: 'اردو', q: 'آئی ٹی ایکسپورٹ پر ٹیکس کی شرح کیا ہے؟', urdu: true },
  { lang: 'English', q: 'Who is required to file a return of income?' },
];
const ASK_CHIPS = [
  { lang: 'EN', q: 'What is the withholding tax rate on dividends?' },
  { lang: 'RU', q: 'freelancer ki income pe tax kitna hai?' },
  { lang: 'اردو', q: 'آئی ٹی ایکسپورٹ پر ٹیکس کی شرح کیا ہے؟', urdu: true },
];

function initExamples() {
  const strip = $('#homeExamples');
  EXAMPLES.forEach((x) => {
    const b = el('button', 'example');
    b.type = 'button';
    b.append(el('span', 'lang', x.lang));
    const q = el('span', x.urdu ? 'is-urdu' : null, x.q);
    if (x.urdu) q.dir = 'rtl';
    b.append(q);
    b.addEventListener('click', () => goAsk(x.q));   // home strip: fill only
    strip.appendChild(b);
  });

  const chips = $('#askChips');
  ASK_CHIPS.forEach((x) => {
    const b = el('button', 'chip');
    b.type = 'button';
    b.append(el('span', 'lang', x.lang));
    const q = el('span', 'q' + (x.urdu ? ' is-urdu' : ''), x.q);
    if (x.urdu) q.dir = 'rtl';
    b.append(q);
    b.addEventListener('click', () => ask(x.q));     // in-chat chips: send
    chips.appendChild(b);
  });
}

const STORY = [
  { n: '1', title: 'Route', body: ['One fast call reads your message: it detects the language, classifies intent, and rewrites the question as a precise English query in the vocabulary of the statute. Greetings and off-topic messages are answered here and never touch retrieval.'],
    demo: { from: 'freelancer ki income pe tax kitna', to: 'income tax rate export proceeds IT services PSEB section 154A' } },
  { n: '2', title: 'Retrieve', body: ['Hybrid search over Supabase Postgres: <code>pgvector</code> finds passages by meaning, while full-text search finds exact tokens like <code>154A</code> or <code>0.25%</code>. The two ranked lists are fused with Reciprocal Rank Fusion (RRF), and an as-of date filter keeps only the law in force on your chosen date. Twelve candidates come back.'] },
  { n: '3', title: 'Grade', body: ['A fast model labels every candidate relevant, ambiguous or irrelevant. Only the useful passages (plus a few ambiguous ones as support, up to six) reach the answer, so grading doubles as reranking.'] },
  { n: '4', title: 'Rewrite', body: ['If nothing relevant comes back, the query is rewritten once, pointed at the likely section, schedule or division (tax rates live in the First Schedule, exemptions in the Second), and retrieval runs again. This is the one corrective loop.'] },
  { n: '5', title: 'Generate', body: ['The strongest model writes the answer in your language, cites every claim with <code>[n]</code>, and names the Finance Act behind a change when you ask about history or a date. If retrieval found nothing, it says so rather than guessing.'] },
  { clock: true, title: 'Time awareness', body: [
      'Every chunk carries <code>effective_from</code> and <code>effective_to</code>. The consolidated FBR text is the law as amended up to 30&nbsp;June&nbsp;2026; its footnotes record each change, so superseded wording becomes its own chunk with an end date. <code>hybrid_search</code> keeps only chunks where <code>effective_from ≤ as_of &lt; effective_to</code>.',
      'Pick a past date in the composer and you read the law as it stood then. For example, Division&nbsp;IVA minimum tax was a flat 1% before July&nbsp;2022.'] },
];
function initStory() {
  const wrap = $('#howStory');
  STORY.forEach((s) => {
    const step = el('div', 'story__step reveal');
    const num = el('div', 'story__num');
    if (s.clock) num.appendChild(svgIcon('i-clock')); else num.textContent = s.n;
    const body = el('div');
    body.appendChild(el('h3', null, s.title));
    s.body.forEach((p) => { const el_ = el('p'); el_.innerHTML = p; body.appendChild(el_); });   // trusted static copy
    if (s.demo) {
      const d = el('div', 'mini-demo');
      d.innerHTML = '<span class="was">' + s.demo.from + '</span> &nbsp;→&nbsp; <code>' + s.demo.to + '</code>';
      body.appendChild(d);
    }
    step.append(num, body);
    wrap.appendChild(step);
  });
}

const DOCS = [
  { id: 'ITO_2001', title: 'Income Tax Ordinance, 2001', pages: '839', chunks: '1,801' },
  { id: 'ITR_2002', title: 'Income Tax Rules, 2002', pages: '1,198', chunks: '689' },
  { id: 'STA_1990', title: 'Sales Tax Act, 1990', pages: '229', chunks: '294' },
  { id: 'FA_2026', title: 'Finance Act, 2026', pages: '256', chunks: '276' },
  { id: 'PSTS_2012', title: 'Punjab Sales Tax on Services Act, 2012', pages: '100', chunks: '167' },
  { id: 'WHT_CARD_2026', title: 'FBR Withholding Tax Rate Card', pages: '18', chunks: '39' },
  { id: 'FEM_06 · 10 · 12 · 14 · 21', title: 'SBP Foreign Exchange Manual', chapters: 'Chapters 6, 10, 12, 14, 21 (combined)', pages: '110', chunks: '251' },
  { id: 'IRIS_MANUAL', title: 'FBR IRIS 2.0 Return Filing Manual', pages: '23', chunks: '23' },
];
function initDocs() {
  const grid = $('#docsGrid');
  DOCS.forEach((d) => {
    const card = el('div', 'doc reveal');
    card.append(el('div', 'doc__id', d.id));
    card.append(el('h3', null, d.title));
    if (d.chapters) card.append(el('div', 'doc__chapters', d.chapters));
    const nums = el('div', 'doc__nums');
    const mk = (b, s) => { const w = el('div', 'doc__num'); w.append(el('b', null, b), el('span', null, s)); return w; };
    nums.append(mk(d.pages, 'pages'), mk(d.chunks, 'chunks'));
    card.append(nums);
    grid.appendChild(card);
  });
}

const METRICS = [
  { name: 'Faithfulness', hint: 'Claims supported by the retrieved passages', naive: 0.965, crag: 0.965, scale: 1, fmt: (v) => v.toFixed(3) },
  { name: 'Answer relevancy', hint: 'How well the answer addresses the question', naive: 0.909, crag: 0.934, scale: 1, fmt: (v) => v.toFixed(3) },
  { name: 'Context precision', hint: 'Share of retrieved context that is useful', naive: 0.915, crag: 0.869, scale: 1, fmt: (v) => v.toFixed(3) },
  { name: 'Context recall', hint: 'Share of needed context that was retrieved', naive: 1.000, crag: 0.975, scale: 1, fmt: (v) => v.toFixed(3) },
  { name: 'p50 latency', hint: 'Median time to answer (lower is better)', naive: 13.3, crag: 15.4, scale: 18, fmt: (v) => v.toFixed(1) + ' s' },
];
function barRow(label, value, scale, cls, fmt) {
  const row = el('div', 'bar-row');
  row.append(el('span', 'bar-label', label));
  const track = el('div', 'bar-track');
  const fill = el('div', 'bar-fill ' + cls);
  fill.dataset.w = Math.max(3, Math.round((value / scale) * 100)) + '%';
  track.appendChild(fill);
  row.append(track, el('span', 'bar-val', fmt(value)));
  return row;
}
function initMetrics() {
  const wrap = $('#metricCards');
  METRICS.forEach((m) => {
    const card = el('div', 'metric reveal');
    card.append(el('div', 'metric__name', m.name), el('div', 'metric__hint', m.hint));
    card.append(barRow('naive', m.naive, m.scale, 'bar-fill--naive', m.fmt));
    card.append(barRow('crag', m.crag, m.scale, 'bar-fill--crag', m.fmt));
    wrap.appendChild(card);
  });
}
function animateMetrics() {
  requestAnimationFrame(() => $$('#metricCards .bar-fill').forEach((f) => { f.style.width = f.dataset.w; }));
}

/* ==========================================================================
   5. As-of date control
   ========================================================================== */
const ASOF_PRESETS = [
  { label: 'Today', value: null },
  { label: '1 Jan 2021', value: '2021-01-01' },
  { label: '1 Jan 2022', value: '2022-01-01' },
  { label: '1 Jul 2024', value: '2024-07-01' },
  { label: '1 Jul 2025', value: '2025-07-01' },
];
let currentAsOf = null;   // null means "Today" -> backend defaults to today

function setAsOf(value, label) {
  currentAsOf = value;
  $('#asofLabel').textContent = label;
  $$('#asofPresets .asof__preset').forEach((p) => p.setAttribute('aria-pressed', String(p.dataset.value === String(value))));
}
function initAsOf() {
  const presets = $('#asofPresets');
  ASOF_PRESETS.forEach((p) => {
    const b = el('button', 'asof__preset');
    b.type = 'button';
    b.textContent = p.label;
    b.dataset.value = String(p.value);
    b.setAttribute('aria-pressed', String(p.value === null));
    b.addEventListener('click', () => { $('#asofCustom').value = ''; setAsOf(p.value, p.label); closeMenus(); });
    presets.appendChild(b);
  });
  const custom = $('#asofCustom');
  custom.min = '2001-07-01';                            // backend rejects as_of before the Ordinance
  custom.max = new Date().toISOString().slice(0, 10);   // ...and any future date
  custom.addEventListener('change', (e) => {
    const v = e.target.value;
    if (v) setAsOf(v, prettyDate(v));
  });
  const btn = $('#asofBtn'), pop = $('#asofPop');
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const open = pop.classList.toggle('open');
    btn.setAttribute('aria-expanded', String(open));
  });
  pop.addEventListener('click', (e) => e.stopPropagation());
}

/* ==========================================================================
   6. Safe markdown -> DOM (model output is untrusted; no innerHTML)
   ========================================================================== */
function citeNode(n, resolve) {
  const c = resolve(n);
  if (!c) {                                  // unknown citation: non-interactive chip
    const s = el('span', 'cite'); s.textContent = n; s.style.pointerEvents = 'none'; return s;
  }
  const b = el('button', 'cite', n);
  b.type = 'button';
  b.setAttribute('aria-label', 'Open citation ' + n);
  b.addEventListener('click', () => openCitation(c, b));
  return b;
}
function parseInline(str, parent, resolve) {
  const RE = /\*\*([\s\S]+?)\*\*|`([^`]+)`|\*([\s\S]+?)\*|\[(\d+)\]|(Finance Act,?\s*\d{4})/g;
  let last = 0, m;
  while ((m = RE.exec(str))) {
    if (m.index > last) parent.appendChild(document.createTextNode(str.slice(last, m.index)));
    if (m[1] != null) { const s = el('strong'); parseInline(m[1], s, resolve); parent.appendChild(s); }
    else if (m[2] != null) { parent.appendChild(el('code', null, m[2])); }
    else if (m[3] != null) { const e = el('em'); parseInline(m[3], e, resolve); parent.appendChild(e); }
    else if (m[4] != null) { parent.appendChild(citeNode(m[4], resolve)); }
    else if (m[5] != null) { parent.appendChild(el('span', 'amend', m[5])); }   // subtle amendment highlight
    last = RE.lastIndex;
  }
  if (last < str.length) parent.appendChild(document.createTextNode(str.slice(last)));
}
function renderMarkdown(text, resolve) {
  const frag = document.createDocumentFragment();
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  let i = 0, para = [];
  const flush = () => { if (para.length) { const p = el('p'); parseInline(para.join(' '), p, resolve); frag.appendChild(p); para = []; } };
  while (i < lines.length) {
    const t = lines[i].trim();
    if (t === '') { flush(); i++; continue; }
    const h = t.match(/^(#{1,4})\s+(.*)$/);
    if (h) { flush(); const el_ = el('h3'); parseInline(h[2], el_, resolve); frag.appendChild(el_); i++; continue; }
    if (/^[-*]\s+/.test(t)) {
      flush(); const ul = el('ul');
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) { const li = el('li'); parseInline(lines[i].trim().replace(/^[-*]\s+/, ''), li, resolve); ul.appendChild(li); i++; }
      frag.appendChild(ul); continue;
    }
    if (/^\d+[.)]\s+/.test(t)) {
      flush(); const ol = el('ol');
      while (i < lines.length && /^\d+[.)]\s+/.test(lines[i].trim())) { const li = el('li'); parseInline(lines[i].trim().replace(/^\d+[.)]\s+/, ''), li, resolve); ol.appendChild(li); i++; }
      frag.appendChild(ol); continue;
    }
    para.push(t); i++;
  }
  flush();
  return frag;
}

/* ==========================================================================
   7. Citation drawer
   ========================================================================== */
let lastCiteFocus = null;
function openCitation(c, trigger) {
  lastCiteFocus = trigger || null;
  $('#drawerN').textContent = c.n;
  $('#drawerTitle').textContent = c.section || c.source || 'Citation';
  const body = $('#drawerBody');
  body.textContent = '';

  body.append(el('div', 'drawer__doc', c.source || ''));
  if (c.section) body.append(el('div', 'drawer__section', c.section));

  const meta = el('div', 'drawer__meta');
  if (c.page != null) meta.append(el('span', 'badge badge--muted', 'Page ' + c.page));
  const range = prettyDate(c.effective_from) + ' → ' + (c.effective_to ? prettyDate(c.effective_to) : 'present');
  const inforce = el('span', 'badge'); inforce.append(svgIcon('i-clock'), document.createTextNode('In force ' + range));
  meta.append(inforce);
  body.append(meta);

  if (c.excerpt) {
    const ex = el('div', 'drawer__excerpt');
    ex.textContent = c.excerpt + (c.excerpt.length >= 590 ? '…' : '');
    body.append(ex);
  }
  if (c.amendments && c.amendments.length) {
    body.append(el('div', 'drawer__amend-title', 'Amendment history'));
    const ul = el('ul', 'drawer__amend');
    c.amendments.forEach((a) => ul.append(el('li', null, a)));
    body.append(ul);
  }

  $('#drawer').classList.add('open');
  $('#drawer').setAttribute('aria-hidden', 'false');
  $('#drawerBackdrop').classList.add('open');
  setTimeout(() => $('#drawerClose').focus(), 80);
}
function closeDrawer() {
  $('#drawer').classList.remove('open');
  $('#drawer').setAttribute('aria-hidden', 'true');
  $('#drawerBackdrop').classList.remove('open');
  if (lastCiteFocus) { lastCiteFocus.focus(); lastCiteFocus = null; }
}

/* ==========================================================================
   8. Pipeline stepper
   ========================================================================== */
const STAGES = [
  { key: 'route', label: 'Understanding your question' },
  { key: 'retrieve', label: 'Searching the law' },
  { key: 'grade', label: 'Checking relevance' },
  { key: 'rewrite', label: 'Rewriting the search', optional: true },
  { key: 'generate', label: 'Writing the answer' },
];
function buildStepper() {
  const s = el('div', 'stepper');
  s.setAttribute('role', 'status');
  s.setAttribute('aria-live', 'polite');
  STAGES.forEach((stage) => {
    const step = el('div', 'step');
    step.dataset.key = stage.key;
    if (stage.optional) step.hidden = true;
    const dot = el('span', 'step__dot');
    dot.append(svgIcon('i-check'), el('span', 'step__spin'));
    const body = el('div', 'step__body');
    body.append(el('div', null, stage.label));
    step.append(dot, body);
    s.appendChild(step);
  });
  return s;
}
function stepActivate(stepper, key, detailHTML) {
  const step = $('.step[data-key="' + key + '"]', stepper);
  if (!step) return;
  const active = $('.step.is-active', stepper);
  if (active && active !== step) { active.classList.remove('is-active'); active.classList.add('is-done'); }
  if (step.hidden) step.hidden = false;
  step.classList.remove('is-done');
  step.classList.add('is-active');
  if (detailHTML) {
    let d = $('.step__detail', step);
    if (!d) { d = el('div', 'step__detail'); $('.step__body', step).appendChild(d); }
    d.innerHTML = detailHTML;   // trusted template with a textContent-escaped query inside
  }
}
function stepFinishAll(stepper) {
  $$('.step', stepper).forEach((s) => { if (!s.hidden) { s.classList.remove('is-active'); s.classList.add('is-done'); } });
}
// Escape a string for safe insertion inside the small trusted detail template.
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/* ==========================================================================
   9. The chat
   ========================================================================== */
const thread = () => $('#thread');
let busy = false;
let askBar = null;

function ensureAskBar() {
  if (askBar) { askBar.hidden = false; return; }
  askBar = el('div', 'ask__bar');
  const b = el('button', 'tool-btn');
  b.type = 'button';
  b.append(svgIcon('i-plus'), document.createTextNode('New chat'));
  b.setAttribute('aria-label', 'Start a new chat');
  b.addEventListener('click', newChat);
  askBar.appendChild(b);
  $('#askEmpty').after(askBar);
}
function newChat() {
  thread().textContent = '';
  $('#askEmpty').hidden = false;
  if (askBar) askBar.hidden = true;
  $('#input').focus();
}

function setInput(text) {
  const input = $('#input');
  input.value = text;
  input.style.height = 'auto';
  input.style.height = Math.min(input.scrollHeight, 180) + 'px';
}

function scrollToEnd() {
  const sc = $('#askScroll');
  sc.scrollTo({ top: sc.scrollHeight, behavior: 'smooth' });
}

// Entry point from chips / composer / examples that already navigated here.
function ask(question) {
  question = (question || '').trim();
  if (!question || busy) return;
  if (location.hash !== '#ask') { pendingQuestion = null; location.hash = '#ask'; }
  $('#askEmpty').hidden = true;
  ensureAskBar();

  const asOf = currentAsOf;   // snapshot the date for this turn

  const user = el('div', 'msg msg--user');
  const bubble = el('div', 'bubble'); bubble.dir = 'auto'; bubble.textContent = question;
  user.appendChild(bubble);

  const bot = el('div', 'msg msg--bot');
  bot.appendChild(el('div', 'bubble'));
  thread().append(user, bot);
  scrollToEnd();

  runPipeline(bot, question, asOf);
}

// From the home example strip: go to #ask with the question pre-filled (not sent).
function goAsk(text) {
  pendingQuestion = { text };
  if (location.hash === '#ask') { setInput(text); $('#input').focus(); }
  else location.hash = '#ask';
}

async function runPipeline(bot, question, asOf) {
  busy = true;
  $('#send').disabled = true;
  const box = $('.bubble', bot);
  box.textContent = '';
  const stepper = buildStepper();
  box.appendChild(stepper);
  scrollToEnd();

  let lastQuery = null;
  let draft = null, draftText = '', painting = false, fromCache = false;
  // Repaint the streaming draft on an animation frame (not every token).
  const paintDraft = () => {
    painting = false;
    if (!draft) return;
    draft.textContent = '';
    draft.appendChild(renderMarkdown(draftText, () => null));   // citations resolved on the final event
    scrollToEnd();
  };

  try {
    const res = await fetch('/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, as_of: asOf }),
    });

    if (!res.ok) {
      if (res.status === 429) {
        let detail = 'Too many questions, try again in a minute.';
        try { detail = detailMessage(await res.json(), detail); } catch (_) { /* ignore */ }
        return showRateLimit(bot, box, question, asOf, detail);
      }
      let detail = 'The server could not answer this one.';
      try { detail = detailMessage(await res.json(), detail); } catch (_) { /* ignore */ }
      throw new PipeError(detail);
    }

    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const frames = buffer.split('\n\n');
      buffer = frames.pop();
      for (const frame of frames) {
        if (!frame.trim()) continue;
        const name = (frame.match(/^event:\s*(.*)$/m) || [])[1];
        const dataStr = (frame.match(/^data:\s*(.*)$/m) || [])[1] || '{}';
        let data; try { data = JSON.parse(dataStr); } catch (_) { continue; }

        if (name === 'step') {
          if (data.node === 'cache') {             // cached hit: no real pipeline ran
            fromCache = true;
            stepper.hidden = true;
            if (data.query) lastQuery = data.query;
            continue;
          }
          const q = data.query;
          if (data.node === 'route') {
            stepActivate(stepper, 'route', q ? 'In statutory English: <code>' + esc(q) + '</code>' : null);
            if (q) lastQuery = q;
          } else if (data.node === 'rewrite') {
            stepActivate(stepper, 'rewrite', q ? 'New query: <code>' + esc(q) + '</code>' : null);
            if (q) lastQuery = q;
          } else {
            stepActivate(stepper, data.node);
          }
          scrollToEnd();
        } else if (name === 'token') {             // answer text, streamed as it is written
          if (!draft) {
            stepActivate(stepper, 'generate');
            draft = el('div', 'answer');
            draft.dir = 'auto';
            box.appendChild(draft);
          }
          draftText += data.text || '';
          if (!painting) { painting = true; requestAnimationFrame(paintDraft); }
        } else if (name === 'answer') {
          if (draft) { draft.remove(); draft = null; }   // replace the draft with the cited final answer
          stepFinishAll(stepper);
          renderAnswer(bot, box, data, lastQuery, fromCache);
          scrollToEnd();
        } else if (name === 'error') {
          throw new PipeError(data.message || 'Something went wrong while answering.');
        }
      }
    }
  } catch (err) {
    if (!(err instanceof PipeError) && (err instanceof TypeError)) {
      showError(bot, box, question, asOf, 'Can’t reach the server', 'Check your connection and try again.');
    } else {
      showError(bot, box, question, asOf, 'Something went wrong', err.message || 'The model may be overloaded. Please try again.');
    }
  } finally {
    busy = false;
    $('#send').disabled = false;
  }
}

class PipeError extends Error {}

// FastAPI error bodies vary: a string `detail` (HTTPException) or an array of
// field errors (422 validation). Coerce either into one readable line.
function detailMessage(j, fallback) {
  const d = j && j.detail;
  if (typeof d === 'string' && d) return d;
  if (Array.isArray(d) && d[0] && d[0].msg) return d[0].msg;
  return fallback;
}

function renderAnswer(bot, box, data, usedQuery, fromCache) {
  // Resolver maps a [n] marker to its citation object (or null if unused).
  const byN = new Map((data.citations || []).map((c) => [String(c.n), c]));
  const resolve = (n) => byN.get(String(n)) || null;

  // Collapse the finished stepper into a compact trace line, keep the query visible.
  if (usedQuery) {
    const q = el('div', 'step__detail');
    q.style.margin = '2px 0 14px';
    q.innerHTML = 'Searched the law for <code>' + esc(usedQuery) + '</code>';
    box.appendChild(q);
  }

  const ans = el('div', 'answer');
  ans.dir = 'auto';
  if (data.language === 'urdu') ans.classList.add('is-urdu');
  ans.setAttribute('aria-live', 'polite');
  ans.appendChild(renderMarkdown(data.answer, resolve));
  box.appendChild(ans);

  const hasCites = (data.citations || []).length > 0;

  // Meta row: as-of badge (only for grounded answers), language, copy.
  const meta = el('div', 'answer-meta');
  if (hasCites) {
    const b = el('span', 'badge');
    b.append(svgIcon('i-calendar'), document.createTextNode('Law in force on ' + prettyDate(data.as_of)));
    meta.append(b);
  }
  if (data.language && LANG_NAME[data.language]) {
    const lb = el('span', 'badge badge--muted');
    lb.append(svgIcon('i-globe'), document.createTextNode(LANG_NAME[data.language]));
    meta.append(lb);
  }
  if (fromCache) meta.append(el('span', 'badge badge--muted', 'From cache'));

  const tools = el('div', 'answer-tools');
  const copy = el('button', 'tool-btn');
  copy.type = 'button';
  copy.append(svgIcon('i-copy'), document.createTextNode('Copy'));
  copy.setAttribute('aria-label', 'Copy answer');
  copy.addEventListener('click', () => copyText(data.answer, copy));
  tools.appendChild(copy);
  meta.appendChild(tools);
  box.appendChild(meta);

  // Sources summary (clickable rows that open the drawer).
  if (hasCites) {
    const list = el('div', 'src-list');
    data.citations.forEach((c) => {
      const row = el('button', 'src-row');
      row.type = 'button';
      row.append(el('span', 'n', String(c.n)));
      row.append(el('span', 'src-title', c.section || c.source));
      const metaTxt = 'p. ' + c.page + ' · ' + prettyDate(c.effective_from) + ' → ' + (c.effective_to ? prettyDate(c.effective_to) : 'present');
      row.append(el('span', 'src-meta', metaTxt));
      row.addEventListener('click', () => openCitation(c, row));
      list.appendChild(row);
    });
    box.appendChild(list);
  }
}

function copyText(text, btn) {
  const done = () => { const old = btn.lastChild; btn.lastChild.textContent = 'Copied'; setTimeout(() => { if (btn.lastChild) btn.lastChild.textContent = 'Copy'; }, 1600); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
  } else fallbackCopy(text, done);
}
function fallbackCopy(text, done) {
  const ta = el('textarea'); ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); done(); } catch (_) { /* ignore */ }
  document.body.removeChild(ta);
}

/* --- error / rate-limit cards --------------------------------------------- */
function errorCard(title, msg) {
  const card = el('div', 'err');
  card.append(svgIcon('i-warn'));
  const body = el('div', 'err__body');
  body.append(el('div', 'err__title', title), el('div', 'err__msg', msg));
  const actions = el('div', 'err__actions');
  body.append(actions);
  card.append(body);
  return { card, actions };
}
function showError(bot, box, question, asOf, title, msg) {
  box.textContent = '';
  const { card, actions } = errorCard(title, msg);
  const retry = el('button', 'btn btn-secondary btn-sm', 'Retry');
  retry.type = 'button';
  retry.addEventListener('click', () => runPipeline(bot, question, asOf));
  actions.append(retry);
  box.appendChild(card);
  scrollToEnd();
}
function showRateLimit(bot, box, question, asOf, detail) {
  box.textContent = '';
  const { card, actions } = errorCard('One moment', detail);
  const retry = el('button', 'btn btn-secondary btn-sm');
  retry.type = 'button';
  retry.disabled = true;
  actions.append(retry);
  box.appendChild(card);
  scrollToEnd();

  let left = 60;
  const tick = () => {
    if (left <= 0) {
      retry.disabled = false;
      retry.textContent = 'Retry now';
      retry.onclick = () => runPipeline(bot, question, asOf);
      return;
    }
    retry.textContent = 'Retry in ' + left + 's';
    left--;
    setTimeout(tick, 1000);
  };
  tick();
}

/* ==========================================================================
   10. Composer wiring
   ========================================================================== */
function initComposer() {
  const form = $('#composer'), input = $('#input');
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const q = input.value.trim();
    if (!q || busy) return;
    setInput('');
    input.style.height = 'auto';
    ask(q);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 180) + 'px';
  });
}

/* ==========================================================================
   11. Global wiring: menus, drawer, nav toggle, keyboard
   ========================================================================== */
function closeMenus() {
  $('#themeMenu').classList.remove('open');
  $('#themeBtn').setAttribute('aria-expanded', 'false');
  $('#asofPop').classList.remove('open');
  $('#asofBtn').setAttribute('aria-expanded', 'false');
}
function initGlobal() {
  document.addEventListener('click', closeMenus);

  $('#navToggle').addEventListener('click', (e) => {
    e.stopPropagation();
    const open = $('#navLinks').classList.toggle('open');
    $('#navToggle').setAttribute('aria-expanded', String(open));
  });
  $$('[data-link]').forEach((a) => a.addEventListener('click', () => { $('#navLinks').classList.remove('open'); }));

  $('#drawerClose').addEventListener('click', closeDrawer);
  $('#drawerBackdrop').addEventListener('click', closeDrawer);

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if ($('#drawer').classList.contains('open')) closeDrawer();
      else closeMenus();
    }
  });

  window.addEventListener('hashchange', route);
}

/* ==========================================================================
   Boot
   ========================================================================== */
function init() {
  initThemes();
  initExamples();
  initStory();
  initDocs();
  initMetrics();
  initAsOf();
  initComposer();
  initGlobal();
  route();
}
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
else init();
