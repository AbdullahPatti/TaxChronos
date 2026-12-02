'use strict';
/* TaxChronos: landing page and Q&A.
   POST /chat {question} -> Server-Sent Events:
     step {node, query} · token {text} · answer {answer, citations[], language} · error {message}
   A 429 arrives as a plain HTTP error before the stream starts. */

const $ = (sel, root = document) => root.querySelector(sel);
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function icon(id) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
  use.setAttribute('href', '#' + id);
  svg.appendChild(use);
  return svg;
}
const isUrdu = (s) => /[؀-ۿ]/.test(s);

const EXAMPLES = [
  { q: 'What is the withholding tax rate on dividends?', tag: 'English' },
  { q: 'freelancer ki income pe tax kitna hai?', tag: 'Roman Urdu' },
  { q: 'آئی ٹی ایکسپورٹ پر ٹیکس کی شرح کیا ہے؟', tag: 'اردو' },
  { q: 'Who has to register for sales tax?', tag: 'English' },
];

/* ---------- views ---------- */
let pending = null;

function show() {
  const view = location.hash === '#ask' ? 'ask' : 'home';
  document.body.dataset.view = view;
  $('#view-home').hidden = view !== 'home';
  $('#view-ask').hidden = view !== 'ask';
  $('#newChat').hidden = view !== 'ask' || !$('#thread').childElementCount;
  closeDrawer();
  if (view === 'ask') {
    if (pending) { const q = pending; pending = null; ask(q); }
    // on phones, focusing would pop the keyboard over the suggestions
    else if (matchMedia('(pointer: fine)').matches) setTimeout(() => $('#input').focus(), 50);
  } else window.scrollTo(0, 0);
}
function goAsk(question) {
  pending = question || null;
  if (location.hash === '#ask') show(); else location.hash = '#ask';
}

/* ---------- landing ---------- */
function initHome() {
  if (matchMedia('(max-width: 560px)').matches) $('#heroInput').placeholder = 'Ask a tax question';
  const tries = $('#heroTry');
  tries.append(el('span', null, 'Try'));
  EXAMPLES.slice(0, 3).forEach(({ q }) => {
    const b = el('button', isUrdu(q) ? 'is-urdu' : null, q);
    b.type = 'button';
    if (isUrdu(q)) { b.dir = 'rtl'; b.style.fontFamily = 'var(--urdu)'; }
    b.addEventListener('click', () => goAsk(q));
    tries.append(b);
  });
  $('#heroForm').addEventListener('submit', (e) => {
    e.preventDefault();
    const q = $('#heroInput').value.trim();
    if (q.length < 2) return $('#heroInput').focus();
    $('#heroInput').value = '';
    goAsk(q);
  });
}

function initSuggestions() {
  const list = $('#suggest');
  EXAMPLES.forEach(({ q, tag }) => {
    const li = el('li'), b = el('button');
    b.type = 'button';
    const text = el('span', isUrdu(q) ? 'is-urdu' : null, q);
    if (isUrdu(q)) text.dir = 'rtl';
    b.append(text, el('small', null, tag), icon('i-arrow'));
    b.addEventListener('click', () => ask(q));
    li.append(b);
    list.append(li);
  });
}

