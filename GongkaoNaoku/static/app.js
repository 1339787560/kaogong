/* 考公题库 · v2 前端 SPA（vanilla，零依赖）
   页面：索引 / 进度 / 设置 三个 tab + 全屏做题页
   原则：页面上不放长段说明文字，需要解释的地方一律用 ⓘ（点它出气泡）
   判分：提交时拉一次 /api/question（reveal）拿到答案做内部判分，
        但**是否显示**由设置「做完即展示答案」决定，未开启就等用户点「揭示」。 */
(function () {
'use strict';

// ---------------- 工具 ----------------
const $ = (s, r) => (r || document).querySelector(s);
const $$ = (s, r) => Array.prototype.slice.call((r || document).querySelectorAll(s));
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pad2 = n => String(n).padStart(2, '0');
const mmss = ms => { const s = Math.max(0, Math.round((ms || 0) / 1000)); return Math.floor(s / 60) + ':' + pad2(s % 60); };
// 时长文本要能塞进一张统计卡里一行显示：去掉空格、超 1 小时用「时」，
// 否则「4 分 49 秒」在窄卡里会折成两行把卡片撑高。
const durText = ms => {
  const t = Math.max(0, Math.round((ms || 0) / 1000));
  if (t < 60) return t + '秒';
  const m = Math.floor(t / 60), h = Math.floor(m / 60);
  if (h) return h + '时' + (m % 60) + '分';
  return m + '分' + (t % 60) + '秒';
};
const pct = (a, b) => (!b ? '0%' : (Math.round(a * 1000 / b) / 10) + '%');

// ---------------- 设置（本地） ----------------
// 浅色两套（珊瑚宫为主）、深色两套（芙宁娜 / 奥黛塔），原有 浅/深/护眼 全部保留。
const THEMES = [
  ['kokomi', '珊瑚宫 · 浅'], ['furina', '芙宁娜 · 深'], ['odette', '奥黛塔 · 深'],
  ['light', '浅色（原）'], ['dark', '深色（原）'], ['sepia', '护眼（原）'],
];
const CFG_DEF = { fs: 16, theme: 'kokomi', sound: true, size: 20, revealNow: false,
                  pinList: true, pcBase: '' };
let CFG = Object.assign({}, CFG_DEF);
try { Object.assign(CFG, JSON.parse(localStorage.getItem('kg2_cfg') || '{}')); } catch (e) { }
function saveCfg() {
  try { localStorage.setItem('kg2_cfg', JSON.stringify(CFG)); } catch (e) { }
  applyCfg();
}
function applyCfg() {
  document.documentElement.setAttribute('data-theme', CFG.theme || 'light');
  document.documentElement.style.setProperty('--fs', (CFG.fs || 16) + 'px');
}

// ---------------- 全局状态 ----------------
const S = {
  token: '', boot: null, modes: [], papers: null, kadians: null, mats: null,
  device: null, peers: [], sess: null
};
let _tid = null;          // 计时器
let _tip = null;          // ⓘ 气泡

// ---------------- 网络 ----------------
function getToken() { try { return localStorage.getItem('kg_token') || ''; } catch (e) { return ''; } }
function setToken(t) {
  S.token = t || '';
  try { if (t) localStorage.setItem('kg_token', t); else localStorage.removeItem('kg_token'); } catch (e) { }
}
function withToken(url) {
  if (!S.token) return url;
  return url + (url.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(S.token);
}
async function api(path) {
  let r = await fetch(withToken(path), { cache: 'no-store' });
  if (r.status === 401) {
    await ensureToken(true);
    r = await fetch(withToken(path), { cache: 'no-store' });
  }
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}
async function post(path, body) {
  const r = await fetch(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(Object.assign({ token: S.token }, body || {}))
  });
  if (!r.ok) {
    let t = ''; try { t = await r.text(); } catch (e) { }
    throw new Error('HTTP ' + r.status + ' ' + String(t).slice(0, 120));
  }
  return r.json();
}
async function ensureToken(force) {
  if (S.token && !force) return S.token;
  if (!force) {
    const t = getToken();
    if (t) { S.token = t; return t; }
  }
  const r = await post('/api/auth/guest', {});
  if (r && r.token) setToken(r.token);
  return S.token;
}

// ---------------- 小部件 ----------------
function toast(msg) {
  let el = $('#kgtoast');
  if (!el) { el = document.createElement('div'); el.id = 'kgtoast'; el.className = 'toast'; document.body.appendChild(el); }
  el.textContent = msg; el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.hidden = true; }, 1900);
}
function tipClose() { if (_tip) { _tip.el.remove(); _tip = null; } }
/* 谁是提示的触发者：带 data-tip 的元素，或标题 / 设置项左侧名称文本。
   刻意**不含** select / input / button —— 否则点下拉框也会弹气泡，很难用。 */
function tipOf(el) {
  if (!el || !el.closest) return null;
  const host = el.closest('[data-tip], h2, .set-row .label');
  if (!host) return null;
  const a = host.querySelector('.tip-anchor');
  const text = host.getAttribute('data-tip') || (a && a.getAttribute('data-tip')) || '';
  return text ? { host: host, text: text, key: host } : null;
}

function showTip(host, text) {
  const t = text == null ? (host.getAttribute('data-tip') || '') : text;
  if (_tip && _tip.host === host && _tip.text === t) return;
  tipClose();
  const pop = document.createElement('div');
  pop.className = 'tip-pop';
  pop.textContent = t;
  document.body.appendChild(pop);
  const r = host.getBoundingClientRect();
  pop.style.left = Math.max(8, Math.min(r.left - 24, window.innerWidth - pop.offsetWidth - 12)) + 'px';
  pop.style.top = Math.min(r.bottom + 8, window.innerHeight - pop.offsetHeight - 12) + 'px';
  _tip = { el: pop, host: host, text: t };
}

// PC：悬浮在标题 / 名称文本上出气泡；点空白处关闭
document.addEventListener('mouseover', function (e) {
  const t = tipOf(e.target);
  if (t) showTip(t.host, t.text);
});
document.addEventListener('mouseout', function (e) {
  const t = tipOf(e.target);
  if (t && _tip && _tip.host === t.host) tipClose();
});
document.addEventListener('click', function (e) {
  if (!tipOf(e.target)) tipClose();
}, true);

/* 移动端：ⓘ 太小不好点 → 长按「ⓘ 或它左边的名称文本」2 秒弹提示；
   PC 端仍走 hover。长按触发后吞掉随后的 click，避免刚弹出就被关掉。 */
let _lpT = null, _lpShown = false;
document.addEventListener('touchstart', function (e) {
  const t = tipOf(e.target);
  if (!t) return;
  clearTimeout(_lpT); _lpShown = false;
  _lpT = setTimeout(function () { _lpShown = true; showTip(t.host, t.text); }, 2000);
}, { passive: true });
document.addEventListener('touchend', function (e) {
  clearTimeout(_lpT);
  if (_lpShown) { _lpShown = false; if (e.cancelable) e.preventDefault(); }
}, { passive: false });
document.addEventListener('touchmove', function () { clearTimeout(_lpT); }, { passive: true });

/* 图片点击放大：题干/材料/选项里的图都生效，点背景或再点图即关闭。 */
function openImg(src) {
  closeImg();
  const box = document.createElement('div');
  box.className = 'img-zoom'; box.id = 'kgimgzoom';
  box.innerHTML = '<img src="' + String(src).replace(/"/g, '&quot;') + '" alt="">';
  box.addEventListener('click', closeImg);
  document.body.appendChild(box);
}
function closeImg() { const b = $('#kgimgzoom'); if (b) b.remove(); }
document.addEventListener('click', function (e) {
  const img = e.target.closest && e.target.closest('.stem img, .material img, .opt img, .analysis img');
  if (img) { e.preventDefault(); openImg(img.getAttribute('src')); }
});
document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeImg(); });

function closeSheet() { const m = $('#kgsheet'); if (m) m.remove(); }
function sheet(title, items, onPick) {
  closeSheet();
  const mask = document.createElement('div');
  mask.className = 'sheet-mask'; mask.id = 'kgsheet';
  mask.innerHTML = '<div class="sheet"><h3>' + esc(title) + '</h3>' +
    (items.length ? items.map((it, i) =>
      '<div class="opt-item" data-i="' + i + '"><span>' + esc(it.label) + '</span>' +
      (it.n != null ? '<span class="n">' + esc(it.n) + '</span>' : '') + '</div>').join('')
      : '<div class="empty">没有可选项</div>') + '</div>';
  mask.addEventListener('click', ev => { if (ev.target === mask) closeSheet(); });
  $$('.opt-item', mask).forEach(el => el.addEventListener('click', () => {
    const it = items[+el.dataset.i]; closeSheet(); if (it) onPick(it);
  }));
  document.body.appendChild(mask);
}
// 提示锚点：**不画任何图标**，只承载 data-tip；气泡由「悬浮 h2 / 设置项名称文本」触发。
const I = tip => '<i class="tip-anchor" data-tip="' + esc(tip) + '"></i>';

