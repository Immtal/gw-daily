/* 引力波每日公告 —— 纯前端，读取 data/index.json 与 data/batch-<date>.json
   路由（hash）：
     #/            最新一次公告
     #/archive     每月归档
     #/2026-12     某月
     #/2026-12-02  某天
*/

const $ = (sel, root = document) => root.querySelector(sel);

const WD = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
const MONTHS_CN = ['1 月', '2 月', '3 月', '4 月', '5 月', '6 月',
                   '7 月', '8 月', '9 月', '10 月', '11 月', '12 月'];

const store = {
  index: null,
  batches: new Map(),
  query: '',
};

/* ------------------------------------------------------------------ */
/* 工具 */
function esc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function weekdayOf(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  return WD[new Date(Date.UTC(y, m - 1, d)).getUTCDay()];
}

function fmtDay(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  return `${y} 年 ${m} 月 ${d} 日`;
}

function fmtMonth(ym) {
  const [y, m] = ym.split('-').map(Number);
  return `${y} 年 ${MONTHS_CN[m - 1]}`;
}

function monthOf(iso) { return iso.slice(0, 7); }

async function getJSON(url) {
  const res = await fetch(url, { cache: 'no-store' });
  if (!res.ok) throw new Error(`${res.status} ${url}`);
  return res.json();
}

/* ------------------------------------------------------------------ */
/* 主题 */
function initTheme() {
  const forced = new URL(location.href).searchParams.get('theme');
  const saved = localStorage.getItem('gw-theme');
  // 默认浅色；只有你手动切过深色才记住（不跟随系统，避免打开就是深色）
  const theme = (forced === 'dark' || forced === 'light')
    ? forced
    : (saved || 'light');
  document.documentElement.dataset.theme = theme;
  $('#theme-toggle').textContent = theme === 'dark' ? '☀' : '◐';
  $('#theme-toggle').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    localStorage.setItem('gw-theme', next);
    $('#theme-toggle').textContent = next === 'dark' ? '☀' : '◐';
  });
}

/* ------------------------------------------------------------------ */
/* 阅读字号 */
function initReadSize() {
  const order = ['s', 'm', 'l'];
  let size = localStorage.getItem('gw-read');
  if (!order.includes(size)) size = 'm';
  const btn = $('#read-toggle');
  const apply = (v) => {
    document.documentElement.dataset.read = v;
    btn.style.fontSize = { s: '11px', m: '13px', l: '15px' }[v];
    btn.title = { s: '字号：小（点击切换）', m: '字号：标准（点击切换）', l: '字号：大（点击切换）' }[v];
  };
  apply(size);
  btn.addEventListener('click', () => {
    size = order[(order.indexOf(size) + 1) % order.length];
    localStorage.setItem('gw-read', size);
    apply(size);
  });
}

/* ------------------------------------------------------------------ */
/* 数据 */
async function loadBatch(date) {
  if (store.batches.has(date)) return store.batches.get(date);
  const data = await getJSON(`data/batch-${date}.json`);
  store.batches.set(date, data);
  return data;
}

function batchesByMonth() {
  const map = new Map();
  for (const b of store.index.batches || []) {
    const m = monthOf(b.date);
    if (!map.has(m)) map.set(m, { month: m, days: [], gw: 0, total: 0 });
    const entry = map.get(m);
    entry.days.push(b);
    entry.gw += b.gw_count || 0;
    entry.total += 1;
  }
  return [...map.values()];
}

/* ------------------------------------------------------------------ */
/* 片段 */
function noticeHTML() {
  const idx = store.index || {};
  const blocks = [];
  const gaps = idx.gaps || [];
  if (idx.notice && idx.notice.text) blocks.push(idx.notice.text);
  if (gaps.length) {
    blocks.push(`抓取缺口：${gaps.slice(0, 5).join('、')} 的公告未能获取（当日运行失败）。`);
  }
  if (!blocks.length) return '';
  const cls = gaps.length ? 'notice bad' : 'notice';
  return `<div class="${cls}">${blocks.map((t) => `<p>${esc(t)}</p>`).join('')}</div>`;
}

