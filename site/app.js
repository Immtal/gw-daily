/* 引力波每日公告 —— 纯前端，读取 data/index.json 与 data/batch-<date>.json */

const $ = (sel) => document.querySelector(sel);

const state = {
  index: null,
  date: null,
  papers: [],
  query: '',
};

const WEEKDAY = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function esc(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function fmtDate(iso) {
  if (!iso) return '—';
  const [y, m, d] = iso.split('-').map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return `${y} 年 ${m} 月 ${d} 日 · ${WEEKDAY[dt.getUTCDay()]}`;
}

function todayISO() {
  const now = new Date();
  const y = now.getFullYear(), m = String(now.getMonth() + 1).padStart(2, '0'),
        d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

async function getJSON(url) {
  const res = await fetch(url, { cache: 'no-store' });
  if (!res.ok) throw new Error(`${res.status} ${url}`);
  return res.json();
}

/* ------------------------------------------------------------------ */
function renderHeader(idx) {
  document.title = `${idx.title} · ${idx.latest || ''}`;
  $('#site-title').textContent = idx.title;
  $('#site-sub').textContent = idx.subtitle || '';
  $('#announce-date').textContent = idx.latest ? `公告 ${idx.latest}` : '暂无数据';
  $('#gen-time').textContent = idx.generated_at
    ? `生成于 ${idx.generated_at.replace('T', ' ').replace('Z', ' UTC')}`
    : '';

  const gaps = idx.gaps || [];
  const msgs = [];
  if (idx.notice && idx.notice.text) msgs.push(idx.notice.text);
  if (idx.latest && idx.latest !== todayISO() && !msgs.length) {
    msgs.push(`本页展示的是最近一次公告（${idx.latest}）。周末与 arXiv 节假日不发布新公告，属正常情况。`);
  }
  if (gaps.length) {
    msgs.push(`抓取缺口：${gaps.slice(0, 5).join('、')} 的公告未能获取（当日运行失败）。`);
  }
  const box = $('#notice');
  if (msgs.length) {
    box.innerHTML = msgs.map((m) => `<div>${esc(m)}</div>`).join('');
    box.classList.remove('hidden');
    box.classList.toggle('err', gaps.length > 0);
  } else {
    box.classList.add('hidden');
  }

  const sel = $('#date-select');
  sel.innerHTML = (idx.batches || [])
    .map((b) => `<option value="${esc(b.date)}">${esc(b.date)}（${b.gw_count} 篇）</option>`)
    .join('');
  sel.onchange = () => loadBatch(sel.value);
}

function renderStats(batch) {
  const papers = batch.papers || [];
  $('#stat-gw').textContent = papers.length;
  $('#stat-total').textContent = batch.total_new ?? 0;
  $('#stat-pending').textContent = papers.filter((p) => p.translation_status !== 'ok').length;
}

function chipFor(p) {
  if (p.gw_confidence === 'high') return '<span class="chip high">高置信</span>';
  if (p.judge_mode === 'override_include') return '<span class="chip override">人工收录</span>';
  return '<span class="chip med">中置信</span>';
}

function cardHTML(p) {
  const authors = p.authors || [];
  const authorText = authors.length > 6
    ? `${authors.slice(0, 6).join(', ')} 等 ${authors.length} 位作者`
    : authors.join(', ');

  const cats = (p.categories || []).slice(0, 3)
    .map((c) => `<span class="chip">${esc(c)}</span>`).join('');

  const pendingChip = p.translation_status === 'ok' ? ''
    : '<span class="chip pending">待补译</span>';

  const zh = p.abstract_zh
    ? `<p class="zh">${esc(p.abstract_zh)}</p>`
    : '<p class="zh missing">中文摘要尚未生成（将在下一次运行自动补译）。</p>';

  const evidence = (p.gw_evidence || []).slice(0, 5).join('、');

  return `
  <article class="card" data-id="${esc(p.id)}">
    <div class="card-head">
      <a class="aid" href="${esc(p.abs_url)}" target="_blank" rel="noopener">arXiv:${esc(p.id)}</a>
      ${chipFor(p)}${cats}${pendingChip}
    </div>
    <h2><a href="${esc(p.abs_url)}" target="_blank" rel="noopener">${esc(p.title)}</a></h2>
    <p class="authors">${esc(authorText)}</p>
    ${zh}
    <details>
      <summary>英文原文摘要</summary>
      <p>${esc(p.abstract)}</p>
    </details>
    <div class="card-foot">
      <span class="evidence">${evidence ? `命中：${esc(evidence)}` : ''}</span>
      <span>
        <a href="${esc(p.abs_url)}" target="_blank" rel="noopener">摘要页</a>
        <a href="${esc(p.pdf_url)}" target="_blank" rel="noopener">PDF</a>
      </span>
    </div>
  </article>`;
}

function applyFilter() {
  const q = state.query.trim().toLowerCase();
  if (!q) return state.papers;
  return state.papers.filter((p) => {
    const hay = [p.title, p.abstract, p.abstract_zh, (p.authors || []).join(' '), p.id]
      .filter(Boolean).join(' ').toLowerCase();
    return hay.includes(q);
  });
}

function renderList() {
  const list = $('#list');
  const empty = $('#empty');
  const items = applyFilter();

  if (!state.papers.length) {
    list.innerHTML = '';
    empty.textContent = state.date
      ? `本次公告（${state.date}）中没有检索到与引力波相关的论文。`
      : '还没有数据。';
    empty.classList.remove('hidden');
    return;
  }
  if (!items.length) {
    list.innerHTML = '';
    empty.textContent = `没有匹配「${state.query}」的论文。`;
    empty.classList.remove('hidden');
    return;
  }
  empty.classList.add('hidden');
  list.innerHTML = items.map(cardHTML).join('');

  list.querySelectorAll('.zh').forEach((el) => {
    if (el.scrollHeight > el.clientHeight + 8) {
      const btn = document.createElement('button');
      btn.className = 'toggle';
      btn.textContent = '展开全文';
      btn.onclick = () => {
        el.classList.toggle('open');
        btn.textContent = el.classList.contains('open') ? '收起' : '展开全文';
      };
      el.insertAdjacentElement('afterend', btn);
    }
  });
}

async function loadBatch(date) {
  state.date = date;
  $('#date-select').value = date;
  const batch = await getJSON(`data/batch-${date}.json`);
  state.papers = batch.papers || [];
  renderStats(batch);
  renderList();
  const url = new URL(window.location);
  url.searchParams.set('d', date);
  history.replaceState(null, '', url);
}

async function main() {
  try {
    state.index = await getJSON('data/index.json');
    renderHeader(state.index);
    $('#foot-extra').textContent = state.index.pending_total
      ? `共 ${state.index.pending_total} 篇待补译`
      : '';
    const wanted = new URL(window.location).searchParams.get('d');
    const dates = (state.index.batches || []).map((b) => b.date);
    const target = wanted && dates.includes(wanted) ? wanted : state.index.latest;
    if (!target) {
      $('#empty').textContent = '还没有数据。第一次运行后这里会出现内容。';
      $('#empty').classList.remove('hidden');
      return;
    }
    await loadBatch(target);
  } catch (err) {
    console.error(err);
    $('#notice').textContent = `数据加载失败：${err.message}`;
    $('#notice').classList.remove('hidden');
    $('#notice').classList.add('err');
  }
}

$('#search').addEventListener('input', (e) => {
  state.query = e.target.value;
  renderList();
});
document.addEventListener('keydown', (e) => {
  if (e.key === '/' && document.activeElement !== $('#search')) {
    e.preventDefault();
    $('#search').focus();
  }
});

main();