// ---------------- 路由 ----------------
function go(h) { if (location.hash === h) route(); else location.hash = h; }
window.addEventListener('hashchange', () => { route(); });

async function route() {
  const h = location.hash || '#/';
  const app = $('#app');
  const isPractice = h.indexOf('#/practice') === 0;
  document.body.classList.toggle('in-practice', isPractice);
  app.classList.toggle('full', isPractice);
  if (_tid) { clearInterval(_tid); _tid = null; }
  tipClose();
  $$('#tabbar a').forEach(a => {
    const t = a.getAttribute('data-tab');
    a.classList.toggle('on',
      (t === 'index' && (h === '#/' || h === '#' || h === '')) ||
      (t === 'progress' && h.indexOf('#/progress') === 0) ||
      (t === 'settings' && h.indexOf('#/settings') === 0));
  });
  try {
    await ensureToken();
    if (isPractice) return renderPractice();
    if (h.indexOf('#/import') === 0) return renderImport();
    if (h.indexOf('#/progress') === 0) return renderProgress();
    if (h.indexOf('#/settings') === 0) return renderSettings();
    return renderIndex();
  } catch (e) {
    app.innerHTML = '<div class="empty">加载失败：' + esc(e.message || e) + '</div>';
  }
}

// ---------------- 索引页 ----------------
const MODES = [
  { k: 'random', name: '随机练习', tip: '从全题库随机抽新题，做过的不再出现', args: { mode: 'new' } },
  { k: 'ebbinghaus', name: '艾宾浩斯练习', tip: '默认池 = 到期复习 + 全部错题 + 全部收藏，按记忆曲线排序', args: { mode: 'ebbinghaus' } },
  { k: 'module', name: '模块练习', tip: '先选一个大模块（判断推理 / 言语理解…）再抽题', pick: 'module' },
  { k: 'kadian', name: '考点练习', tip: '按细分考点抽题。考点名来自「大类 / 考点-考法」的末段', pick: 'kadian' },
  { k: 'exam', name: '模考练习', tip: '按一套真题整卷顺序出题并倒计时（90 秒/题），可提前交卷', pick: 'paper', args: { mode: 'paper' }, timed: true },
  { k: 'zhenti', name: '真题练习', tip: '按一套真题整卷出题，不限时', pick: 'paper', args: { mode: 'paper' } },
  { k: 'material', name: '材料题练习', tip: '按资料分析的一段材料出题，材料下的多道小题一起做', pick: 'material', args: { mode: 'material' } }
  // 自定义模式不占内建位：新建 / 管理统一走下方「我的自定义模式」区
];

async function loadBoot(force) {
  if (S.boot && !force) return S.boot;
  S.boot = await api('/api/bootstrap');
  const m = await api('/api/modes');
  S.modes = m.rows || [];
  return S.boot;
}

async function renderIndex() {
  const app = $('#app');
  app.innerHTML = '<div class="loading">加载中…</div>';
  const boot = await loadBoot(true);
  const total = boot.total || 0;
  const cards = MODES.map(m => {
    let meta = '';
    if (m.k === 'random') meta = total ? ('全库 ' + total + ' 题') : '';
    else if (m.k === 'ebbinghaus') meta = '错题 + 收藏 + 到期';
    else if (m.k === 'module') meta = (boot.modules || []).length + ' 个模块';
    else if (m.k === 'kadian') meta = '按考点';
    else if (m.k === 'material') meta = '资料分析材料组';
    else if (m.k === 'custom') meta = '点这里新建';
    else meta = '按真题卷';
    return '<div class="card mode" data-k="' + m.k + '"><b>' + esc(m.name) + I(m.tip) + '</b>' +
      '<span class="meta">' + esc(meta) + '</span></div>';
  }).join('');
  const custom = (S.modes || []).map(c => {
    let f = {}; try { f = JSON.parse(c.filters || '{}'); } catch (e) { }
    const bits = [];
    if (f.module) bits.push(f.module);
    if (f.kadian) bits.push(String(f.kadian).split('/').pop());
    if (f.region) bits.push(f.region);
    if (f.year_from || f.year_to) bits.push((f.year_from || '') + '~' + (f.year_to || ''));
    return '<div class="card mode" data-cid="' + c.id + '">' +
      '<b>' + esc(c.name) + '</b><span class="meta">' + esc(bits.join(' · ') || '未设条件') + '</span>' +
      '<div class="row" style="margin-top:6px"><button class="sm ghost" data-del="' + c.id + '">删除</button></div></div>';
  }).join('');

  app.innerHTML = '<h2>题库索引' + I('挑一种模式开始刷题；带 ⓘ 的都能点开看说明') + '</h2>' +
    '<div class="grid">' + cards + '</div>' +
    '<h2>我的自定义模式</h2>' +
    '<div class="grid">' + (custom || '') +
      '<div class="card mode add" data-k="custom">＋ 新建自定义模式</div></div>' +
    '<h2>题目导入</h2>' +
    '<div class="grid"><div class="card mode" data-k="import">' +
      '<b>导入题目 ＋' + I('从 txt / md / docx / pdf 或截图导入真题；切题是自动的，保存前可逐题校对') + '</b>' +
      '<span class="meta">txt / docx / pdf / 截图 OCR</span></div></div>';

  $$('.mode[data-k]').forEach(el => el.addEventListener('click', () => {
    if (el.getAttribute('data-k') === 'import') return go('#/import');
    onMode(el.getAttribute('data-k'));
  }));
  $$('.mode[data-cid]').forEach(el => el.addEventListener('click', ev => {
    if (ev.target.closest('[data-del]')) return;
    const id = +el.getAttribute('data-cid');
    const row = (S.modes || []).filter(x => x.id === id)[0];
    startSession({ mode_id: id, label: row ? row.name : '自定义' });
  }));
  $$('[data-del]').forEach(b => b.addEventListener('click', async ev => {
    ev.stopPropagation();
    if (!confirm('删除这个自定义模式？')) return;
    await post('/api/modes/delete', { id: +b.getAttribute('data-del') });
    await loadBoot(true); renderIndex();
  }));
}

async function onMode(k) {
  const def = MODES.filter(m => m.k === k)[0];
  if (!def) return;
  if (!def.pick) return startSession(Object.assign({ label: def.name, timed: def.timed }, def.args || {}));

  if (k === 'module') {
    const items = (S.boot.modules || []).map(x => ({ label: x.module, n: x.n + ' 题' }));
    return sheet('选择模块', items, it =>
      startSession({ mode: 'new', module: it.label, label: '模块 · ' + it.label }));
  }
  if (k === 'kadian') {
    if (!S.kadians) { toast('正在读取考点…'); const r = await api('/api/kadian?size=300'); S.kadians = r.rows || []; }
    const items = S.kadians.map(x => ({ label: String(x.kd || '').split('/').pop(), n: x.n + ' 题', kd: x.kd }));
    return sheet('选择考点（按题量排序）', items, it =>
      startSession({ mode: 'new', kadian: it.kd, label: '考点 · ' + it.label }));
  }
  if (k === 'papers' || k === 'exam' || k === 'zhenti') {
    if (!S.papers) { toast('正在读取试卷…'); const r = await api('/api/papers?size=300'); S.papers = r.rows || []; }
    const items = S.papers.map(x => ({ label: x.paper, n: x.n + ' 题', paper: x.paper }));
    return sheet('选择试卷', items, it =>
      startSession({ mode: 'paper', paper: it.paper, label: (k === 'exam' ? '模考 · ' : '真题 · ') + it.label.slice(0, 16), timed: k === 'exam' }));
  }
  if (k === 'material') {
    if (!S.mats) { toast('正在读取材料…'); const r = await api('/api/materials?size=80'); S.mats = r.rows || []; }
    const items = S.mats.map(x => ({ label: x.snippet || x.ref, n: x.n + ' 题', ref: x.ref }));
    return sheet('选择材料组', items, it =>
      startSession({ mode: 'material', ref: it.ref, label: '材料题' }));
  }
  if (k === 'custom') return customForm();
}