function crumbs(items) {
  const parts = items.map((it, i) => {
    const sep = i ? '<span class="sep">/</span>' : '';
    return it.href
      ? `${sep}<a href="${esc(it.href)}">${esc(it.label)}</a>`
      : `${sep}<span>${esc(it.label)}</span>`;
  });
  return `<nav class="crumbs">${parts.join('')}</nav>`;
}

function confLabel(p) {
  if (p.gw_confidence === 'high') return ['high', '高置信'];
  if (p.judge_mode === 'override_include') return ['high', '人工收录'];
  return ['medium', '中置信'];
}

function paperHTML(p, i) {
  const authors = p.authors || [];
  const authorText = authors.length > 8
    ? `${authors.slice(0, 8).join(', ')} 等 ${authors.length} 位`
    : authors.join(', ');
  const [confCls, confText] = confLabel(p);
  const cats = (p.categories || []).slice(0, 4)
    .map((c) => `<span>${esc(c)}</span>`).join('');
  const pending = p.translation_status === 'ok' ? ''
    : '<span class="pending">待补译</span>';

  const zh = p.abstract_zh
    ? `<p class="abstract-zh">${esc(p.abstract_zh)}</p>`
    : '<p class="abstract-zh missing">中文摘要尚未生成，将在下一次运行自动补译。</p>';

  const ev = (p.gw_evidence || []).slice(0, 6).join('、');

  return `
  <article class="paper">
    <div class="paper-meta">
      <span class="idx">${i + 1}</span>
      <a class="pid" href="${esc(p.abs_url)}" target="_blank" rel="noopener">arXiv:${esc(p.id)}</a>
      <span class="conf ${confCls}"><span class="dot"></span>${confText}</span>
      ${pending}
      <span class="cats">${cats}</span>
    </div>
    <h2><a href="${esc(p.abs_url)}" target="_blank" rel="noopener">${esc(p.title)}</a></h2>
    <p class="authors">${esc(authorText)}</p>
    ${zh}
    <details>
      <summary>英文原文摘要</summary>
      <p>${esc(p.abstract)}</p>
    </details>
    <div class="paper-foot">
      <span class="evidence">${ev ? `<em>标签</em> ${esc(ev)}` : ''}</span>
      <span class="links">
        <a href="${esc(p.abs_url)}" target="_blank" rel="noopener">摘要页</a>
        <a href="${esc(p.pdf_url)}" target="_blank" rel="noopener">PDF</a>
      </span>
    </div>
  </article>`;
}

function filterPapers(papers) {
  const q = store.query.trim().toLowerCase();
  if (!q) return papers;
  return papers.filter((p) => [p.title, p.abstract, p.abstract_zh,
    (p.authors || []).join(' '), p.id].filter(Boolean).join(' ').toLowerCase().includes(q));
}

function ledeHTML(batch) {
  const approx = (batch.source || '').startsWith('OAI')
    ? '<span class="approx">该批为补抓归档，篇数为近似值</span>' : '';
  return `<p class="lede">本次公告共 ${batch.total_new ?? 0} 篇新论文，其中 <strong>${batch.gw_count ?? 0}</strong> 篇与引力波相关。${approx}</p>`;
}

function renderMath(root) {
  if (typeof renderMathInElement !== 'function') {
    window.addEventListener('load', () => renderMath(root), { once: true });
    return;
  }
  try {
    renderMathInElement(root, {
      delimiters: [
        { left: '$$', right: '$$', display: true },
        { left: '$', right: '$', display: false },
        { left: '\\(', right: '\\)', display: false },
        { left: '\\[', right: '\\]', display: true },
      ],
      throwOnError: false,
      ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code'],
    });
  } catch (err) { /* 公式渲染失败不影响正文 */ }
}

function papersSection(batch) {
  const papers = batch.papers || [];
  if (!papers.length) {
    return `<div class="empty">
      <p>这次公告（${esc(batch.date)}）里没有检索到与引力波相关的论文。</p>
      <p>可能是节假日顺延后的一批，也可能当天确实没有相关工作。</p>
    </div>`;
  }
  return `
    <div class="toolbar">
      <div class="search-wrap">
        <input id="search" type="search" placeholder="搜索标题、摘要、作者…"
               autocomplete="off" aria-label="搜索论文">
      </div>
      <span class="count-hint" id="count-hint">${papers.length} 篇</span>
    </div>
    <section class="papers" id="paper-list">
      ${filterPapers(papers).map(paperHTML).join('')}
    </section>`;
}