/* ---------- safe markdown (model output never goes through innerHTML) ---------- */
function inline(str, parent, resolve) {
  const RE = /\*\*([\s\S]+?)\*\*|`([^`]+)`|\*([^*\s][^*]*?)\*|\[(\d+)\]/g;
  let last = 0, m;
  while ((m = RE.exec(str))) {
    if (m.index > last) parent.append(str.slice(last, m.index));
    if (m[1] != null) { const s = el('strong'); inline(m[1], s, resolve); parent.append(s); }
    else if (m[2] != null) parent.append(el('code', null, m[2]));
    else if (m[3] != null) { const s = el('em'); inline(m[3], s, resolve); parent.append(s); }
    // <wbr> lets "hai[1][2][3]" wrap between pills; Safari will not break between inline-blocks on its own
    else parent.append(document.createElement('wbr'), citeButton(m[4], resolve(m[4])));
    last = RE.lastIndex;
  }
  if (last < str.length) parent.append(str.slice(last));
}
function markdown(text, resolve = () => null) {
  const frag = document.createDocumentFragment();
  const lines = String(text || '').replace(/\r\n/g, '\n').split('\n');
  let para = [];
  const flush = () => { if (para.length) { const p = el('p'); inline(para.join(' '), p, resolve); frag.append(p); para = []; } };
  for (let i = 0; i < lines.length; i++) {
    const t = lines[i].trim();
    if (!t) { flush(); continue; }
    const h = t.match(/^#{1,4}\s+(.*)$/);
    if (h) { flush(); const e = el('h3'); inline(h[1], e, resolve); frag.append(e); continue; }
    const list = /^[-*•]\s+/.test(t) ? ['ul', /^[-*•]\s+/] : /^\d+[.)]\s+/.test(t) ? ['ol', /^\d+[.)]\s+/] : null;
    if (list) {
      flush();
      const ul = el(list[0]);
      while (i < lines.length && list[1].test(lines[i].trim())) {
        const li = el('li'); inline(lines[i].trim().replace(list[1], ''), li, resolve); ul.append(li); i++;
      }
      i--; frag.append(ul); continue;
    }
    para.push(t);
  }
  flush();
  return frag;
}
function citeButton(n, c) {
  if (!c) return el('span', 'cite cite--static', n);
  const b = el('button', 'cite', n);
  b.type = 'button';
  b.setAttribute('aria-label', 'Source ' + n + ': ' + (c.section || c.source));
  b.addEventListener('click', () => openDrawer(c, b));
  return b;
}

/* ---------- citation drawer ---------- */
let returnFocus = null;
function openDrawer(c, from) {
  returnFocus = from;
  $('#drawerN').textContent = c.n;
  $('#drawerTitle').textContent = c.section || c.source;
  const body = $('#drawerBody');
  body.textContent = '';
  body.append(el('div', 'drawer__doc', [c.source, c.page != null && 'page ' + c.page].filter(Boolean).join(' · ')));
  if (c.excerpt) body.append(el('div', 'drawer__excerpt', c.excerpt.trim() + (c.excerpt.length >= 590 ? '…' : '')));
  if (c.amendments && c.amendments.length) {
    body.append(el('div', 'drawer__label', 'Amendment notes'));
    const ul = el('ul');
    c.amendments.forEach((a) => ul.append(el('li', null, a)));
    body.append(ul);
  }
  $('#drawer').classList.add('open');
  $('#drawer').setAttribute('aria-hidden', 'false');
  $('#scrim').hidden = false;
  setTimeout(() => $('#drawerClose').focus(), 60);
}
function closeDrawer() {
  if (!$('#drawer').classList.contains('open')) return;
  $('#drawer').classList.remove('open');
  $('#drawer').setAttribute('aria-hidden', 'true');
  $('#scrim').hidden = true;
  if (returnFocus) returnFocus.focus();
  returnFocus = null;
}

/* ---------- chat ---------- */
const STATUS = {
  route: 'Reading your question',
  retrieve: 'Searching the law',
  grade: 'Checking what came back',
  rewrite: 'Trying a sharper search',
  generate: 'Writing the answer',
};
let busy = false;

function scrollDown() { const s = $('#chatScroll'); s.scrollTop = s.scrollHeight; }

function ask(question) {
  question = (question || '').trim();
  if (question.length < 2 || busy) return;
  $('#empty').hidden = true;
  $('#newChat').hidden = false;
  const q = el('div', 'q' + (isUrdu(question) ? ' is-urdu' : ''), question);
  q.dir = 'auto';
  const a = el('div', 'a');
  $('#thread').append(q, a);
  run(a, question);
}

async function run(a, question) {
  busy = true;
  $('#send').disabled = true;
  a.textContent = '';
  const status = el('div', 'status');
  status.setAttribute('role', 'status');
  const label = el('span', null, STATUS.route);
  status.append(el('span', 'status__dot'), label);
  a.append(status);
  scrollDown();

  let query = null, draft = null, text = '', queued = false;
  const paint = () => {
    queued = false;
    if (!draft) return;
    draft.textContent = '';
    draft.append(markdown(text));
    scrollDown();
  };

  try {
    const res = await fetch('/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question }),
    });
    if (!res.ok) {
      const detail = await res.json().then(readDetail, () => null);
      if (res.status === 429) return rateLimited(a, question, detail);
      throw new Error(detail || 'The server could not answer this one.');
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
        const name = (frame.match(/^event:\s*(.*)$/m) || [])[1];
        let data;
        try { data = JSON.parse((frame.match(/^data:\s*(.*)$/m) || [])[1] || '{}'); } catch (_) { continue; }

        if (name === 'step') {
          if (data.query) query = data.query;
          // a step event means that node finished, so show what runs next
          const next = { route: 'retrieve', retrieve: 'grade', grade: 'generate', rewrite: 'rewrite' }[data.node];
          if (next) label.textContent = STATUS[next];
        } else if (name === 'token') {
          if (!draft) {
            status.remove();
            draft = el('div', 'answer is-writing');
            draft.dir = 'auto';
            a.append(draft);
          }
          text += data.text || '';
          if (!queued) { queued = true; requestAnimationFrame(paint); }
        } else if (name === 'answer') {
          a.textContent = '';
          renderAnswer(a, data, query);
        } else if (name === 'error') {
          throw new Error(data.message);
        }
      }
    }
    if (!a.querySelector('.answer')) throw new Error('The answer was cut off.');
  } catch (err) {
    failed(a, question, err instanceof TypeError ? 'Can’t reach the server. Check your connection.' : err.message);
  } finally {
    busy = false;
    $('#send').disabled = false;
  }
}

function readDetail(j) {
  const d = j && j.detail;
  return typeof d === 'string' ? d : Array.isArray(d) && d[0] ? d[0].msg : null;
}

function renderAnswer(a, data, query) {
  const cites = data.citations || [];
  const byN = new Map(cites.map((c) => [String(c.n), c]));

  if (query && cites.length) {
    const t = el('div', 'trace', 'Searched for ');
    t.append(el('code', null, query));
    a.append(t);
  }
  const ans = el('div', 'answer' + (data.language === 'urdu' ? ' is-urdu' : ''));
  ans.dir = 'auto';
  ans.append(markdown(data.answer, (n) => byN.get(String(n))));
  a.append(ans);

  if (cites.length) {
    const box = el('div', 'sources');
    box.append(el('div', 'sources__label', 'Sources'));
    cites.forEach((c) => {
      const row = el('button', 'src');
      row.type = 'button';
      row.append(el('span', 'cite', c.n), el('span', 'src__title', c.section || c.source),
        el('span', 'src__doc', c.source + (c.page != null ? ' · p. ' + c.page : '')));
      row.addEventListener('click', () => openDrawer(c, row));
      box.append(row);
    });
    a.append(box);
  }

  const tools = el('div', 'tools');
  const copy = el('button', 'tool');
  copy.type = 'button';
  const copyLabel = el('span', null, 'Copy');
  copy.append(icon('i-copy'), copyLabel);
  copy.addEventListener('click', () => {
    navigator.clipboard.writeText(data.answer).then(() => {
      copyLabel.textContent = 'Copied';
      setTimeout(() => { copyLabel.textContent = 'Copy'; }, 1500);
    }, () => {});
  });
  tools.append(copy);
  a.append(tools);
  scrollDown();
}

function errorCard(a, title, message) {
  a.textContent = '';
  const card = el('div', 'err');
  const body = el('div');
  body.append(el('b', null, title), el('p', null, message));
  const retry = el('button', 'btn btn--ghost', 'Try again');
  retry.type = 'button';
  card.append(body, retry);
  a.append(card);
  scrollDown();
  return retry;
}
function failed(a, question, message) {
  const retry = errorCard(a, 'Something went wrong', message || 'Please try again.');
  retry.addEventListener('click', () => !busy && run(a, question));
}
function rateLimited(a, question, detail) {
  const retry = errorCard(a, 'One moment', detail || 'Too many questions, try again in a minute.');
  retry.disabled = true;
  let left = 60;
  const tick = () => {
    if (left <= 0) { retry.disabled = false; retry.textContent = 'Try again'; return; }
    retry.textContent = 'Try again in ' + left-- + 's';
    setTimeout(tick, 1000);
  };
  tick();
  retry.addEventListener('click', () => !busy && run(a, question));
}

function newChat() {
  if (busy) return;
  $('#thread').textContent = '';
  $('#empty').hidden = false;
  $('#newChat').hidden = true;
  $('#input').focus();
}

/* ---------- composer ---------- */
function initComposer() {
  const form = $('#composer'), input = $('#input');
  const fit = () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 200) + 'px'; };
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    if (busy || input.value.trim().length < 2) return;
    const q = input.value;
    input.value = '';
    fit();
    ask(q);
  });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  input.addEventListener('input', fit);
}

/* ---------- phone keyboard ----------
   When the keyboard opens, iOS Safari scrolls the whole page instead of resizing it, so the header and
   composer float. Pin the Q&A view to the visible area and undo that scroll. */
function initViewport() {
  const vv = window.visualViewport;
  if (!vv) return;
  const fit = () => {
    document.documentElement.style.setProperty('--app-h', vv.height + 'px');
    if (document.body.dataset.view === 'ask' && window.scrollY) window.scrollTo(0, 0);
  };
  vv.addEventListener('resize', fit);
  vv.addEventListener('scroll', fit);
  fit();
}

/* ---------- boot ---------- */
function init() {
  initViewport();
  initHome();
  initSuggestions();
  initComposer();
  $('#newChat').addEventListener('click', newChat);
  $('#drawerClose').addEventListener('click', closeDrawer);
  $('#scrim').addEventListener('click', closeDrawer);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });
  window.addEventListener('hashchange', show);
  show();
}
init();