async function customForm() {
  const boot = S.boot || {};
  const mods = (boot.modules || []).map(x => '<option>' + esc(x.module) + '</option>').join('');
  if (!S.kadians) { try { const r = await api('/api/kadian?size=300'); S.kadians = r.rows || []; } catch (e) { S.kadians = []; } }
  const kads = (S.kadians || []).slice(0, 300).map(x =>
    '<option value="' + esc(x.kd) + '">' + esc(String(x.kd).split('/').pop()) + '</option>').join('');
  const facets = await api('/api/facets');
  const regions = (facets.regions || []).map(r => '<option>' + esc(r) + '</option>').join('');
  const years = facets.years || [];

  closeSheet();
  const mask = document.createElement('div');
  mask.className = 'sheet-mask'; mask.id = 'kgsheet';
  mask.innerHTML = '<div class="sheet"><h3>新建自定义模式' + I('至少选一个条件；同名会覆盖已有模式') + '</h3>' +
    '<label class="field"><span>名称</span><input id="cf-name" placeholder="如：江苏近三年判断推理"></label>' +
    '<label class="field"><span>模块</span><select id="cf-mod"><option value="">不限</option>' + mods + '</select></label>' +
    '<label class="field"><span>考点</span><select id="cf-kd"><option value="">不限</option>' + kads + '</select></label>' +
    '<label class="field"><span>地区</span><select id="cf-reg"><option value="">不限</option>' + regions + '</select></label>' +
    '<div class="row"><label class="field" style="flex:1"><span>年份从</span><select id="cf-y1"><option value="">不限</option>' +
    years.map(y => '<option>' + esc(y) + '</option>').join('') + '</select></label>' +
    '<label class="field" style="flex:1"><span>年份到</span><select id="cf-y2"><option value="">不限</option>' +
    years.map(y => '<option>' + esc(y) + '</option>').join('') + '</select></label></div>' +
    '<div class="row end"><button class="ghost" id="cf-cancel">取消</button>' +
    '<button class="primary" id="cf-save">保存并开始</button></div></div>';
  mask.addEventListener('click', ev => { if (ev.target === mask) closeSheet(); });
  document.body.appendChild(mask);
  $('#cf-cancel').onclick = closeSheet;
  $('#cf-save').onclick = async () => {
    const name = ($('#cf-name').value || '').trim();
    if (!name) return toast('给这个模式起个名字');
    const filters = {
      module: $('#cf-mod').value, kadian: $('#cf-kd').value,
      region: $('#cf-reg').value, year_from: $('#cf-y1').value, year_to: $('#cf-y2').value
    };
    const any = Object.keys(filters).some(key => filters[key]);
    if (!any) return toast('至少选一个筛选条件');
    try {
      const r = await post('/api/modes/save', { name: name, filters: filters });
      closeSheet();
      S.modes = r.rows || [];
      toast('已保存');
      startSession({ mode_id: r.mode.id, label: name });
    } catch (e) { toast('保存失败：' + e.message); }
  };
}

// ---------------- 会话 ----------------
async function startSession(opts) {
  const size = Math.max(1, Math.min(60, opts.count || CFG.size || 20));
  const q = new URLSearchParams();
  q.set('size', String(size));
  if (opts.mode) q.set('mode', opts.mode);
  if (opts.mode_id) q.set('mode_id', String(opts.mode_id));
  ['module', 'category', 'kadian', 'region', 'paper', 'year', 'ref', 'origin'].forEach(k => {
    if (opts[k]) q.set(k, opts[k]);
  });
  toast('正在取题…');
  const res = await api('/api/next?' + q.toString());
  const cards = res.cards || [];
  if (!cards.length) return toast('这个条件下没有题了');
  const recMode = opts.mode_id ? ('custom:' + opts.mode_id) : (opts.mode || 'new');
  S.sess = {
    label: opts.label || res.mode_name || res.mode || '练习',
    recMode: recMode, timed: !!opts.timed,
    cards: cards, idx: 0,
    ans: {}, full: {}, revealed: {},
    elapsed: 0, curMs: 0, perQ: {}, lastTick: Date.now(), qStart: Date.now(),
    limitMs: opts.timed ? cards.length * 90000 : 0,
    query: q.toString(),              // 记住本次抽题条件，用于「做完自动续载」
    collapsed: !CFG.pinList           // 设置里「固定显示题号栏」= 默认不收起
  };
  closeSheet();
  go('#/practice');
}

const qidOf = c => String(c.qid);
function stOf(c) {
  const a = S.sess.ans[qidOf(c)];
  if (!a) return 'new';
  if (!S.sess.revealed[qidOf(c)]) return 'answered';
  return a.st;                       // right / wrong / partial
}

// ---------------- 做题页 ----------------
function renderPractice() {
  const s = S.sess;
  if (!s) { go('#/'); return; }
  const app = $('#app');
  app.innerHTML =
    '<div class="practice' + (s.collapsed ? ' collapsed' : '') + '" id="pwrap">' +
      '<aside class="plist" id="plist">' +
        '<div class="plist-head">' +
          '<button class="sm ghost" id="pback" title="回到题库索引">返回</button>' +
          '<span id="pcnt">' + s.cards.length + ' 题</span>' +
          '<button class="sm ghost" id="pclose" title="收起题号栏">收起</button>' +
        '</div>' +
        '<div class="pgrid" id="pgrid"></div>' +
      '</aside>' +
      '<section class="pmain" id="pmain"></section>' +
      '<aside class="pside">' +
        '<div class="timebox"><div class="big" id="ttotal">0:00</div><div class="sub">本次用时</div></div>' +
        '<div class="timebox"><div class="big" id="tavg">0:00</div><div class="sub">平均每题</div></div>' +
        '<div class="card" style="padding:10px"><div class="sub" style="font-size:.78em">本题用时</div>' +
        '<div id="tcur" style="font-size:1.1em;font-weight:600">0:00</div></div>' +
        '<div class="spacer"></div>' +
        '<button class="ghost sm" id="quit">结束练习</button>' +
      '</aside>' +
      '<button class="plist-fab" id="pfab">☰</button>' +
    '</div>';

  $('#pclose').onclick = () => setCollapsed(true);
  $('#pfab').onclick = () => setCollapsed(!s.collapsed);
  $('#pback').onclick = () => { S.sess = null; go('#/'); };   // 与「收起」区分：这个回索引页
  $('#quit').onclick = () => {
    if (!confirm('结束本次练习？已作答的记录都已保存。')) return;
    S.sess = null; go('#/progress');
  };
  renderQList();
  renderQ();
  startTimer();
}

function renderQList() {
  const s = S.sess, box = $('#pgrid');
  if (!box) return;
  box.innerHTML = s.cards.map((c, i) => {
    const st = stOf(c);
    const mark = st === 'right' ? '✓' : st === 'wrong' ? '✗' : st === 'partial' ? '◐' : st === 'answered' ? '?' : '';
    // 角标单独成元素、绝对定位到右下角：不再参与行内排版，按钮尺寸恒定。
    return '<div class="pnum' + (i === s.idx ? ' cur' : '') + '" data-st="' + st + '" data-i="' + i + '">' +
      '<span class="no">' + (i + 1) + '</span>' +
      (mark ? '<i class="mk">' + mark + '</i>' : '') + '</div>';
  }).join('');
  const cnt = $('#pcnt'); if (cnt) cnt.textContent = s.cards.length + ' 题';
  $$('.pnum', box).forEach(el => el.addEventListener('click', () => {
    const i = +el.getAttribute('data-i');
    if (i === s.idx) return;
    $('#plist').classList.remove('open');
    jumpTo(i);
  }));
  centerCurrent();
}

/* 题干里的「空」有两种形态：`______`（下划线串）和 `\xa0\xa0\xa0\xa0\xa0\xa0`（不换行空格）。
   后者在网页上就是纯空白、看不出是空位 —— 统一渲染成带下划线的占位块。
   只处理文本片段，不碰 <img>/<br> 等标签，避免破坏 html。 */
function blanks(html) {
  return String(html == null ? '' : html).split(/(<[^>]+>)/).map(function (seg) {
    if (!seg || seg.charAt(0) === '<') return seg;
    return seg.replace(/(?:\u00a0|\u3000){2,}|_{2,}/g, '<span class="blank"></span>');
  }).join('');
}

/* 打乱只改变显示顺序，而解析文本是按**原始选项序**写的（「A项：…」「故正确答案为C」）。
   这里把解析里的字母引用按本次显示映射重写一遍，用户看到的文字与选项才一致。
   只认强模式，避开误伤：母题里「A 随着 B 的变化而变化」这类变量名不含「项」也不算答案引用。 */
function remapLetters(text, ord, os) {
  if (!text) return '';
  const disp = k => {
    const pos = ord.findIndex(i => os[i] && os[i].key === k);
    return pos >= 0 ? ('ABCDEFGH'.charAt(pos) || k) : k;
  };
  const re = /([A-H])项|((?:正确答案|参考答案|答案|故选|应选|选)[是为]?\s*[:：]?\s*)([A-H]{1,4})/g;
  return String(text).replace(re, (m, one, pre, many) => {
    if (one) return disp(one) + '项';
    return pre + String(many).split('').map(disp).join('');
  });
}

function letterOnly(c) {
  const os = c.options || [];
  return os.length > 0 && os.every(o => String(o.label || '').trim() === String(o.key || '').trim());
}
function hash32(str) {
  let h = 2166136261;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return h >>> 0;
}
/* 打乱顺序按题缓存：同一题任何时刻、任何设备都是同一顺序（结果可复现）。
   「选项内容就是 A/B/C/D」的题（图形推理等）不打乱，否则选项内容和字母会错配。 */