function bindPapers(batch) {
  const input = $('#search');
  const hint = $('#count-hint');
  const list = $('#paper-list');
  if (!input || !list) return;
  const render = () => {
    const items = filterPapers(batch.papers || []);
    hint.textContent = items.length
      ? `${items.length} 篇`
      : '没有匹配';
    list.innerHTML = items.length
      ? items.map(paperHTML).join('')
      : '<div class="empty"><p>没有匹配的论文。</p><p>试试更短的关键词。</p></div>';
    renderMath(list);
    attachExpanders();
  };
  input.addEventListener('input', (e) => { store.query = e.target.value; render(); });
  attachExpanders();
}

function attachExpanders() {
  renderMath(document.body);
  document.querySelectorAll('.abstract-zh').forEach((el) => {
    if (el.scrollHeight <= el.clientHeight + 6) return;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'more';
    btn.textContent = '展开全文';
    btn.addEventListener('click', () => {
      const open = el.classList.toggle('open');
      btn.textContent = open ? '收起' : '展开全文';
    });
    el.insertAdjacentElement('afterend', btn);
  });
}

/* ------------------------------------------------------------------ */
/* 视图 */
async function viewLatest() {
  const idx = store.index;
  const main = $('#main');
  if (!idx.latest) {
    main.innerHTML = `<div class="empty"><p>还没有数据。</p>
      <p>第一次运行完成后，这里会显示最新公告。</p></div>`;
    document.title = '引力波每日公告';
    return;
  }
  store.query = '';
  const batch = await loadBatch(idx.latest);
  main.innerHTML = `
    <p class="kicker">最新公告 · ${esc(idx.latest)}</p>
    <h1 class="date-line">${esc(fmtDay(idx.latest))}<span class="wd">${esc(weekdayOf(idx.latest))}</span></h1>
    ${ledeHTML(batch)}
    ${noticeHTML()}
    ${papersSection(batch)}`;
  document.title = `${fmtDay(idx.latest)} · 引力波每日公告`;
  bindPapers(batch);
}

async function viewArchive() {
  const months = batchesByMonth();
  const days = months.reduce((n, m) => n + m.days.length, 0);
  const gw = months.reduce((n, m) => n + m.gw, 0);
  $('#main').innerHTML = `
    <h1 class="page-title">每月归档</h1>
    <p class="page-sub">共 ${days} 个公告日 · ${gw} 篇引力波论文</p>
    <div class="months">
      ${months.map((m) => `
        <a class="month-card" href="#/${m.month}">
          <span class="m-icon" aria-hidden="true">${folderIcon()}</span>
          <span class="m-label">${esc(fmtMonth(m.month))}</span>
          <span class="m-sub">${m.days.length} 个公告日 · ${m.gw} 篇</span>
          <span class="m-arrow">查看 →</span>
        </a>`).join('')}
    </div>`;
  document.title = '每月归档 · 引力波每日公告';
}

function folderIcon() {
  return `<svg width="26" height="26" viewBox="0 0 24 24" fill="none"
    stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">
    <path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l1.6 2H19.5A1.5 1.5 0 0 1 21 9.5v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/>
  </svg>`;
}

async function viewMonth(month) {
  const entry = batchesByMonth().find((m) => m.month === month);
  const main = $('#main');
  if (!entry) {
    main.innerHTML = `${crumbs([{ href: '#/archive', label: '每月归档' }, { label: '未找到' }])}
      <div class="empty"><p>这个月没有公告记录。</p>
      <p><a href="#/archive">返回归档</a></p></div>`;
    return;
  }
  main.innerHTML = `
    ${crumbs([{ href: '#/archive', label: '每月归档' }, { label: fmtMonth(month) }])}
    <h1 class="page-title">${esc(fmtMonth(month))}</h1>
    <p class="page-sub">${entry.days.length} 个公告日 · ${entry.gw} 篇引力波论文</p>
    <ul class="days">
      ${entry.days.map((d) => {
        const day = Number(d.date.slice(8, 10));
        return `<li>
          <a class="day-row" href="#/${esc(d.date)}">
            <span class="day-num">${day} 日</span>
            <span class="day-wd">${esc(weekdayOf(d.date))}</span>
            <span class="day-spacer"></span>
            <span class="day-count${d.gw_count ? '' : ' zero'}">${d.gw_count} 篇</span>
            <span class="day-arrow">→</span>
          </a>
        </li>`;
      }).join('')}
    </ul>`;
  document.title = `${fmtMonth(month)} · 引力波每日公告`;
}