function orderOf(c) {
  const os = c.options || [];
  const idxs = os.map((_, i) => i);
  if (os.length < 2 || letterOnly(c)) return idxs;
  let sd = hash32(qidOf(c));
  for (let i = idxs.length - 1; i > 0; i--) {
    sd = (Math.imul(sd, 1103515245) + 12345) >>> 0;
    const j = sd % (i + 1);
    const t = idxs[i]; idxs[i] = idxs[j]; idxs[j] = t;
  }
  return idxs;
}

function renderQ() {
  const s = S.sess, c = s.cards[s.idx], main = $('#pmain');
  if (!c || !main) return;
  const qid = qidOf(c);
  const a = s.ans[qid];
  const revealed = !!s.revealed[qid];
  const full = s.full[qid] || null;
  const isMulti = String(c.qtype || 'single') === 'multi';
  const os = c.options || [];
  const letters = letterOnly(c);

  const mat = c.material && String(c.material).trim()
    ? '<div class="material">' + blanks(c.material) + '</div>' : '';

  // 打乱只换「内容顺序」，显示字母永远是 A B C D；判分仍按原始 key
  const ord = orderOf(c);
  const opts = ord.map((i, pos) => {
    const o = os[i];
    const dl = 'ABCDEFGH'.charAt(pos) || String(pos + 1);
    let cls = 'opt';
    if (letters) cls += ' letters';
    const chosen = a && a.choice && a.choice.indexOf(o.key) >= 0;
    if (chosen) cls += ' sel';
    if (revealed && full && full.options) {
      const fo = full.options.filter(x => x.key === o.key)[0];
      if (fo && fo.is_answer) cls += ' right';
      else if (chosen) cls += ' wrong';
    }
    return '<div class="' + cls + '" data-k="' + esc(o.key) + '">' +
      '<span class="k">' + dl + '</span>' +
      (letters ? '' : '<span class="t">' + (o.html || esc(o.label)) + '</span>') + '</div>';
  }).join('');
  const showKey = k => {
    const pos = ord.findIndex(ix => os[ix].key === k);
    return pos >= 0 ? ('ABCDEFGH'.charAt(pos) || k) : k;
  };

  let verdict = '';
  if (revealed && a) {
    const cls = a.st === 'right' ? 'ok' : a.st === 'partial' ? 'warn' : 'bad';
    const word = a.st === 'right' ? '✓ 答对' : a.st === 'partial' ? '◐ 部分正确' : '✗ 答错';
    const right = String((full && full.answer) || '').split('').map(showKey).join('');
    const mine = String(a.choice || '').split('').map(showKey).join('');
    verdict = '<div class="verdict ' + cls + '">' + word +
      '　正确答案 ' + esc(right || '') +
      '，你选了 ' + esc(mine || '—') + '　用时 ' + durText(a.ms) + '</div>';
  }

  let analysis = '';
  if (revealed && full) {
    const blk = (t, v) => v && String(v).trim()
      ? '<h3>' + t + '</h3><div class="body">' + blanks(remapLetters(v, ord, os)) + '</div>' : '';
    analysis = '<div class="analysis">' +
      blk('解析', full.analysis) + blk('母题 / 方法', full.mother) +
      blk('推理链', full.reasoning) + blk('最快解法', full.fastest) + blk('易错点', full.pitfalls) +
      '</div>';
  }

  let actions = '';
  if (!a) {
    actions = isMulti ? '<button class="primary" id="submit" disabled>提交</button>' : '';
  } else if (!revealed) {
    actions = '<button class="primary" id="reveal">揭示答案</button>' +
      '<button class="ghost" id="nextq">下一题</button>';
  } else {
    // 最后一题不再只给「完成」：先给「加载下一批」，取不到题时再用「完成」收尾
    actions = s.idx + 1 < s.cards.length
      ? '<button class="primary" id="nextq">下一题</button>'
      : '<button class="primary" id="more">加载下一批</button>' +
        '<button class="ghost" id="finish">完成</button>';
  }

  main.innerHTML =
    '<div class="qhead">' +
      (c.year ? '<span class="tag">' + esc(c.year) + '</span>' : '') +
      (c.region ? '<span class="tag">' + esc(c.region) + '</span>' : '') +
      (c.module ? '<span class="tag">' + esc(c.module) + '</span>' : '') +
      (c.kadian ? '<span class="tag">' + esc(String(c.kadian).split('/').pop()) + '</span>' : '') +
      (c.category ? '<span class="tag">' + esc(c.category) + '</span>' : '') +
      '<span class="tag">' + (isMulti ? '多选' : '单选') + '</span>' +
    '</div>' + mat +
    '<div class="stem">' + blanks(c.stem) + '</div>' +
    '<div class="opts">' + opts + '</div>' + verdict + analysis +
    '<div class="pactions">' + actions + '</div>';

  // 选项交互
  $$('.opt', main).forEach(el => {
    if (revealed) return;
    el.addEventListener('click', () => {
      if (!isMulti) return submitChoice(el.getAttribute('data-k'));
      const k = el.getAttribute('data-k');
      const cur = (s.ans[qid] && s.ans[qid].choice) || '';
      let next = cur.indexOf(k) >= 0 ? cur.replace(k, '') : (cur + k);
      next = next.split('').sort().join('');
      el.classList.toggle('sel');
      s.ans[qid] = { choice: next, st: '', ms: 0, grade: 0 };
      const sb = $('#submit');
      if (sb) sb.disabled = !next;
    });
  });
  const sb = $('#submit');
  if (sb) sb.onclick = () => submitChoice(s.ans[qid] ? s.ans[qid].choice : '');
  const rb = $('#reveal');
  if (rb) rb.onclick = () => { s.revealed[qid] = true; renderQList(); renderQ(); };
  const nb = $('#nextq');
  if (nb) nb.onclick = gotoNext;
  const fb = $('#finish');
  if (fb) fb.onclick = () => { S.sess = null; go('#/progress'); };
  const mb = $('#more');
  if (mb) mb.onclick = gotoNext;          // gotoNext 内部先续载、再前进

  updateTimes();
}

/* 切题的唯一入口。每题的用时存在 s.perQ[qid] 里：
   离开当前题先落盘，进入目标题把之前的累计值接回来 —— 来回切不会清零。 */
function jumpTo(i) {
  const s = S.sess;
  if (!s) return;
  const cur = s.cards[s.idx];
  if (cur) s.perQ[qidOf(cur)] = s.curMs || 0;
  s.idx = i;
  s.qStart = Date.now();
  s.curMs = s.perQ[qidOf(s.cards[i])] || 0;
  renderQList(); renderQ(); updateTimes();
}

async function gotoNext() {
  const s = S.sess;
  if (s.idx + 1 >= s.cards.length) {
    const more = await loadMore();
    if (!more) { toast('这一批已经做完了，换个模式继续'); return; }
  }
  jumpTo(s.idx + 1);
}

function judge(fullCard, choice) {
  const ans = String((fullCard && fullCard.answer) || '').toUpperCase().replace(/[^A-F]/g, '');
  const pick = String(choice || '').toUpperCase().replace(/[^A-F]/g, '');
  if (!pick) return { grade: 1, st: 'wrong' };
  if (pick === ans) return { grade: 4, st: 'right' };
  const isMulti = String((fullCard && fullCard.qtype) || 'single') === 'multi';
  if (isMulti) {
    const hit = pick.split('').filter(k => ans.indexOf(k) >= 0).length;
    if (hit > 0) return { grade: 2, st: 'partial' };   // 部分命中 → 部分正确
  }
  return { grade: 1, st: 'wrong' };
}

async function submitChoice(choice) {
  const s = S.sess, c = s.cards[s.idx], qid = qidOf(c);
  if (!choice) return;
  const s0 = s.ans[qid] || {};
  s.ans[qid] = { choice: choice, st: s0.st || '', ms: s0.ms || 0, grade: s0.grade || 0 };
  const ms = Math.max(0, s.curMs || 0);

  try {
    const r = await api('/api/question?id=' + c.id);       // reveal 版：含答案与解析
    const full = r.card || {};
    s.full[qid] = full;
    const j = judge(full, choice);
    s.ans[qid] = { choice: choice, st: j.st, grade: j.grade, ms: ms };
    await post('/api/grade', {
      id: c.id, grade: j.grade, choice: choice,
      elapsed: ms, mode: s.recMode
    });
    if (CFG.revealNow) s.revealed[qid] = true;
  } catch (e) {
    s.ans[qid] = { choice: choice, st: 'wrong', grade: 1, ms: ms };
    toast('判分失败：' + e.message);
  }
  renderQList(); renderQ();
  if (allAnswered()) loadMore();          // 这一批做完 → 自动续载下一批
}

// ---------------- 题号栏：收起 / 居中 / 续载 ----------------
function setCollapsed(v) {
  const s = S.sess; if (!s) return;
  s.collapsed = !!v;
  const w = $('#pwrap'); if (w) w.classList.toggle('collapsed', s.collapsed);
  CFG.pinList = !s.collapsed; saveCfg();     // 记住偏好，下次进来沿用
  if (!s.collapsed) centerCurrent();
}

/* 切题时把当前题滚到容器中间；顶部/底部自动被 clamp，等价于「最上按最上、最下按最下」 */
function centerCurrent() {
  const box = $('#plist'); if (!box) return;
  const cur = box.querySelector('.pnum.cur'); if (!cur) return;
  const want = cur.offsetTop - (box.clientHeight / 2 - cur.offsetHeight / 2);
  const max = Math.max(0, box.scrollHeight - box.clientHeight);
  box.scrollTop = Math.max(0, Math.min(max, want));
}

function allAnswered() {
  const s = S.sess; if (!s || !s.cards.length) return false;
  return s.cards.every(c => !!s.ans[qidOf(c)]);
}

/* 续载：用同一套抽题条件再取一批，排除已加载的 qid（服务端 exclude 只对「新题类」生效，
   其余模式靠客户端去重兜底；全都重复说明这一组已经取完 → 返回 false 让调用方提示） */
async function loadMore() {
  const s = S.sess;
  if (!s || s._loading) return false;
  s._loading = true;
  try {
    const seen = s.cards.map(qidOf);
    const have = {}; seen.forEach(k => { have[k] = 1; });
    const q = new URLSearchParams(s.query || '');
    const nums = seen.filter(x => /^\d+$/.test(x)).slice(-500);
    if (nums.length) q.set('exclude', nums.join(','));
    const res = await api('/api/next?' + q.toString());
    const add = (res.cards || []).filter(c => !have[qidOf(c)]);
    if (!add.length) return false;
    s.cards = s.cards.concat(add);
    const cnt = $('#pcnt'); if (cnt) cnt.textContent = s.cards.length + ' 题';
    renderQList();
    toast('又加载了 ' + add.length + ' 题');
    return true;
  } catch (e) {
    toast('续载失败：' + e.message);
    return false;
  } finally { s._loading = false; }
}

// ---------------- 计时（只在页面可见时累计） ----------------
function startTimer() {
  const s = S.sess;
  if (!s) return;
  s.lastTick = Date.now();
  if (_tid) clearInterval(_tid);
  _tid = setInterval(() => {
    const now = Date.now();
    if (document.visibilityState === 'visible') {
      const d = Math.max(0, now - s.lastTick);
      s.elapsed += d; s.curMs += d;      // 本题 + 总时长同一口径：只在页面可见时累加
    }
    s.lastTick = now;
    if (s.limitMs) {
      const left = s.limitMs - s.elapsed;
      if (left <= 0) {
        clearInterval(_tid); _tid = null;
        toast('模考时间到，已结束本次练习');
        S.sess = null; go('#/progress'); return;
      }
    }
    updateTimes();
  }, 1000);
}
function updateTimes() {
  const s = S.sess; if (!s) return;
  const answered = Object.keys(s.ans).length;
  const tTotal = $('#ttotal'), tAvg = $('#tavg'), tCur = $('#tcur');
  if (tTotal) tTotal.textContent = s.limitMs ? mmss(s.limitMs - s.elapsed) : mmss(s.elapsed);
  // 平均 = 总时长 / 已作答题数（没作答时显示 "—" 而不是 0:00）
  if (tAvg) tAvg.textContent = answered ? mmss(Math.round(s.elapsed / answered)) : '—';
  if (tCur) tCur.textContent = mmss(s.curMs || 0);
}

// ---------------- 进度页 ----------------
function statCard(v, name, tip) {
  return '<div class="stat"><div class="v">' + esc(v) + '</div>' +
    '<div class="n">' + esc(name) + (tip ? I(tip) : '') + '</div></div>';
}
function sixCards(o) {
  return '<div class="stat-grid">' +
    statCard(o.questions, '已学习') +
    statCard(o.wrong_questions, '错题') +
    statCard(o.answered, '作答次数') +
    statCard(o.accuracy + '%', '准度', '按 SM-2 判分口径：只要不是「忘记」级都算对') +
    statCard(durText(o.avg_ms), '单题均耗时') +
    statCard(durText(o.total_ms), '总练习时长') +
    '</div>';
}

async function renderProgress() {
  const app = $('#app');
  app.innerHTML = '<div class="loading">加载中…</div>';
  const boot = await loadBoot();
  if (!S.device) {
    const d = await api('/api/device/info');
    S.device = d.device; S.peers = d.peers || [];
  }
  const modeOpts = ['<option value="">全部模式</option>']
    .concat(MODES.filter(m => m.args).map(m => '<option value="' + esc(m.args.mode) + '">' + esc(m.name) + '</option>'))
    .concat((S.modes || []).map(c => '<option value="custom:' + c.id + '">' + esc(c.name) + '</option>'))
    .join('');
  const modOpts = ['<option value="">全部模块</option>']
    .concat((boot.modules || []).map(x => '<option>' + esc(x.module) + '</option>')).join('');

  app.innerHTML =
    '<h2>进度状态' + I('今日 = 自然日；总 = 全部历史。两个区块共用上面这套筛选') + '</h2>' +
    '<div class="card"><div class="row">' +
      '<select id="f-mode" style="flex:1;min-width:140px">' + modeOpts + '</select>' +
      '<select id="f-mod" style="flex:1;min-width:120px">' + modOpts + '</select>' +
      '<button class="sm ghost" id="f-apply">筛选</button>' +
    '</div></div>' +
    '<h2>今日进度</h2><div id="today"></div>' +
    '<h2>总进度</h2><div id="sum"></div>' +
    '<h2>艾宾浩斯进度</h2><div id="ebbing"></div>' +
    '<h2>学习热力图</h2><div class="card"><div class="heat" id="heat"></div></div>' +
    '<h2>设备与进度' + I('每台设备各自保存一份进度；GitHub 上也是每设备一个文件，不会互相覆盖') + '</h2>' +
    '<div id="devices"></div>';

  const load = async () => {
    const mode = $('#f-mode').value, mod = $('#f-mod').value;
    const qs = new URLSearchParams();
    if (mode) qs.set('mode', mode);
    if (mod) qs.set('module', mod);
    const st = await api('/api/stats?' + qs.toString());
    $('#today').innerHTML = sixCards(st.today || {});
    $('#sum').innerHTML = sixCards(st.sum || {});
    const mk = st.mastery || {};
    const totalM = Object.keys(mk).reduce((a, k) => a + mk[k], 0);
    $('#ebbing').innerHTML = '<div class="stat-grid">' +
      statCard(st.due_review || 0, '今日到期', '到期未复习的题数') +
      statCard(st.learned || 0, '已接触') +
      Object.keys(mk).map(k => statCard(mk[k], k)).join('') +
      '</div>' +
      '<div class="card" style="margin-top:10px"><div class="row" style="justify-content:space-between">' +
      '<span>掌握分布（共 ' + totalM + ' 题）</span><span>' + pct((mk['长期'] || 0) + (mk['稳固'] || 0), totalM) + ' 已进长期</span>' +
      '</div></div>';
  };
  $('#f-apply').onclick = load;
  $('#f-mode').onchange = load;
  $('#f-mod').onchange = load;
  await load();

  const hm = await api('/api/heatmap?days=180');
  const days = hm.days || [];
  const max = days.reduce((a, d) => Math.max(a, d.n), 0) || 1;
  // 按月给：每个月一块小日历（7 列 × 5~6 行），比 120 个格子排成一条长龙好读得多
  const lvOf = n => (n === 0 ? 0 : Math.min(4, Math.ceil(n / max * 4)));
  const WD = ['一', '二', '三', '四', '五', '六', '日'];
  const months = [];
  days.forEach(function (d) {
    const key = d.d.slice(0, 7);
    let m = months.filter(x => x.key === key)[0];
    if (!m) { m = { key: key, y: +d.d.slice(0, 4), mo: +d.d.slice(5, 7), list: [] }; months.push(m); }
    m.list.push(d);
  });
  $('#heat').innerHTML = months.length
    ? months.map(function (m) {
      const lead = (new Date(m.y, m.mo - 1, 1).getDay() + 6) % 7;   // 周一为首列
      const dim = new Date(m.y, m.mo, 0).getDate();                  // 当月天数
      const arr = new Array(lead + dim).fill(null);
      m.list.forEach(function (d) { arr[lead + (+d.d.slice(8, 10)) - 1] = d; });
      while (arr.length % 7) arr.push(null);
      const cells = arr.map(function (d) {
        if (!d) return '<i class="pad"></i>';
        return '<i data-lv="' + lvOf(d.n) + '" title="' + esc(d.d) + '：' + d.n + ' 题"></i>';
      }).join('');
      return '<div class="hm-month"><div class="hm-t">' + m.y + '/' + m.mo + '</div>' +
        '<div class="hm-w">' + WD.map(w => '<b>' + w + '</b>').join('') + '</div>' +
        '<div class="hm-g">' + cells + '</div></div>';
    }).join('')
    : '<div class="empty">还没有学习记录</div>';

  const rows = [];
  rows.push({ id: S.device.id, name: S.device.name || '本机', plat: S.device.platform, me: true, n: '-', sync: '本机' });
  (S.peers || []).forEach(p => rows.push({
    id: p.device_id, name: p.name || p.device_id, plat: p.platform,
    me: false, n: p.row_count, sync: p.last_sync || ''
  }));
  $('#devices').innerHTML = '<table class="list"><thead><tr><th>设备</th><th>平台</th><th>进度条数</th><th>最后同步</th><th></th></tr></thead><tbody>' +
    rows.map(r => '<tr><td>' + esc(r.name) + (r.me ? '（本机）' : '') + '</td><td>' + esc(r.plat || '') + '</td>' +
      '<td>' + esc(r.n) + '</td><td>' + esc(r.sync) + '</td>' +
      '<td>' + (r.me ? '' : '<button class="sm ghost" data-peer="' + esc(r.id) + '">合并…</button>') + '</td></tr>').join('') +
    '</tbody></table>';
  $$('[data-peer]').forEach(b => b.addEventListener('click', () => mergeUI(b.getAttribute('data-peer'))));
}