async function viewDay(iso) {
  const main = $('#main');
  const known = (store.index.batches || []).find((b) => b.date === iso);
  if (!known) {
    main.innerHTML = `${crumbs([{ href: '#/archive', label: '每月归档' }, { label: iso }])}
      <div class="empty"><p>没有 ${esc(iso)} 这一天的记录。</p>
      <p><a href="#/archive">返回归档</a></p></div>`;
    return;
  }
  let batch;
  try {
    batch = await loadBatch(iso);
  } catch (err) {
    main.innerHTML = `<div class="empty"><p>这一天的数据加载失败。</p><p>${esc(err.message)}</p></div>`;
    return;
  }
  store.query = '';
  const month = monthOf(iso);
  main.innerHTML = `
    ${crumbs([
      { href: '#/archive', label: '每月归档' },
      { href: `#/${month}`, label: fmtMonth(month) },
      { label: `${Number(iso.slice(8, 10))} 日` },
    ])}
    <p class="kicker">公告日期</p>
    <h1 class="date-line">${esc(fmtDay(iso))}<span class="wd">${esc(weekdayOf(iso))}</span></h1>
    ${ledeHTML(batch)}
    ${papersSection(batch)}`;
  document.title = `${fmtDay(iso)} · 引力波每日公告`;
  bindPapers(batch);
}

/* ------------------------------------------------------------------ */
/* 路由 */
function parseHash() {
  const raw = decodeURIComponent(location.hash.replace(/^#\/?/, '')).trim();
  if (!raw || raw === 'latest') return { view: 'latest' };
  if (raw === 'archive') return { view: 'archive' };
  if (/^\d{4}-\d{2}$/.test(raw)) return { view: 'month', month: raw };
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return { view: 'day', date: raw };
  return { view: 'latest' };
}

function markNav(view) {
  document.querySelectorAll('[data-nav]').forEach((a) => {
    const on = (view === 'archive' || view === 'month' || view === 'day')
      ? a.dataset.nav === 'archive'
      : a.dataset.nav === 'latest';
    a.classList.toggle('is-active', on);
  });
}

async function route() {
  if (!store.index) return;
  const r = parseHash();
  markNav(r.view);
  try {
    if (r.view === 'archive') await viewArchive();
    else if (r.view === 'month') await viewMonth(r.month);
    else if (r.view === 'day') await viewDay(r.date);
    else await viewLatest();
  } catch (err) {
    console.error(err);
    $('#main').innerHTML = `<div class="empty"><p>页面加载失败。</p><p>${esc(err.message)}</p></div>`;
  }
  window.scrollTo({ top: 0, behavior: 'instant' in window ? 'instant' : 'auto' });
}

/* ------------------------------------------------------------------ */
async function boot() {
  initTheme();
  initReadSize();
  try {
    store.index = await getJSON('data/index.json');
  } catch (err) {
    $('#main').innerHTML = `<div class="empty"><p>无法读取数据文件。</p><p>${esc(err.message)}</p></div>`;
    return;
  }
  const total = (store.index.batches || []).reduce((n, b) => n + (b.gw_count || 0), 0);
  $('#foot-note').textContent = `已归档 ${(store.index.batches || []).length} 个公告日 · ${total} 篇`;

  // 兼容旧的 ?d=YYYY-MM-DD 链接
  if (!location.hash) {
    const d = new URL(location.href).searchParams.get('d');
    if (d) { location.replace(`#/${d}`); return; }
  }
  window.addEventListener('hashchange', route);
  await route();
}

boot();