async function mergeUI(peer) {
  toast('正在比对…');
  const d = await api('/api/progress/diff?peer=' + encodeURIComponent(peer));
  const items = d.items || [];
  if (!items.length) { toast('两边没有差异'); return; }
  const show = items.slice(0, 30);
  closeSheet();
  const mask = document.createElement('div');
  mask.className = 'sheet-mask'; mask.id = 'kgsheet';
  mask.innerHTML = '<div class="sheet"><h3>合并 ' + esc(peer) + ' 的进度（' + items.length + ' 项差异）' +
    I('默认保留本机；选「用对方」才覆盖本机，被覆盖的旧值会进垃圾箱，可在设置里清') + '</h3>' +
    '<div class="row" style="margin-bottom:8px">' +
    '<button class="sm" id="all-local">全部保留本机</button>' +
    '<button class="sm" id="all-peer">全部用对方</button></div>' +
    show.map((it, i) => '<div class="opt-item" data-i="' + i + '">' +
      '<span>' + esc(it.qid) + '<br><span class="n">本机 ' + esc(it.rec_local || '无') +
      ' · 对方 ' + esc(it.rec_peer || '无') + (it.conflict ? ' · 冲突' : '') + '</span></span>' +
      '<span><button class="sm" data-pick="local" data-i="' + i + '">本机</button> ' +
      '<button class="sm" data-pick="peer" data-i="' + i + '">对方</button></span></div>').join('') +
    '<div class="row end" style="margin-top:10px"><button class="ghost" id="mg-cancel">取消</button>' +
    '<button class="primary" id="mg-save">应用</button></div></div>';
  mask.addEventListener('click', ev => { if (ev.target === mask) closeSheet(); });
  document.body.appendChild(mask);
  const picks = {};
  $$('[data-pick]', mask).forEach(b => b.addEventListener('click', () => {
    picks[+b.getAttribute('data-i')] = b.getAttribute('data-pick');
    toast('第 ' + (+b.getAttribute('data-i') + 1) + ' 项：用' + (b.getAttribute('data-pick') === 'peer' ? '对方' : '本机'));
  }));
  $('#all-local').onclick = () => { show.forEach((_, i) => picks[i] = 'local'); toast('已全选保留本机'); };
  $('#all-peer').onclick = () => { show.forEach((_, i) => picks[i] = 'peer'); toast('已全选使用对方'); };
  $('#mg-cancel').onclick = closeSheet;
  $('#mg-save').onclick = async () => {
    const decisions = show.map((it, i) => ({ qid: it.qid, action: picks[i] || 'local' }));
    const r = await post('/api/progress/merge', { peer: peer, decisions: decisions });
    closeSheet();
    toast('合并完成：应用 ' + r.applied + ' 项，留档 ' + r.trashed + ' 项');
    renderProgress();
  };
}

// ---------------- 设置页 ----------------
function setRow(label, ctl, tip) {
  return '<div class="set-row"><div class="label">' + esc(label) + (tip ? I(tip) : '') + '</div>' +
    '<div class="ctl">' + ctl + '</div></div>';
}
function sw(on, id) {
  return '<label class="switch"><input type="checkbox" id="' + id + '"' + (on ? ' checked' : '') + '></label>';
}
function sel(opts, val, id) {
  return '<select id="' + id + '">' + opts.map(o =>
    '<option value="' + esc(o[0]) + '"' + (String(o[0]) === String(val) ? ' selected' : '') + '>' +
    esc(o[1]) + '</option>').join('') + '</select>';
}

async function renderSettings() {
  const app = $('#app');
  app.innerHTML = '<div class="loading">加载中…</div>';
  const gh = await api('/api/github/config').catch(() => ({}));
  const dev = S.device || (await api('/api/device/info')).device;
  S.device = dev;
  const native = window.KaogongNative || null;

  app.innerHTML =
    '<h2>外观</h2>' +
    '<div class="card">' +
    setRow('字号', sel([[14, '小'], [16, '中'], [18, '大'], [20, '特大']], CFG.fs, 's-fs')) +
    setRow('主题', sel(THEMES, CFG.theme, 's-theme'), '浅色默认珊瑚宫；深色可选芙宁娜/奥黛塔；原有浅色·深色·护眼都保留') +
    setRow('每次刷新题量', sel([[10, '10'], [20, '20'], [30, '30'], [50, '50']], CFG.size, 's-size'), '一次练习抽多少题') +
    '</div>' +
    '<h2>做题行为</h2>' +
    '<div class="card">' +
    setRow('音效', sw(CFG.sound, 's-sound')) +
    setRow('做完即展示答案', sw(CFG.revealNow, 's-reveal'), '关闭时作答后需手动点「揭示答案」') +
    setRow('固定显示题号栏', sw(CFG.pinList, 's-pin'), '窄屏下题号栏会变成抽屉') +
    '</div>' +
    (native ? (
      '<h2>安卓原生</h2><div class="card">' +
      '<div class="row"><button class="sm" id="n-sync">从电脑同步题库</button>' +
      '<button class="sm" id="n-gh">从 GitHub 更新题库</button>' +
      '<button class="sm" id="n-reload">重新加载页面</button></div></div>') : '') +
    '<h2>前端热更' + I('不重装 APK：从电脑拉 4 个静态文件到本机热更目录，刷新即生效；出问题可一键回退内置版') + '</h2>' +
    '<div class="card">' +
    '<div class="set-row"><div class="label">当前前端</div><div class="ctl" id="h-ver">读取中…</div></div>' +
    '<label class="field"><span>电脑地址（跑着 kaogong 的那台，同局域网；留空用默认）</span>' +
      '<input id="h-base" value="' + esc(CFG.pcBase || '') + '" placeholder="留空＝用默认地址"></label>' +
    '<div class="row"><button class="sm" id="h-pull">从电脑拉最新前端</button>' +
    '<button class="sm ghost" id="h-save">保存地址</button>' +
    '<button class="sm ghost" id="h-reset">回退到内置版本</button></div>' +
    '<div id="h-out" class="meta" style="margin-top:8px;font-size:.86em;color:var(--muted)">' +
      '地址同时用于：前端热更 · 进度拉取 · <b>题目图片回源</b>（图片走本机缓存，看过一次即离线可看）</div></div>' +
    '<h2>从电脑同步进度' + I('同一局域网直连，不用 GitHub：拉到后按对端设备存起来，仍走「合并」逐题取舍') + '</h2>' +
    '<div class="card"><div class="row"><span class="meta" style="flex:1">使用上面「前端热更」里设置的电脑地址</span>' +
      '<button class="sm" id="p-pull">拉电脑进度</button></div>' +
    '<div id="p-out" class="meta" style="margin-top:8px;font-size:.86em;color:var(--muted)"></div></div>' +
    '<h2>进度同步（GitHub）' + I('只上传本机自己那一份、只写 progress/dev-<本机id>.json；不碰别人的文件，所以不会冲突') + '</h2>' +
    '<div class="card">' +
    '<div class="set-row"><div class="label">本机设备</div><div class="ctl">' +
      esc(dev.name || '本机') + ' · ' + esc(dev.id) + '</div></div>' +
    '<label class="field"><span>仓库（owner/name）</span><input id="g-repo" value="' + esc(gh.repo || '') + '" placeholder="lizhen/kaogong-progress"></label>' +
    '<label class="field"><span>Token（只需写权限；读取公开仓不需要）</span><input id="g-token" type="password" value="" placeholder="' + (gh.token_set ? '已配置，留空则不改' : '粘贴 PAT') + '"></label>' +
    '<div class="row"><label class="field" style="flex:1"><span>分支</span><input id="g-branch" value="' + esc(gh.branch || 'main') + '"></label>' +
    '<label class="field" style="flex:1"><span>目录</span><input id="g-dir" value="' + esc(gh.dir || 'progress') + '"></label></div>' +
    '<div class="row"><button class="sm" id="g-save">保存配置</button>' +
    '<button class="sm" id="g-test">测试连通</button>' +
    '<button class="sm" id="g-push">上传本机进度</button>' +
    '<button class="sm" id="g-pull">拉取其他设备</button></div>' +
    '<div id="g-out" class="meta" style="margin-top:8px;font-size:.86em;color:var(--muted)"></div>' +
    '</div>' +
    '<h2>进度垃圾箱' + I('合并时被覆盖掉的旧进度留在这里，不会立刻消失；确认无误后可清空') + '</h2>' +
    '<div class="card"><div class="row"><span id="tr-n">读取中…</span><span class="spacer"></span>' +
    '<button class="sm ghost" id="tr-purge">清空垃圾箱</button></div></div>';

  $('#s-fs').onchange = e => { CFG.fs = +e.target.value; saveCfg(); };
  $('#s-theme').onchange = e => { CFG.theme = e.target.value; saveCfg(); };
  $('#s-sound').onchange = e => { CFG.sound = e.target.checked; saveCfg(); };
  $('#s-size').onchange = e => { CFG.size = +e.target.value; saveCfg(); };
  $('#s-reveal').onchange = e => { CFG.revealNow = e.target.checked; saveCfg(); };
  $('#s-pin').onchange = e => { CFG.pinList = e.target.checked; saveCfg(); };

  if (native) {
    $('#n-sync').onclick = () => { try { native.syncFromPc(); } catch (e) { toast('原生调用失败'); } };
    $('#n-gh').onclick = () => { try { native.updateBankFromGithub(); } catch (e) { toast('原生调用失败'); } };
    $('#n-reload').onclick = () => { try { native.reloadPage(); } catch (e) { location.reload(); } };
  }

  api('/api/hot/info').then(h => {
    const el = $('#h-ver');
    if (el) el.textContent = (h.ver || '?') + (h.hot ? ' · 热更（已覆盖）' : ' · 内置');
  }).catch(() => {});

  // 地址留空 = 用默认（服务端内置默认 192.168.41.158:8300），不再强制用户先填
  const pcBaseVal = () => (($('#h-base') || {}).value || '').trim();
  api('/api/pc/info').then(pc => {
    const el = $('#h-base');
    if (el) el.placeholder = '留空＝' + (pc.base || pc.default || '');
  }).catch(() => {});

  $('#h-save').onclick = async () => {
    const base = pcBaseVal();
    try {
      const r = await post('/api/pc/base', { base: base });
      CFG.pcBase = base; saveCfg();
      $('#h-out').textContent = '已保存：' + r.base + (r.custom ? '' : '（默认）');
    } catch (e) { $('#h-out').textContent = '保存失败：' + e.message; }
  };

  $('#h-pull').onclick = async () => {
    const base = pcBaseVal();
    CFG.pcBase = base; saveCfg();
    $('#h-out').textContent = '拉取中…';
    try {
      const r = await post('/api/hot/pull', { base: base });
      if (!r.ok) { $('#h-out').textContent = '失败：' + (r.error || ''); return; }
      $('#h-out').textContent = '已更新 ' + Object.keys(r.files || {}).length + ' 个文件（' + (r.ver || '') + '），正在刷新…';
      setTimeout(() => location.reload(), 800);
    } catch (e) { $('#h-out').textContent = '失败：' + e.message; }
  };
  $('#h-reset').onclick = async () => {
    try {
      const r = await post('/api/hot/reset', {});
      $('#h-out').textContent = r.removed ? '已回退到内置版本，正在刷新…' : '本来就在用内置版本';
      if (r.removed) setTimeout(() => location.reload(), 800);
    } catch (e) { $('#h-out').textContent = '失败：' + e.message; }
  };
  $('#p-pull').onclick = async () => {
    const base = pcBaseVal();
    CFG.pcBase = base; saveCfg();
    $('#p-out').textContent = '拉取中…';
    try {
      const r = await post('/api/progress/pull_pc', { base: base });
      $('#p-out').textContent = r.ok
        ? ('已拉到电脑进度 ' + r.rows + ' 条，去「进度 → 合并」逐题取舍')
        : ('失败：' + (r.error || ''));
    } catch (e) { $('#p-out').textContent = '失败：' + e.message; }
  };
  $('#g-save').onclick = async () => {
    const body = { repo: $('#g-repo').value.trim(), branch: $('#g-branch').value.trim(), dir: $('#g-dir').value.trim() };
    const tk = $('#g-token').value.trim();
    if (tk) body.token = tk;
    const r = await post('/api/github/config', body);
    $('#g-out').textContent = '已保存：' + (r.config.repo || '（未填仓库）') + (r.config.token_set ? ' · token 已配置' : ' · 未配置 token');
  };
  $('#g-test').onclick = async () => {
    $('#g-out').textContent = '测试中…';
    const r = await post('/api/github/test', {});
    $('#g-out').textContent = r.ok
      ? ('连通正常：' + (r.login || r.repo || '') + (r.can_write ? ' · 有写权限' : ' · 无写权限（只能读）') +
         (r.note ? '　' + r.note : ''))
      : ('连通失败：' + (r.error || ''));
  };
  $('#g-push').onclick = async () => {
    $('#g-out').textContent = '上传中…';
    const r = await post('/api/github/push', {});
    $('#g-out').textContent = r.ok ? ('已上传 ' + r.path + '（' + r.rows + ' 条进度）') : ('上传失败：' + (r.error || ''));
  };
  $('#g-pull').onclick = async () => {
    $('#g-out').textContent = '拉取中…';
    const r = await post('/api/github/pull', {});
    if (!r.ok) { $('#g-out').textContent = '拉取失败：' + (r.error || ''); return; }
    const names = (r.pulled || []).map(p => p.device_id + '(' + p.rows + ')').join(', ');
    $('#g-out').textContent = '拉到 ' + (r.pulled || []).length + ' 台设备' + (names ? '：' + names : '') +
      ((r.errors || []).length ? ' · 失败 ' + r.errors.length + ' 个' : '');
  };

  const tr = await api('/api/trash?limit=1').catch(() => ({ count: 0 }));
  $('#tr-n').textContent = '共 ' + (tr.count || 0) + ' 条留档';
  $('#tr-purge').onclick = async () => {
    if (!confirm('清空进度垃圾箱？此操作不可恢复。')) return;
    const r = await post('/api/trash/purge', {});
    $('#tr-n').textContent = '共 ' + (r.count || 0) + ' 条留档';
    toast('已清空 ' + (r.purged || 0) + ' 条');
  };
}

// ---------------- 导入题目 ----------------
const IMP = { items: [], hint: '', warning: '', busy: false };

function draftCard(it, i) {
  const opts = (it.options || []).map(o =>
    '<div class="row" style="margin-top:6px"><b style="width:1.4em">' + esc(o.key) + '</b>' +
    '<input id="im-o' + i + '-' + esc(o.key) + '" value="' + esc(o.label || '') + '" style="flex:1"></div>').join('');
  const warn = (it.warn || []).length
    ? '<div class="verdict warn" style="margin:6px 0">' + esc((it.warn || []).join('；')) + '</div>' : '';
  return '<div class="card" style="margin-bottom:10px">' +
    '<div class="row" style="justify-content:space-between">' +
      '<label class="switch"><input type="checkbox" id="im-c' + i + '" checked>第 ' + (i + 1) + ' 题</label>' +
      '<span class="tag">' + esc(it.qtype || 'single') + '</span></div>' + warn +
    '<label class="field"><span>题干</span>' +
      '<textarea id="im-s' + i + '" rows="2" style="width:100%;font:inherit;padding:8px;border-radius:8px;' +
      'border:1px solid var(--line);background:var(--panel);color:var(--text)">' +
      esc((it.stem || '').replace(/<br\s*\/?>/gi, '\n')) + '</textarea></label>' +
    opts +
    '<label class="field"><span>答案（多选写多个字母，判断写 A=正确 B=错误）</span>' +
      '<input id="im-a' + i + '" value="' + esc(it.answer || '') + '"></label>' +
    '<label class="field"><span>解析</span>' +
      '<textarea id="im-an' + i + '" rows="2" style="width:100%;font:inherit;padding:8px;border-radius:8px;' +
      'border:1px solid var(--line);background:var(--panel);color:var(--text)">' +
      esc(it.analysis || '') + '</textarea></label></div>';
}

async function renderImport() {
  const app = $('#app');
  app.innerHTML = '<div class="loading">加载中…</div>';
  const boot = await loadBoot();
  const mods = (boot.modules || []).map(x => '<option>' + esc(x.module) + '</option>').join('');
  app.innerHTML =
    '<h2>导入题目' + I('支持 txt / md / docx / pdf 与截图。自动切题一定有瑕疵（OCR 同形字、PDF 断行），保存前请逐题校对') + '</h2>' +
    '<div class="card"><div class="row">' +
      '<button class="primary" id="im-file">选择文件</button>' +
      '<button id="im-img">选择图片</button>' +
      '<button class="ghost" id="im-paste">粘贴文本</button>' +
    '</div>' +
    '<input type="file" id="im-f" style="display:none" accept=".txt,.md,.docx,.pdf">' +
    '<input type="file" id="im-fi" style="display:none" accept="image/*">' +
    '<div id="im-status" style="margin-top:8px;color:var(--muted);font-size:.86em"></div>' +
    '<div id="im-pastebox" style="display:none;margin-top:8px">' +
      '<textarea id="im-text" rows="8" style="width:100%;font:inherit;padding:8px;border-radius:8px;' +
      'border:1px solid var(--line);background:var(--panel);color:var(--text)" ' +
      'placeholder="把题目正文粘进来，例如：&#10;1. 题干……&#10;A. 甲  B. 乙  C. 丙  D. 丁&#10;【答案】B&#10;【解析】……"></textarea>' +
      '<div class="row end" style="margin-top:6px"><button class="primary sm" id="im-dopaste">切题</button></div>' +
    '</div></div>' +
    '<div id="im-draft"></div>' +
    '<h2>我上传的题目' + I('只列 origin=我的 的题；可按关键词/模块筛选。删除只影响你自己导入的题') + '</h2>' +
    '<div class="card"><div class="row">' +
      '<input id="im-q" placeholder="搜题干 / 题号" style="flex:1;min-width:120px">' +
      '<select id="im-mod" style="flex:1;min-width:110px"><option value="">全部模块</option>' + mods + '</select>' +
      '<button class="sm ghost" id="im-search">筛选</button>' +
      '<button class="sm" id="im-practice">练这批</button>' +
    '</div></div><div id="im-mine"></div>';

  const status = msg => { const el = $('#im-status'); if (el) el.textContent = msg || ''; };

  async function upload(url, file) {
    status('识别中…（大文件/图片需要几秒）');
    IMP.busy = true;
    try {
      const r = await fetch(url + '?name=' + encodeURIComponent(file.name || 'paste.txt'),
        { method: 'POST', body: file });
      const j = await r.json();
      applyExtract(j);
    } catch (e) {
      status('识别失败：' + e.message);
    } finally { IMP.busy = false; }
  }

  function applyExtract(j) {
    if (!j.ok) { status('识别失败：' + (j.error || '')); return; }
    IMP.items = j.items || [];
    IMP.hint = j.paper_hint || '';
    IMP.warning = j.warning || '';
    status('抽到 ' + (j.chars || 0) + ' 字，切成 ' + IMP.items.length + ' 题' +
      (IMP.warning ? '（' + IMP.warning + '）' : ''));
    renderDraft(mods);
  }

  $('#im-file').onclick = () => $('#im-f').click();
  $('#im-img').onclick = () => $('#im-fi').click();
  $('#im-f').onchange = e => { const f = e.target.files[0]; if (f) upload('/api/import/file', f); };
  $('#im-fi').onchange = e => { const f = e.target.files[0]; if (f) upload('/api/import/ocr', f); };
  $('#im-paste').onclick = () => {
    const b = $('#im-pastebox'); b.style.display = b.style.display === 'none' ? '' : 'none';
  };
  $('#im-dopaste').onclick = () => {
    const txt = $('#im-text').value || '';
    if (!txt.trim()) return toast('先粘贴题目文本');
    upload('/api/import/file', new Blob([txt], { type: 'text/plain' }));
  };
  $('#im-search').onclick = () => { IMP.page = 1; loadMine(); };
  $('#im-q').onkeydown = e => { if (e.key === 'Enter') { IMP.page = 1; loadMine(); } };
  $('#im-practice').onclick = () => startSession({ mode: 'new', origin: 'mine', label: '我上传的题' });

  await loadMine();
  if (IMP.items.length) renderDraft(mods);
}

function renderDraft(mods) {
  const box = $('#im-draft');
  if (!box) return;
  if (!IMP.items.length) { box.innerHTML = ''; return; }
  box.innerHTML = '<h2>识别结果（' + IMP.items.length + ' 题）</h2>' +
    '<div class="card" style="margin-bottom:10px">' +
      '<label class="field" style="margin:0"><span>试卷名（这批题的试卷分组）</span>' +
        '<input id="im-paper" value="' + esc(IMP.hint || '') + '" placeholder="如 2023年四川省考行测"></label>' +
      '<div class="row" style="margin-top:8px">' +
        '<label class="field" style="flex:1;margin:0"><span>模块</span><select id="im-m2">' +
          '<option value="">未分类</option>' + mods + '</select></label>' +
        '<label class="field" style="flex:1;margin:0"><span>地区</span><input id="im-region" placeholder="如 四川"></label>' +
        '<label class="field" style="flex:1;margin:0"><span>年份</span><input id="im-year" placeholder="如 2023"></label>' +
      '</div>' +
      '<div class="row end" style="margin-top:10px">' +
        '<button class="ghost sm" id="im-all">全选 / 全不选</button>' +
        '<button class="primary" id="im-save">保存入库</button></div>' +
    '</div>' + IMP.items.map(draftCard).join('');

  $('#im-all').onclick = () => {
    const boxes = $$('#im-draft input[type=checkbox]');
    const allOn = boxes.every(b => b.checked);
    boxes.forEach(b => { b.checked = !allOn; });
  };
  $('#im-save').onclick = async () => {
    const pick = [];
    IMP.items.forEach((it, i) => {
      const cb = $('#im-c' + i);
      if (!cb || !cb.checked) return;
      const opts = (it.options || []).map(o => {
        const el = $('#im-o' + i + '-' + o.key);
        const label = el ? el.value : (o.label || '');
        return { key: o.key, label: label, html: label };
      });
      pick.push({
        stem: ($('#im-s' + i).value || '').replace(/\n/g, '<br>'),
        answer: ($('#im-a' + i).value || '').toUpperCase(),
        analysis: $('#im-an' + i).value || '',
        qtype: it.qtype || 'single', options: opts
      });
    });
    if (!pick.length) return toast('没有勾选任何题目');
    try {
      const r = await post('/api/import/save', {
        items: pick, paper: $('#im-paper').value.trim(),
        module: $('#im-m2').value, region: $('#im-region').value.trim(),
        year: $('#im-year').value.trim()
      });
      toast('已入库 ' + r.inserted + ' 题' + ((r.skipped || []).length ? '，跳过 ' + r.skipped.length : ''));
      IMP.items = []; IMP.hint = '';
      renderDraft(mods);
      loadMine();
    } catch (e) { toast('保存失败：' + e.message); }
  };
}

async function loadMine() {
  const box = $('#im-mine');
  if (!box) return;
  box.innerHTML = '<div class="loading">加载中…</div>';
  const q = new URLSearchParams();
  const kw = ($('#im-q') || {}).value, mod = ($('#im-mod') || {}).value;
  if (kw) q.set('q', kw.trim());
  if (mod) q.set('module', mod);
  q.set('size', '50');
  q.set('page', String(IMP.page || 1));
  try {
    const r = await api('/api/import/mine?' + q.toString());
    const rows = r.rows || [];
    box.innerHTML = '<div class="card" style="padding:8px 12px"><span class="meta">共 ' +
      (r.total || 0) + ' 题' + ((r.papers || []).length ? ' · 试卷 ' + (r.papers || []).length + ' 套' : '') +
      '</span></div>' +
      '<table class="list"><thead><tr><th>题号</th><th>模块</th><th>试卷</th><th>答案</th><th>状态</th><th></th></tr></thead><tbody>' +
      (rows.length ? rows.map(x => '<tr><td>' + esc(x.qid) + '</td><td>' + esc(x.module || '—') +
        '</td><td>' + esc((x.paper || '—').slice(0, 18)) + '</td><td>' + esc(x.answer || '—') +
        '</td><td>' + esc(x.status === 'new' ? '未做' : '已接触') + '</td>' +
        '<td><button class="sm ghost" data-del="' + x.id + '">删除</button></td></tr>').join('')
        : '<tr><td colspan="6" class="empty">还没有导入过题目</td></tr>') + '</tbody></table>';
    $$('[data-del]', box).forEach(b => b.addEventListener('click', async () => {
      if (!confirm('删除这道题？（只影响你自己导入的题）')) return;
      try {
        await post('/api/manage/delete', { id: +b.getAttribute('data-del') });
        toast('已删除');
        loadMine();
      } catch (e) { toast('删除失败：' + e.message); }
    }));
  } catch (e) {
    box.innerHTML = '<div class="empty">加载失败：' + esc(e.message) + '</div>';
  }
}

// ---------------- 启动 ----------------
applyCfg();
if (!location.hash) location.hash = '#/';
route();

})();
