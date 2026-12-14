/* DocFill 本地网页版 · 前端逻辑（工作区版） */
'use strict';

/* 页面版本：必须与 app_paths.APP_VERSION 一致。
   若后台仍在跑旧代码（浏览器已更新、服务进程没重启），版本不一致时页面顶部会醒目提示。 */
const UI_VERSION = '1.2.2';

const $ = (id) => document.getElementById(id);
const state = {
  biz: '',
  businesses: [],
  templates: [],
  tplIndex: [],        // 全部业务的模板索引（搜索 / 全部业务视图用）
  tplRecent: [],       // 最近使用的模板 [{business, file}]
  tplQuery: '',
  tplScope: 'current', // 模板区范围：current 当前业务 | all 全部业务
  tplResults: [],      // 当前渲染出来的可点击模板顺序 [{business, file}]
  tplActive: -1,       // 键盘上下键高亮的下标
  selectedTpl: { business: '', file: '' },
  vars: [],            // [{name,value,required,optional,group,editable,rule_mode,...}]
  autoNumbers: {},
  settings: {},
  roster: { batches: [], active: null, columns: [], key_field: '姓名', rows: [], filter: 'all' },
  selected: new Set(),
  parsed: null,
  promptResolve: null,
};

/* ============ 基础 ============ */
function toast(msg, ms = 2600) {
  const t = $('toast'); t.textContent = msg; t.hidden = false;
  clearTimeout(t._timer); t._timer = setTimeout(() => { t.hidden = true; }, ms);
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}
async function api(path, opts = {}) {  try {
    const o = Object.assign({}, opts, { headers: authHeaders(opts.headers) });
    const res = await fetch(path, o);
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      const data = await res.json();
      // 口令失效或被踢出：清掉本地 token，弹出登录框
      if (res.status === 401 && data && data.need_password) {
        setToken('');
        showAuth('请输入访问口令');
      }
      if (!res.ok && data.error) throw new Error(data.error);
      return data;
    }
    if (res.status === 401 || res.status === 403) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.error || '没有访问权限');
    }
    return res;
  } catch (e) {
    if (e.message && !e.message.includes('Failed to fetch')) throw e;
    throw new Error('无法连接本地服务，请确认程序仍在运行');
  }
}
function postJSON(path, payload) {
  return api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
}
function fileToB64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(',')[1] || '');
    r.onerror = () => reject(new Error('读取文件失败：' + file.name));
    r.readAsDataURL(file);
  });
}
function applyTheme(t) {
  document.documentElement.setAttribute('data-theme', t || 'ink');
  $('setTheme').value = t || 'ink';
}
function openModal(id) { $(id).hidden = false; }
function closeModal(id) { $(id).hidden = true; }
document.querySelectorAll('[data-close]').forEach(b => b.onclick = () => closeModal(b.dataset.close));
document.querySelectorAll('.modal').forEach(m => m.addEventListener('click', e => {
  // 口令框必须输完，点遮罩不关
  if (e.target === m && m.id !== 'authModal') m.hidden = true;
}));

/* ============ 悬停 / 键盘聚焦解释（data-tip） ============ */
const tipBox = $('tipBox');
let tipTarget = null;
let tipTimer = null;
function tipShow(el) {
  const text = el.getAttribute('data-tip');
  if (!text) return;
  tipTarget = el;
  tipBox.textContent = text;
  tipBox.hidden = false;
  const r = el.getBoundingClientRect();
  const bw = tipBox.offsetWidth, bh = tipBox.offsetHeight;
  const vw = window.innerWidth, vh = window.innerHeight;
  let left = r.left + r.width / 2 - bw / 2;
  left = Math.max(8, Math.min(left, vw - bw - 8));
  let top = r.top - bh - 8;
  if (top < 8) top = r.bottom + 8;
  if (top + bh > vh - 8) top = Math.max(8, vh - bh - 8);
  tipBox.style.left = left + 'px';
  tipBox.style.top = top + 'px';
}
function tipHide() {
  clearTimeout(tipTimer);
  tipTimer = null;
  tipTarget = null;
  tipBox.hidden = true;
}
function tipSchedule(el, delay) {
  if (!el || !el.getAttribute || !el.getAttribute('data-tip')) return;
  clearTimeout(tipTimer);
  tipTimer = setTimeout(() => { tipTimer = null; tipShow(el); }, delay || 0);
}
document.addEventListener('mouseover', (e) => {
  const el = e.target && e.target.closest ? e.target.closest('[data-tip]') : null;
  if (!el || el === tipTarget) return;
  tipSchedule(el, 160);
});
document.addEventListener('mouseout', (e) => {
  const el = e.target && e.target.closest ? e.target.closest('[data-tip]') : null;
  if (!el) return;
  const to = e.relatedTarget;
  if (to && el.contains && el.contains(to)) return;
  tipHide();
});
document.addEventListener('focusin', (e) => {
  const el = e.target && e.target.closest ? e.target.closest('[data-tip]') : null;
  // 输入框聚焦时不弹（避免挡住正在填的内容），提示在鼠标悬停时照常显示
  if (!el || e.target !== el) return;
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || '')) return;
  tipSchedule(el, 0);
});
document.addEventListener('focusout', () => tipHide());
document.addEventListener('mousedown', () => tipHide());
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') tipHide(); }, true);
window.addEventListener('scroll', () => tipHide(), true);
/* 设置项文字里的 ? 图标在 checkbox 的 label 里：点它只看解释，不要误勾选 */
document.addEventListener('click', (e) => {
  const i = e.target && e.target.closest ? e.target.closest('.tip-i') : null;
  if (i) { e.preventDefault(); e.stopPropagation(); }
}, true);

function askText(title, defVal = '') {
  return new Promise(resolve => {
    $('promptTitle').textContent = title;
    $('promptInput').value = defVal;
    state.promptResolve = resolve;
    openModal('promptModal');
    setTimeout(() => $('promptInput').focus(), 50);
  });
}
$('btnPromptOk').onclick = () => {
  const v = $('promptInput').value.trim();
  closeModal('promptModal');
  if (state.promptResolve) { state.promptResolve(v); state.promptResolve = null; }
};
$('promptInput').addEventListener('keydown', e => { if (e.key === 'Enter') $('btnPromptOk').click(); });

/* 自定义确认框：替代原生 confirm。
   原生 confirm 是同步阻塞，在无头/嵌入浏览器中会冻结主线程，
   导致正在进行中的 fetch 响应无法处理（表现为按钮卡住、结果不显示）。 */
function askConfirm(title, msg) {
  return new Promise(resolve => {
    $('confirmTitle').textContent = title || '确认';
    $('confirmMsg').textContent = msg || '';
    state.confirmResolve = resolve;
    openModal('confirmModal');
  });
}
$('btnConfirmYes').onclick = () => {
  closeModal('confirmModal');
  const r = state.confirmResolve; state.confirmResolve = null; if (r) r(true);
};
$('btnConfirmNo').onclick = () => {
  closeModal('confirmModal');
  const r = state.confirmResolve; state.confirmResolve = null; if (r) r(false);
};

/* ============ 内网共享 / 访问口令 ============ */
const TOKEN_KEY = 'docfill.token';
function getToken() { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } }
function setToken(t) {
  try { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ }
}
function authHeaders(extra) {
  const h = Object.assign({}, extra || {});
  const t = getToken();
  if (t) h['X-DocFill-Token'] = t;
  return h;
}
let shareState = null;

function showAuth(msg) {
  $('authError').textContent = msg || '';
  openModal('authModal');
  setTimeout(() => { try { $('authPassword').focus(); } catch (e) { /* ignore */ } }, 60);
}

async function copyText(text) {
  if (!text) { toast('没有可复制的地址'); return; }
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    // 内网 http 不是安全上下文，clipboard API 可能被禁，退回 execCommand
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e2) { toast('复制失败，请手动选中地址'); ta.remove(); return; }
    ta.remove();
  }
  toast('已复制：' + text, 2400);
}

function renderAddressBar(st) {
  if (!st) return;
  // 第一项永远显示"你现在打开的地址"：本机就是 127.0.0.1，同事打开就是内网地址
  $('addrLocal').textContent = location.origin || st.local_url || ('http://127.0.0.1:' + (st.port || 8765));
  const wrap = $('addrLanWrap'), sel = $('addrLanSelect'), hint = $('addrHint');
  if (st.share_mode) {
    wrap.hidden = false;
    const urls = st.lan_urls || [];
    // 用 datalist 而不是 select：自动探测不到时还能自己填（VPN/多网卡很常见）
    $('addrLanList').innerHTML = urls.map(u => `<option value="${esc(u)}"></option>`).join('');
    sel.value = urls[0] || st.primary_lan_url || '';
    if (st.has_password) {
      hint.textContent = (st.whitelist || []).length
        ? `白名单 ${st.whitelist.length} 项免密，其余需口令`
        : '其余同事需输入口令';
      hint.className = 'addr-hint';
    } else {
      hint.textContent = '未设口令，只有白名单能进';
      hint.className = 'addr-hint warn';
    }
    $('btnShareQuick').hidden = true;
  } else {
    wrap.hidden = true;
    hint.textContent = '仅本机使用';
    hint.className = 'addr-hint';
    $('btnShareQuick').hidden = false;
  }
}

async function loadShareState() {
  try {
    const r = await api('/api/share/state');
    shareState = r.state || {};
  } catch (e) {
    shareState = null;
  }
  if (shareState) renderAddressBar(shareState);
  return shareState || {};
}

async function doLogin() {
  const pwd = $('authPassword').value;
  if (!pwd) { $('authError').textContent = '请输入口令'; return; }
  try {
    const r = await postJSON('/api/auth/login', { password: pwd });
    if (r.token) setToken(r.token);
    $('authPassword').value = ''; $('authError').textContent = '';
    closeModal('authModal');
    await boot();
  } catch (e) {
    $('authError').textContent = e.message;
  }
}

$('btnAuthLogin').onclick = doLogin;
$('authPassword').addEventListener('keydown', e => { if (e.key === 'Enter') doLogin(); });
$('btnCopyLocal').onclick = () => copyText(($('addrLocal').textContent || '').trim());
$('btnCopyLan').onclick = () => {
  const v = $('addrLanSelect').value;
  if (!v) { toast('未检测到内网地址，请确认已连内网'); return; }
  copyText(v);
};
$('btnShareQuick').onclick = () => openSettings('share');
$('btnLogout').onclick = async () => {
  try { await postJSON('/api/auth/logout', {}); } catch (e) { /* 忽略 */ }
  setToken('');
  location.reload();
};

function switchSettingsTab(name) {
  const btn = document.querySelector(`.stab[data-stab="${name}"]`);
  if (btn) btn.click();
}

function renderShareStatus(st) {
  if (!st) return;
  const bits = [];
  bits.push(st.share_mode ? '当前：<b class="ok">内网共享已开启</b>' : '当前：<b>仅本机</b>（只有这台电脑能打开）');
  if (st.share_mode) {
    bits.push(st.has_password ? '口令：已设置' : '口令：<span class="warn">未设置（非白名单会被直接拒绝）</span>');
    bits.push('白名单：' + ((st.whitelist || []).length ? esc(st.whitelist.join('、')) : '空'));
    bits.push('内网地址：' + ((st.lan_urls || []).length ? esc(st.lan_urls.join('、')) : '未检测到'));
  }
  if (st.bound_matches === true) {
    bits.push('当前实际监听：' + esc(st.bound_host || '') + ':' + esc(st.bound_port || ''));
  } else if (st.bound_matches === false) {
    bits.push('<span class="warn">监听未与配置一致' + (st.bound_error ? '：' + esc(st.bound_error) : '') + '</span>');
  }
  $('shareStatus').innerHTML = bits.join('<br>');
}

async function loadShareIntoForm() {
  const st = await loadShareState();
  $('setShareMode').checked = !!st.share_mode;
  $('setSharePort').value = st.port || 8765;
  $('setWhitelist').value = (st.whitelist || []).join('\n');
  $('setRemoteHostActions').checked = !!st.allow_remote_host_actions;
  $('setSharePassword').value = '';
  $('setClearPassword').checked = false;
  $('btnLogout').hidden = !(st.share_mode && st.is_local === false && getToken());
  renderShareStatus(st);
}

/* ============ 初始化 ============ */
function lsGet(key) { try { return localStorage.getItem(key) || ''; } catch (e) { return ''; } }
function lsSet(key, value) {
  try { value ? localStorage.setItem(key, value) : localStorage.removeItem(key); } catch (e) { /* ignore */ }
}
const LAST_BIZ_KEY = 'docfill.lastBiz';
const lastTplKey = (biz) => 'docfill.lastTpl.' + biz;

async function init() {
  // 先问共享状态：内网共享且没带 token 时，停在口令框，不要先打一堆接口
  const st = await loadShareState();
  if (st.need_password) { showAuth('请输入访问口令'); return; }
  await boot();
}

function showStaleBanner(backendVersion) {
  $('staleText').innerHTML = `<b>后台服务仍是旧版本 v${esc(backendVersion)}</b>，而本页面已更新到 v${UI_VERSION}，`
    + `所以新功能（模板搜索、全部业务、回车跳转、悬停解释等）暂时用不了。`
    + `请到运行 <code>python start.py</code> 的窗口按 <b>Ctrl+C</b> 停止旧服务，再重新运行一次，然后点右边按钮刷新本页。`;
  $('staleBanner').hidden = false;
}
$('btnStaleReload').onclick = () => location.reload();

async function boot() {
  try {
    const h = await api('/api/health');
    const el = $('statusDot');
    const stale = !!(h.version && h.version !== UI_VERSION);
    if (stale) {
      showStaleBanner(h.version);
      el.textContent = '● 后台版本过旧 v' + h.version;
      el.className = 'status off';
    } else {
      $('staleBanner').hidden = true;
      el.textContent = '● 已连接 v' + h.version;
      el.className = 'status on';
    }
    $('pathInfo').textContent = '模板：' + h.templates_root + ' · 输出：' + h.output_root;
    const s = await api('/api/settings');
    state.settings = s.settings || {};
    applyTheme(state.settings.theme);
    await loadBusinesses();
    await loadTemplateIndex();
    await loadShareState();
  } catch (e) {
    $('statusDot').textContent = '● ' + e.message;
    $('statusDot').className = 'status off';
  }
}

/* ============ 业务 ============ */
async function loadBusinesses() {
  const r = await api('/api/businesses');
  state.businesses = r.businesses || [];
  const sel = $('bizSelect');
  sel.innerHTML = state.businesses.map(b =>
    `<option value="${esc(b.name)}">${esc(b.name)}（模板 ${b.template_count} · 变量 ${b.variable_count}）</option>`
  ).join('') || '<option value="">（还没有业务，点「新建业务」）</option>';
  if (state.businesses.length) {
    const saved = lsGet(LAST_BIZ_KEY);
    const keep = state.businesses.find(b => b.name === state.biz) ? state.biz
      : (state.businesses.find(b => b.name === saved) ? saved : state.businesses[0].name);
    sel.value = keep;
    await selectBusiness(keep);
  } else {
    state.biz = '';
    state.templates = []; state.vars = []; state.selectedTpl = { business: '', file: '' };
    renderTemplates(); renderVars();
    $('bizMeta').textContent = '';
  }
}
$('bizSelect').onchange = () => selectBusiness($('bizSelect').value);

async function selectBusiness(name, opts = {}) {
  state.biz = name;
  lsSet(LAST_BIZ_KEY, name);
  if ($('bizSelect').value !== name) $('bizSelect').value = name;
  state.selected.clear();
  $('bizMeta').textContent = '';
  await Promise.all([loadTemplates(true), loadVariables()]);
  await loadRoster();
  // 恢复该业务上次选中的模板（没有就用第一个）
  const wanted = opts.selectFile || lsGet(lastTplKey(name));
  if (wanted && state.templates.some(t => t.file === wanted)) {
    state.selectedTpl = { business: name, file: wanted };
  } else if (state.templates.length) {
    state.selectedTpl = { business: name, file: state.templates[0].file };
  } else {
    state.selectedTpl = { business: '', file: '' };
  }
  if (state.selectedTpl.file) lsSet(lastTplKey(name), state.selectedTpl.file);
  renderTemplates();
  if (opts.reveal) revealSelectedTemplate();
}
$('btnNewBiz').onclick = async () => {
  const name = await askText('新建业务名称');
  if (!name) return;
  try {
    await postJSON('/api/business/create', { name });
    toast('已创建业务：' + name);
    await loadBusinesses();
    $('bizSelect').value = name;
    await selectBusiness(name);
    await loadTemplateIndex();
  } catch (e) { toast(e.message); }
};
$('btnDelBiz').onclick = async () => {
  if (!state.biz) return;
  if (!(await askConfirm('删除业务', `确定删除业务「${state.biz}」及其模板？\n（名单、编号等状态数据会保留）`))) return;
  try {
    if (state.selectedTpl.business === state.biz) state.selectedTpl = { business: '', file: '' };
    await postJSON('/api/business/delete', { name: state.biz });
    await loadBusinesses();
    await loadTemplateIndex();
  }
  catch (e) { toast(e.message); }
};

/* ============ 模板：全局索引 / 搜索 / 最近使用 / 快捷选择 ============ */
async function loadTemplateIndex() {
  try {
    const r = await api('/api/template/index');
    state.tplIndex = r.templates || [];
    state.tplRecent = r.recent || [];
  } catch (e) { /* 保留旧索引，不阻断界面 */ }
  renderTemplates();
}

function splitTerms(q) {
  return String(q || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
}
function escRe(s) { return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
function markTerms(text, terms) {
  const s = String(text == null ? '' : text);
  if (!terms || !terms.length) return esc(s);
  const re = new RegExp(terms.map(escRe).join('|'), 'gi');
  let out = '', last = 0, m;
  while ((m = re.exec(s)) !== null) {
    if (!m[0].length) { re.lastIndex++; continue; }
    out += esc(s.slice(last, m.index)) + '<mark>' + esc(m[0]) + '</mark>';
    last = m.index + m[0].length;
  }
  return out + esc(s.slice(last));
}
function tplVarNames(t) {
  return (t.variables || [])
    .map(v => (typeof v === 'string' ? v : (v && v.name) || ''))
    .filter(Boolean);
}
function tplVarsText(t) {
  if (t.error) return '解析失败：' + t.error;
  const names = tplVarNames(t);
  return names.length ? names.join('、') : '（无变量）';
}

async function loadTemplates(silent) {
  if (!state.biz) { state.templates = []; if (!silent) renderTemplates(); return; }
  const r = await api('/api/template/list?business=' + encodeURIComponent(state.biz));
  state.templates = r.templates || [];
  if (!silent) renderTemplates();
}

function renderTplRecent() {
  const box = $('tplRecent');
  const exists = new Set((state.tplIndex || []).map(t => t.business + '\u0000' + t.file));
  const items = (state.tplRecent || [])
    .filter(r => exists.has(r.business + '\u0000' + r.file))
    .slice(0, 8);
  if (!items.length || splitTerms(state.tplQuery).length) {
    box.hidden = true; box.innerHTML = ''; return;
  }
  box.hidden = false;
  box.innerHTML = '<span class="tpl-recent-label">最近</span>' + items.map((r, i) =>
    `<button type="button" class="tpl-chip" data-ri="${i}" title="${esc(r.business)} / ${esc(r.file)}">${esc(r.file)}<span class="tpl-chip-biz">${esc(r.business)}</span></button>`
  ).join('');
  box.querySelectorAll('.tpl-chip').forEach(b => b.onclick = () => {
    const r = items[+b.dataset.ri];
    if (r) chooseTemplate(r.business, r.file);
  });
}

/* 构造一个模板条目；同时把可点击顺序记进 state.tplResults（供键盘上下选择） */
function makeTplItem(t, terms, opts = {}) {
  const biz = t.business || state.biz;
  const div = document.createElement('div');
  div.className = 'tpl-item';
  div.setAttribute('role', 'option');
  div.dataset.biz = biz;
  div.dataset.file = t.file;
  if (state.selectedTpl.business === biz && state.selectedTpl.file === t.file) {
    div.classList.add('selected');
  }
  div.dataset.idx = String(state.tplResults.length);
  state.tplResults.push({ business: biz, file: t.file });

  const showBiz = opts.showBiz !== false;
  const names = tplVarNames(t);
  const varsText = tplVarsText(t);
  const varHit = terms && terms.length && names.some(n => {
    const low = n.toLowerCase();
    return terms.some(x => low.includes(x));
  });
  const titleHtml = markTerms(t.file, terms)
    + (showBiz ? ` <span class="tpl-biz-badge">${esc(biz)}</span>` : '');
  const varsHtml = (varHit ? '含变量：' : '') + markTerms(varsText, terms);
  div.innerHTML = `<div class="tpl-main">
      <div class="tpl-title"><span class="fname">${titleHtml}</span></div>
      <div class="fvars">${varsHtml}</div>
    </div>
    <button class="del" type="button" data-tip="删除这个模板（只删模板文件，已生成的文档不受影响）">×</button>`;
  return div;
}

function renderTemplates() {
  const box = $('tplList');
  const terms = splitTerms(state.tplQuery);
  state.tplResults = [];
  state.tplActive = -1;
  document.querySelectorAll('.tpl-scope-btn').forEach(b =>
    b.classList.toggle('active', b.dataset.scope === state.tplScope));
  renderTplRecent();

  const empty = (html) => { box.innerHTML = `<div class="empty">${html}</div>`; };

  // 1) 有搜索词：跨全部业务搜索，模板名 / 业务名 / 变量名都匹配（空格分词为“且”）
  if (terms.length) {
    const matched = (state.tplIndex || []).filter(t => {
      const hay = [t.file, t.business, ...tplVarNames(t)].join('\n').toLowerCase();
      return terms.every(term => hay.includes(term));
    });
    const rank = (t) => {
      const name = String(t.file || '').toLowerCase();
      const biz = String(t.business || '').toLowerCase();
      if (terms.every(term => name.includes(term))) return 0;
      if (terms.some(term => name.includes(term))) return 1;
      if (terms.every(term => biz.includes(term))) return 2;
      return 3;
    };
    matched.sort((a, b) => rank(a) - rank(b)
      || String(a.file).localeCompare(String(b.file), 'zh-Hans-CN')
      || String(a.business).localeCompare(String(b.business), 'zh-Hans-CN'));
    $('tplCount').textContent = `找到 ${matched.length} 个（全部业务）`;
    if (!matched.length) {
      empty(`没有匹配「${esc(state.tplQuery.trim())}」的模板<br><span class="muted">可搜模板名、业务名或变量名；按 Esc 清空搜索</span>`);
      return;
    }
    box.innerHTML = '';
    const frag = document.createDocumentFragment();
    matched.forEach(t => frag.appendChild(makeTplItem(t, terms, { showBiz: true })));
    box.appendChild(frag);
    return;
  }

  // 2) 无搜索词 + 全部业务：按业务分组平铺
  if (state.tplScope === 'all') {
    const byBiz = new Map();
    (state.businesses || []).forEach(b => byBiz.set(b.name, []));
    (state.tplIndex || []).forEach(t => {
      if (!byBiz.has(t.business)) byBiz.set(t.business, []);
      byBiz.get(t.business).push(t);
    });
    const groups = [];
    byBiz.forEach((items, biz) => { if (items.length) groups.push({ biz, items }); });
    const total = (state.tplIndex || []).length;
    $('tplCount').textContent = total ? `全部 ${total} 个 · ${groups.length} 个业务` : '';
    if (!total) { empty('还没有模板，点右上角上传'); return; }
    box.innerHTML = '';
    const frag = document.createDocumentFragment();
    groups.forEach(g => {
      const head = document.createElement('div');
      head.className = 'tpl-group';
      head.innerHTML = `<span>${esc(g.biz)}</span><span class="muted">${g.items.length} 个</span>`;
      frag.appendChild(head);
      g.items.forEach(t => frag.appendChild(makeTplItem(t, null, { showBiz: false })));
    });
    box.appendChild(frag);
    return;
  }

  // 3) 无搜索词 + 当前业务：保持原来的纵向列表
  $('tplCount').textContent = state.templates.length ? `${state.templates.length} 个` : '';
  if (!state.templates.length) { empty('还没有模板，点右上角上传'); return; }
  box.innerHTML = '';
  const frag = document.createDocumentFragment();
  state.templates.forEach(t => {
    frag.appendChild(makeTplItem({
      business: state.biz, file: t.file, error: t.error,
      variables: (t.variables || []).map(v => (v && v.name) || v),
    }, null, { showBiz: false }));
  });
  box.appendChild(frag);
}

function revealSelectedTemplate() {
  const el = $('tplList').querySelector('.tpl-item.selected');
  if (el && el.scrollIntoView) {
    try { el.scrollIntoView({ block: 'nearest' }); } catch (e) { /* ignore */ }
  }
}
function updateTplActive(idx) {
  state.tplActive = idx;
  $('tplList').querySelectorAll('.tpl-item').forEach(el => {
    const on = +el.dataset.idx === idx;
    el.classList.toggle('kb-active', on);
    if (on && el.scrollIntoView) {
      try { el.scrollIntoView({ block: 'nearest' }); } catch (e) { /* ignore */ }
    }
  });
}

/* 选中一个模板：自动切到它所属业务并高亮（清空搜索词） */
async function chooseTemplate(business, file) {
  if (!business || !file) return;
  if (state.tplQuery) { state.tplQuery = ''; $('tplSearch').value = ''; }
  if (business !== state.biz) {
    await selectBusiness(business, { selectFile: file });
  } else {
    state.selectedTpl = { business, file };
    lsSet(lastTplKey(business), file);
    renderTemplates();
  }
  revealSelectedTemplate();
}

$('tplList').onclick = async (e) => {
  const item = e.target.closest('.tpl-item');
  if (!item) return;
  const biz = item.dataset.biz, file = item.dataset.file;
  if (e.target.closest('.del')) {
    e.stopPropagation();
    if (!(await askConfirm('删除模板', `删除模板「${file}」？（业务：${biz}）`))) return;
    try {
      await postJSON('/api/template/delete', { business: biz, file });
      if (state.selectedTpl.business === biz && state.selectedTpl.file === file) {
        state.selectedTpl = { business: '', file: '' };
        lsSet(lastTplKey(biz), '');
      }
      await loadBusinesses();
      await loadTemplateIndex();
      toast('已删除模板：' + file);
    } catch (err) { toast(err.message); }
    return;
  }
  chooseTemplate(biz, file);
};

$('tplSearch').addEventListener('input', () => {
  state.tplQuery = $('tplSearch').value || '';
  renderTemplates();
});
$('tplSearch').addEventListener('keydown', (e) => {
  if (e.isComposing) return;
  if (e.key === 'Escape') {
    if ($('tplSearch').value) {
      $('tplSearch').value = ''; state.tplQuery = ''; renderTemplates();
    } else {
      $('tplSearch').blur();
    }
    return;
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    if (!state.tplResults.length) return;
    e.preventDefault();
    const delta = e.key === 'ArrowDown' ? 1 : -1;
    let next = state.tplActive + delta;
    if (state.tplActive < 0) next = delta > 0 ? 0 : state.tplResults.length - 1;
    if (next < 0) next = state.tplResults.length - 1;
    if (next >= state.tplResults.length) next = 0;
    updateTplActive(next);
    return;
  }
  if (e.key === 'Enter') {
    if (!state.tplResults.length) return;
    e.preventDefault();
    const idx = state.tplActive >= 0 ? state.tplActive : 0;
    const r = state.tplResults[idx];
    if (r) chooseTemplate(r.business, r.file);
  }
});
document.querySelectorAll('.tpl-scope-btn').forEach(b => b.onclick = () => {
  state.tplScope = b.dataset.scope;
  if (state.tplScope === 'all' && !state.tplIndex.length) loadTemplateIndex();
  else renderTemplates();
});

function isTypingTarget(el) {
  if (!el) return false;
  const tag = (el.tagName || '').toLowerCase();
  return tag === 'input' || tag === 'textarea' || tag === 'select' || el.isContentEditable;
}
document.addEventListener('keydown', (e) => {
  // 弹窗打开时不抢占快捷键
  if (document.querySelector('.modal:not([hidden])')) return;
  if (!$('paneSingle').classList.contains('active')) return;
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === 'k' || e.key === 'K')) {
    e.preventDefault();
    $('tplSearch').focus(); $('tplSearch').select();
    return;
  }
  if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !isTypingTarget(e.target)) {
    e.preventDefault();
    $('tplSearch').focus(); $('tplSearch').select();
  }
});

$('btnUploadTpl').onclick = () => $('tplInput').click();
$('tplInput').onchange = async () => {
  const files = Array.from($('tplInput').files); $('tplInput').value = '';
  if (!files.length || !state.biz) { if (!state.biz) toast('请先新建业务'); return; }
  toast('正在上传并识别变量…');
  try {
    let last = '';
    for (const f of files) {
      const r = await postJSON('/api/template/upload', {
        business: state.biz, filename: f.name, content_b64: await fileToB64(f),
      });
      last = (r && r.file) || f.name;
    }
    state.tplQuery = ''; $('tplSearch').value = '';
    state.selectedTpl = { business: state.biz, file: last };
    lsSet(lastTplKey(state.biz), last);
    await loadBusinesses();
    await loadTemplateIndex();
    revealSelectedTemplate();
    toast('已上传 ' + files.length + ' 个模板');
  } catch (e) { toast(e.message); }
};

/* ============ 变量表（单人） ============ */
async function loadVariables() {
  if (!state.biz) { state.vars = []; state.autoNumbers = {}; renderVars(); return; }
  const r = await api('/api/variables/state?business=' + encodeURIComponent(state.biz));
  state.vars = r.variables || [];
  state.autoNumbers = r.auto_numbers || {};
  $('bizMeta').textContent = `模板 ${r.template_count} 个 · 变量 ${state.vars.length} 个`;
  renderVars();
  updateAutoNumInfo();
}

function renderVars() {
  const body = $('varBody');
  const q = ($('varSearch').value || '').trim().toLowerCase();
  const rows = state.vars.filter(v => !q || v.name.toLowerCase().includes(q));
  $('varCount').textContent = `（共 ${state.vars.length} 个）`;
  if (!rows.length) { body.innerHTML = '<tr><td colspan="4" class="empty">没有变量</td></tr>'; return; }
  let lastGroup = '';
  let html = '';
  rows.forEach(v => {
    const showGroup = v.group !== lastGroup;
    lastGroup = v.group;
    let tag = '';
    if (v.kind === 'aux') {
      tag = '<span class="tag aux" data-tip="辅助变量：模板正文里没有它，只在公式计算或文件名拼接时使用">辅助</span>';
    } else if (v.rule_mode === 'formula') {
      tag = '<span class="tag formula" data-tip="公式：按规则自动计算得出，不需要手填，也不能直接改；可点右上角【试算】查看结果">公式</span>';
    } else if (state.autoNumbers[v.name] !== undefined) {
      tag = '<span class="tag auto" data-tip="自动编号：生成文档时自动发号，这一格留空就行；也可以直接填你想要的编号覆盖（起始号在 设置 → 日期与编号 里配置）">自动编号</span>';
    }
    const val = v.editable
      ? `<input data-name="${esc(v.name)}" value="${esc(v.value)}" placeholder="点击填写" autocomplete="off" enterkeyhint="next">`
      : `<input data-name="${esc(v.name)}" value="${esc(v.value)}" class="ro-input" readonly data-tip="${v.rule_mode === 'formula' ? '公式自动计算的结果，只读；点【试算】可重新计算' : '自动计算，只读'}">`;
    const opt = v.optional
      ? '<span class="var-opt" data-tip="模板里用 {{变量?}} 标记的可选变量；其实所有变量都可以留空，留空生成时对应位置就是空白">可选</span>'
      : '';
    html += `<tr>
      <td class="c-group">${showGroup ? esc(v.group) : ''}</td>
      <td class="c-name">${esc(v.name)}${opt}</td>
      <td class="c-val">${val}</td>
      <td class="c-tag">${tag}</td>
    </tr>`;
  });
  body.innerHTML = html;
  body.querySelectorAll('input').forEach(inp => {
    inp.oninput = () => {
      const v = state.vars.find(x => x.name === inp.dataset.name);
      if (v) v.value = inp.value;
      debouncePreview();
    };
    inp.onkeydown = (e) => {
      // 中文输入法选字时的回车只是确认候选词，不能当成“跳到下一项”
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter' && !inp.readOnly) {
        e.preventDefault();
        moveVarFocus(inp, e.shiftKey ? -1 : 1);
      } else if (e.key === 'Escape') {
        inp.blur();
      }
    };
  });
}

/* 变量表回车跳转：焦点移到下一个（Shift+回车上一个）可编辑变量；最后一个则跳到「生成文档」 */
function moveVarFocus(from, delta) {
  const inputs = Array.from($('varBody').querySelectorAll('input:not([readonly])'));
  if (!inputs.length) return;
  const idx = inputs.indexOf(from);
  if (idx < 0) return;
  const next = idx + delta;
  if (next >= 0 && next < inputs.length) {
    const t = inputs[next];
    t.focus();
    try { if (t.value) t.select(); } catch (e) { /* ignore */ }
    return;
  }
  if (delta > 0 && idx === inputs.length - 1) {
    $('btnGenerateSingle').focus();
    toast('已是最后一个变量，再按一次回车即可生成文档', 2200);
  }
}
$('varSearch').oninput = renderVars;

function collectValues() {
  const o = {};
  state.vars.forEach(v => { o[v.name] = v.value == null ? '' : String(v.value); });
  return o;
}

let previewTimer = null;
function debouncePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(updateFilenamePreview, 400);
}
async function updateFilenamePreview() {
  const tpl = $('nameTemplate').value.trim();
  const code = $('filenamePreview');
  if (!tpl) { code.textContent = '—（用模板原名）'; return; }
  try {
    const r = await postJSON('/api/filename', { template: tpl, variables: collectValues(), business: state.biz });
    code.textContent = r.ok ? r.filename : '模板有误：' + (r.error || '');
  } catch (e) { code.textContent = '预览失败'; }
}
$('nameTemplate').addEventListener('input', updateFilenamePreview);

async function previewValues() {
  if (!state.biz) return;
  try {
    const r = await postJSON('/api/variables/preview', { business: state.biz, values: collectValues() });
    const changed = state.vars.filter(v => {
      const nv = r.values[v.name];
      return nv !== undefined && String(nv) !== String(v.value) && v.editable === false || (nv !== undefined && String(nv) !== String(v.value));
    });
    const lines = state.vars.filter(v => !v.editable).map(v => `${v.name} = ${r.values[v.name] ?? ''}`);
    if (r.rule_errors && r.rule_errors.length) {
      toast('公式/编号问题：' + r.rule_errors.map(e => e[0] + '：' + e[1]).join('；'), 4000);
    } else {
      toast(lines.length ? '试算：' + lines.slice(0, 4).join('，') : '试算完成，无自动计算项');
    }
    // 把公式值回填到只读格显示
    state.vars.forEach(v => { if (!v.editable && r.values[v.name] !== undefined) v.value = r.values[v.name]; });
    renderVars();
  } catch (e) { toast(e.message); }
}
$('btnPreview').onclick = previewValues;

/* ============ 智能粘贴 ============ */
$('btnParse').onclick = () => doParse(false);
$('btnParseFill').onclick = () => doParse(true);
async function doParse(autoFill) {
  const text = $('pasteText').value.trim();
  if (!text) { toast('请先粘贴文本'); return; }
  try {
    const r = await postJSON('/api/parse', { text, business: state.biz, multi: $('multiMode').checked });
    state.parsed = r;
    const box = $('parseResult');
    if (r.multi) {
      const blocks = r.results || [];
      box.innerHTML = blocks.map((b, i) => {
        const fs = (b.fields || []).map(f => `<span class="pill">${esc(f.label)}${esc(f.value)}</span>`).join('');
        return `<div class="parse-block"><div class="muted">第 ${i + 1} 人（${(b.fields || []).length} 项）</div>${fs}</div>`;
      }).join('');
      $('parseHint').textContent = `识别到 ${blocks.length} 人`;
      $('btnParseFill').disabled = blocks.length === 0;
    } else {
      const fields = r.fields || [];
      box.innerHTML = fields.map(f =>
        `<span class="pill ${f.in_template === false ? 'unused' : ''} ${f.conflict ? 'conflict' : ''}"><b>${esc(f.label)}</b>${esc(f.value)}${f.in_template === false ? '（模板无）' : ''}</span>`
      ).join('') || '<span class="muted">没有识别到字段</span>';
      if (r.rule_errors && r.rule_errors.length)
        box.innerHTML += `<div class="muted">规则提示：${esc(r.rule_errors.join('；'))}</div>`;
      $('parseHint').textContent = `识别到 ${fields.length} 项`;
      $('btnParseFill').disabled = fields.length === 0;
    }
    if (autoFill) fillParsed();
  } catch (e) { toast(e.message); }
}
function fillParsed() {
  if (!state.parsed) return;
  if (state.parsed.multi) {
    if (!state.biz) { toast('请先选择业务'); return; }
    $('rosterPasteText').value = $('pasteText').value;
    document.querySelector('.mode-tab[data-mode="batch"]').click();
    $('rosterPasteHint').textContent = `已识别 ${(state.parsed.results || []).length} 人，点「识别并加入名单」写入当前批次`;
    openModal('pasteRosterModal');
    return;
  }
  const fields = state.parsed.fields || [];
  let filled = 0;
  fields.forEach(f => {
    const v = state.vars.find(x => x.name === f.field || x.name === f.label);
    if (v && f.in_template !== false) { v.value = f.value; filled++; }
  });
  renderVars();
  updateFilenamePreview();
  toast(`已填入 ${filled} 个变量`);
}
$('btnParseFill').onclick = fillParsed;

/* ============ 历史 / 上次 / 下一单 ============ */
$('btnApplyLast').onclick = async () => {
  if (!state.biz) return;
  const r = await postJSON('/api/variables/apply-last', { business: state.biz });
  const vals = r.values || {};
  if (!Object.keys(vals).length) { toast('还没有上次数据'); return; }
  state.vars.forEach(v => { if (vals[v.name] !== undefined) v.value = vals[v.name]; });
  renderVars(); updateFilenamePreview();
  toast('已应用上次数据');
};
$('btnSaveLast').onclick = async () => {
  if (!state.biz) return;
  await postJSON('/api/variables/save-last', { business: state.biz, values: collectValues() });
  toast('已保存为上次数据');
};
$('btnNextCase').onclick = async () => {
  if (!state.biz) return;
  await postJSON('/api/variables/save-last', { business: state.biz, values: collectValues() });
  state.vars.forEach(v => { if (v.editable) v.value = ''; });
  renderVars(); updateFilenamePreview();
  toast('已清空（上次数据已保存）');
};
$('btnHistory').onclick = async () => {
  if (!state.biz) return;
  const r = await api('/api/history?business=' + encodeURIComponent(state.biz));
  const list = $('historyList');
  const recs = r.records || [];
  if (!recs.length) { list.innerHTML = '<div class="empty">暂无历史记录</div>'; }
  else {
    list.innerHTML = recs.map(rec => {
      const nm = rec.name || rec.values && (rec.values['姓名'] || rec.values['客户名']) || '记录';
      return `<div class="hist-item"><div><div class="hi-main">${esc(nm)}</div>
        <div class="hi-sub">${esc(rec.time || '')} · ${Object.keys(rec.values || {}).length} 项</div></div>
        <button class="btn small primary" data-id="${esc(rec.id)}">载入</button></div>`;
    }).join('');
    list.querySelectorAll('[data-id]').forEach(b => b.onclick = async () => {
      const rr = await postJSON('/api/history/restore', { business: state.biz, record_id: b.dataset.id });
      state.vars.forEach(v => { if (rr.values[v.name] !== undefined) v.value = rr.values[v.name]; });
      renderVars(); updateFilenamePreview(); closeModal('historyModal');
      toast(Object.keys(rr.numbers || {}).length ? '已载入历史（原编号已锁定）' : '已载入历史');
    });
  }
  openModal('historyModal');
};

/* ============ 自动编号提示 ============ */
function updateAutoNumInfo() {
  const fields = Object.keys(state.autoNumbers || {});
  const el = $('autoNumInfo');
  if (fields.length) {
    el.textContent = '自动编号：' + fields.map(f => `${f}→${state.autoNumbers[f] || '起始'}`).join('，');
    el.setAttribute('data-tip', '自动编号下一个号：\n' + fields.map(f => `${f} → ${state.autoNumbers[f] || '（起始号）'}`).join('\n')
      + '\n生成一份文档自动加一；可在 设置 → 日期与编号 里调整起始号');
  } else {
    el.textContent = '';
    el.removeAttribute('data-tip');
  }
}

/* ============ 单人生成 ============ */
$('btnGenerateSingle').onclick = async () => {
  if (!state.biz) { toast('请先选择业务'); return; }
  if (!state.templates.length) { toast('请先上传模板'); return; }
  const values = collectValues();
  // 生成前检查
  try {
    const pf = await postJSON('/api/preflight', { business: state.biz, values });
    let msg = '';
    if (pf.empty_count) {
      const e = pf.empty || {};
      msg += `以下 ${pf.empty_count} 个变量还没填：${(e.visible || []).join('、')}${e.needs_detail_button ? ' 等' : ''}\n`;
    }
    if (pf.issues && pf.issues.length) {
      msg += `校验提醒：\n` + pf.issues.map(i => `· ${i.variable}=${i.value}：${i.message}`).join('\n') + '\n';
    }
    if (msg) {
      msg += '\n留空也能生成：没填的变量在生成的文档里会直接变成空白。\n确定现在生成吗？';
      if (!(await askConfirm('生成前检查', msg))) return;
    }
  } catch (e) { /* 检查失败不阻断 */ }

  const btn = $('btnGenerateSingle');
  btn.disabled = true; btn.textContent = '正在生成…';
  try {
    const payload = {
      business: state.biz, values,
      name_template: $('nameTemplate').value.trim(),
      output_mode: $('outputMode').value || '',
      highlight: $('highlight').value || null,
      shrink_font: $('shrinkFont').checked,
      auto_open: state.settings.open_folder_after_generate !== false,
    };
    const r = await postJSON('/api/generate/single', payload);
    showResult(r);
    loadTemplateIndex();  // 刷新“最近使用”
    if (state.settings.clear_after_generate) {
      state.vars.forEach(v => { if (v.editable) v.value = ''; });
      renderVars();
    }
    updateAutoNumInfoRefresh();
    if (state.settings.open_folder_after_generate === false) toast('已生成');
  } catch (e) { toast('生成失败：' + e.message, 4000); }
  finally { btn.disabled = false; btn.textContent = '生成文档'; }
};

async function updateAutoNumInfoRefresh() {
  try {
    const r = await api('/api/number/state?business=' + encodeURIComponent(state.biz));
    state.autoNumbers = {};
    (r.fields || []).forEach(f => { state.autoNumbers[f.field] = f.next; });
    updateAutoNumInfo();
  } catch (e) { /* ignore */ }
}

/* ============ 结果面板 ============ */
$('btnCloseResult').onclick = () => $('resultPanel').hidden = true;
function showResult(r) {
  $('resultPanel').hidden = false;
  const okCount = (r.items || []).filter(i => i.kind === 'ok').length;
  const failCount = (r.items || []).filter(i => i.kind !== 'ok').length;
  $('resultTitle').textContent = `生成结果：成功 ${okCount}，失败 ${failCount}`;
  let html = '';
  if (r.output_dir) html += `<div class="muted">输出目录：${esc(r.output_dir)}</div>`;
  const remote = !!(shareState && shareState.share_mode && shareState.is_local === false);
  (r.items || []).forEach((i, idx) => {
    const canDl = i.kind === 'ok' && i.path;
    html += `<div class="result-line ${i.kind === 'ok' ? 'ok' : 'err'}">
      <span>${i.kind === 'ok' ? '✓' : '✗'} ${esc(i.name)}</span>
      <span class="muted">${esc(i.error || i.path || '')}</span>
      ${canDl ? `<button class="btn small ghost" data-rowdl="${idx}" data-tip="只下载这一个文件">下载</button>` : ''}</div>`;
  });
  if (r.ledger_error) html += `<div class="result-line err"><span>移交清单</span><span>${esc(r.ledger_error)}</span></div>`;
  if (r.open_note) html += `<div class="muted">${esc(r.open_note)}</div>`;
  const actions = [];
  const okPaths = (r.items || []).filter(i => i.kind === 'ok' && i.path).map(i => i.path);
  if (okPaths.length) {
    actions.push(`<button class="btn small primary" data-dlzip="1" data-tip="把本次生成的全部文件打成一个压缩包下载">下载全部（${okPaths.length} 个）</button>`);
  }
  if (!remote && r.output_dir) {
    actions.push(`<button class="btn small" data-open="${esc(r.output_dir)}" data-tip="在本机打开输出文件夹，直接看到生成的文件">打开输出目录</button>`);
  }
  if (!remote && okPaths.length) {
    actions.push(`<button class="btn small" data-ofiles="1" data-tip="在本机用默认程序（Word/WPS）打开这些生成的文件">打开生成的文件（${okPaths.length}）</button>`);
    actions.push(`<button class="btn small" data-print="1" data-tip="把这些文件发送到本机打印机（份数在 设置 里改）">打印（${okPaths.length} 个）</button>`);
  }
  if (r.ledger) actions.push(`<button class="btn small" data-dl="${esc(r.ledger)}" data-tip="下载本次生成的移交台账（Excel）">下载台账</button>`);
  if (remote) {
    actions.push(`<div class="muted" style="font-size:12px;width:100%">打开与打印只在主机上执行，这里用【下载】拿到文件即可。</div>`);
  }
  html += `<div class="result-actions">${actions.join('')}</div>`;
  $('resultBody').innerHTML = html;
  $('resultBody').querySelectorAll('[data-open]').forEach(b => b.onclick = () => openFolder(b.dataset.open));
  $('resultBody').querySelectorAll('[data-dl]').forEach(b => b.onclick = () => downloadPath(b.dataset.dl));
  $('resultBody').querySelectorAll('[data-rowdl]').forEach(b => b.onclick = () => {
    const item = (r.items || [])[parseInt(b.dataset.rowdl, 10)];
    if (item && item.path) downloadPath(item.path);
  });
  const zipBtn = $('resultBody').querySelector('[data-dlzip]');
  if (zipBtn) zipBtn.onclick = async () => {
    zipBtn.disabled = true;
    try {
      const rr = await postJSON('/api/download/bundle', { files: okPaths });
      if (rr.path) downloadPath(rr.path);
      else toast(rr.error || '打包失败', 4000);
    } catch (e) { toast('打包失败：' + e.message, 4000); }
    finally { zipBtn.disabled = false; }
  };
  const ofiles = $('resultBody').querySelector('[data-ofiles]');
  if (ofiles) ofiles.onclick = async () => {
    try {
      const rr = await postJSON('/api/open-files', { files: okPaths });
      toast(rr.opened ? `已打开 ${rr.opened} 个文件` + (rr.failed ? `，${rr.failed} 个失败` : '') : (rr.error || '未能打开文件'));
    } catch (e) { toast('打开失败：' + e.message, 4000); }
  };
  const pbtn = $('resultBody').querySelector('[data-print]');
  if (pbtn) pbtn.onclick = async () => {
    const copies = Math.max(1, parseInt(state.settings.print_copies || 1, 10) || 1);
    const extra = state.settings.printer_name ? `（打印机：${state.settings.printer_name}）` : '（系统默认打印机）';
    if (!(await askConfirm('打印文档', `将 ${okPaths.length} 个文件各打印 ${copies} 份${extra}，确定？`))) return;
    pbtn.disabled = true;
    try {
      const rr = await postJSON('/api/print', {
        files: okPaths, copies,
        printer: state.settings.printer_name || '',
      });
      if (rr.error) toast(rr.error, 4000);
      else toast(`已发送打印 ${rr.printed} 个` + (rr.failed ? `，${rr.failed} 个失败` : ''));
    } catch (e) { toast('打印失败：' + e.message, 4000); }
    finally { pbtn.disabled = false; }
  };
}
async function openFolder(path) {
  try { await postJSON('/api/open-folder', { path }); toast('已尝试打开文件夹'); }
  catch (e) { toast('无法打开：' + e.message); }
}
function downloadPath(path) {
  // 下载走浏览器跳转，带不上自定义 header，token 放 query（服务端两种都认）
  const t = getToken();
  window.location = '/api/download?path=' + encodeURIComponent(path)
    + (t ? '&token=' + encodeURIComponent(t) : '');
}

/* ============ 模式切换 ============ */
document.querySelectorAll('.mode-tab').forEach(b => b.onclick = () => {
  document.querySelectorAll('.mode-tab').forEach(x => x.classList.toggle('active', x === b));
  const m = b.dataset.mode;
  $('paneSingle').classList.toggle('active', m === 'single');
  $('paneBatch').classList.toggle('active', m === 'batch');
  if (m === 'batch') loadRoster();
});

/* ============ 批量名单 ============ */
async function loadRoster() {
  if (!state.biz) return;
  try {
    const r = await api('/api/roster/state?business=' + encodeURIComponent(state.biz));
    state.roster = {
      batches: r.batches || [], active: r.active_batch || null,
      columns: r.columns || [], key_field: r.key_field || '姓名',
      rows: r.rows || [], filter: $('batchFilter').value || 'all',
      duplicates: r.duplicates || {}, trash_count: r.trash_count || 0,
    };
    if (r.load_error) toast('名单读取失败：' + r.load_error, 4000);
    renderBatches();
    renderRoster();
  } catch (e) { /* 业务可能没有名单 */ }
}

function renderBatches() {
  const sel = $('batchSelect');
  const list = state.roster.batches || [];
  sel.innerHTML = list.map(b => `<option value="${esc(b.id)}">${esc(b.name)}</option>`).join('')
    || '<option value="">（无批次）</option>';
  if (state.roster.active) sel.value = state.roster.active.id;
}
$('batchSelect').onchange = async () => {
  await postJSON('/api/roster/batch/activate', { business: state.biz, batch_id: $('batchSelect').value });
  await loadRoster();
};

function filteredRows() {
  const f = state.roster.filter;
  return state.roster.rows.map((r, i) => ({ r, i })).filter(({ r }) => {
    if (f === 'generated') return r.status === 'generated';
    if (f === 'pending') return r.status !== 'generated';
    return true;
  });
}

function renderRoster() {
  const head = $('rosterHead'), body = $('rosterBody');
  const cols = state.roster.columns || [];
  $('rosterCount').textContent = `（共 ${state.roster.rows.length} 行）`;
  if (!cols.length) {
    head.innerHTML = ''; body.innerHTML = '<tr><td class="empty">还没有名单，点「导入 Excel/CSV」或「添加空行」</td></tr>';
    return;
  }
  const rows = filteredRows();
  const allSelected = rows.length > 0 && rows.every(({ i }) => state.selected.has(i));
  head.innerHTML = '<tr><th class="c-check"><input type="checkbox" id="checkAll" ' + (allSelected ? 'checked' : '') + '></th>' +
    cols.map(c => `<th>${esc(c)}${c === state.roster.key_field ? ' <span class="muted">主键</span>' : ''}</th>`).join('') +
    '<th class="c-status">状态</th><th>操作</th></tr>';
  body.innerHTML = rows.map(({ r, i }) => {
    const cells = cols.map(c =>
      `<td><input data-r="${i}" data-c="${esc(c)}" value="${esc(r[c] || '')}"></td>`).join('');
    const status = r.status === 'generated' ? '<span class="rstat generated">已生成</span>' : '<span class="rstat">待生成</span>';
    return `<tr class="${r.status === 'generated' ? 'status-generated' : ''}">
      <td class="c-check"><input type="checkbox" data-sel="${i}" ${state.selected.has(i) ? 'checked' : ''}></td>
      ${cells}<td class="c-status">${status}</td>
      <td><button class="btn small" data-dup="${i}" data-tip="以这一行的资料为模板，复制出新的一行">复制</button>
      <button class="btn small danger-ghost" data-del="${i}" data-tip="删除这一行（会放进回收站，可以恢复）">×</button></td></tr>`;
  }).join('') || '<tr><td class="empty" colspan="99">当前筛选下没有数据</td></tr>';

  head.querySelector('#checkAll').onclick = (e) => {
    const on = e.target.checked;
    rows.forEach(({ i }) => on ? state.selected.add(i) : state.selected.delete(i));
    renderRoster();
  };
  body.querySelectorAll('input[data-c]').forEach(inp => {
    inp.oninput = () => {
      state.roster.rows[+inp.dataset.r][inp.dataset.c] = inp.value;
      debounceSaveRoster();
    };
  });
  body.querySelectorAll('[data-sel]').forEach(cb => cb.onchange = () => {
    const i = +cb.dataset.sel;
    cb.checked ? state.selected.add(i) : state.selected.delete(i);
  });
  body.querySelectorAll('[data-dup]').forEach(b => b.onclick = async () => {
    const r = await postJSON('/api/roster/duplicate-row', { business: state.biz, index: +b.dataset.dup });
    state.roster.rows = r.rows || []; renderRoster(); toast('已复制一行');
  });
  body.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
    if (!(await askConfirm('删除行', '删除这一行？（可在回收站恢复）'))) return;
    const r = await postJSON('/api/roster/delete-rows', { business: state.biz, indices: [+b.dataset.del] });
    state.roster.rows = r.rows || []; state.selected.clear(); renderRoster();
  });
}

let rosterTimer = null;
function debounceSaveRoster() {
  clearTimeout(rosterTimer);
  rosterTimer = setTimeout(saveRosterRows, 700);
}
async function saveRosterRows() {
  if (!state.biz) return;
  try {
    await postJSON('/api/roster/save-rows', {
      business: state.biz, columns: state.roster.columns, key_field: state.roster.key_field,
      rows: state.roster.rows,
    });
  } catch (e) { toast('保存名单失败：' + e.message); }
}

$('batchFilter').onchange = () => { state.roster.filter = $('batchFilter').value; renderRoster(); };

$('btnNewBatch').onclick = async () => {
  const name = await askText('新批次名称', '新名单');
  if (!name || !state.biz) return;
  await postJSON('/api/roster/batch/create', { business: state.biz, name });
  await loadRoster(); toast('已新建批次');
};
$('btnRenameBatch').onclick = async () => {
  if (!state.roster.active) return;
  const name = await askText('重命名批次', state.roster.active.name);
  if (!name) return;
  await postJSON('/api/roster/batch/rename', { business: state.biz, batch_id: state.roster.active.id, name });
  await loadRoster();
};
$('btnDeleteBatch').onclick = async () => {
  if (!state.roster.active) return;
  if (!(await askConfirm('删除批次', '删除当前批次？'))) return;
  await postJSON('/api/roster/batch/delete', { business: state.biz, batch_id: state.roster.active.id });
  await loadRoster();
};

$('btnAddRow').onclick = async () => {
  if (!state.biz) { toast('请先选择业务'); return; }
  const r = await postJSON('/api/roster/add-row', { business: state.biz });
  state.roster.rows = r.rows || []; renderRoster();
};
$('btnImportRoster').onclick = () => $('rosterInput').click();
$('rosterInput').onchange = async () => {
  const f = $('rosterInput').files[0]; $('rosterInput').value = '';
  if (!f || !state.biz) return;
  toast('正在导入…');
  try {
    const r = await postJSON('/api/roster/import', { business: state.biz, filename: f.name, content_b64: await fileToB64(f) });
    state.roster.rows = r.rows || []; state.roster.columns = r.columns || [];
    renderRoster(); $('batchFilter').value = state.roster.filter;
    toast(r.summary || `导入完成：新增 ${r.added}，更新 ${r.updated}`, 4000);
    if (r.warnings && r.warnings.length) console.warn(r.warnings);
  } catch (e) { toast('导入失败：' + e.message); }
};

/* 粘贴导入名单（多人） */
$('btnPasteRoster').onclick = () => {
  if (!state.biz) { toast('请先选择业务'); return; }
  $('rosterPasteText').value = '';
  $('rosterPasteHint').textContent = '';
  openModal('pasteRosterModal');
  setTimeout(() => $('rosterPasteText').focus(), 60);
};
async function parseRosterPaste() {
  const text = $('rosterPasteText').value.trim();
  if (!text) { toast('请先粘贴内容'); return []; }
  const r = await postJSON('/api/parse', { text, business: state.biz, multi: true });
  const blocks = r.results || [];
  const rows = blocks.map(b => {
    const o = {};
    (b.fields || []).forEach(f => { const k = f.field || f.label; if (k) o[k] = f.value; });
    return o;
  }).filter(o => Object.keys(o).length);
  const key = (state.roster && state.roster.key_field) || '姓名';
  const missing = rows.filter(o => !String(o[key] || '').trim()).length;
  $('rosterPasteHint').textContent = rows.length
    ? `识别到 ${rows.length} 人：` + rows.map(o => o[key] || o['客户名'] || Object.values(o)[0] || '（未识别）').join('、')
      + (missing ? `；其中 ${missing} 人缺少「${key}」，无法作为主键加入` : '')
    : '没有识别到可加入的数据，请检查格式';
  return rows;
}
$('btnRosterPasteParse').onclick = async () => {
  try { await parseRosterPaste(); } catch (e) { toast(e.message, 4000); }
};
$('btnRosterPasteImport').onclick = async () => {
  const btn = $('btnRosterPasteImport');
  btn.disabled = true; btn.textContent = '正在加入…';
  try {
    const rows = await parseRosterPaste();
    if (!rows.length) return;
    const r = await postJSON('/api/roster/add-rows', { business: state.biz, rows });
    state.roster.rows = r.rows || []; state.roster.columns = r.columns || [];
    renderRoster(); closeModal('pasteRosterModal');
    if (!(r.added + r.updated) && r.no_key) {
      toast(`有 ${r.no_key} 行缺少「${state.roster.key_field || '姓名'}」，未加入名单；请补全姓名或手动添加`, 5000);
    } else {
      toast(r.summary || `已加入：新增 ${r.added}，补全 ${r.updated}`, 4000);
    }
  } catch (e) { toast('加入失败：' + e.message, 4000); }
  finally { btn.disabled = false; btn.textContent = '识别并加入名单'; }
};

$('btnBulkSet').onclick = () => {
  const sel = $('bulkColumn');
  sel.innerHTML = state.roster.columns.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
  $('bulkValue').value = '';
  openModal('bulkModal');
};
$('btnDoBulk').onclick = async () => {
  const body = {
    business: state.biz, column: $('bulkColumn').value, value: $('bulkValue').value,
    scope: $('bulkScope').value, indices: [...state.selected], skip_generated: $('bulkSkipGen').checked,
  };
  try {
    const r = await postJSON('/api/roster/bulk-set', body);
    state.roster.rows = r.rows || []; renderRoster(); closeModal('bulkModal');
    toast(`已设置 ${r.affected} 行`);
  } catch (e) { toast(e.message); }
};

$('btnExport').onclick = async () => {
  try {
    await saveRosterRows();
    const r = await postJSON('/api/roster/export', { business: state.biz, format: 'xlsx' });
    downloadPath(r.path); toast('正在下载名单');
  } catch (e) { toast(e.message); }
};

$('btnTrash').onclick = async () => {
  const r = await api('/api/roster/trash?business=' + encodeURIComponent(state.biz));
  const list = $('trashList');
  const items = r.trash || [];
  list.innerHTML = items.length ? items.map(it => {
    const nm = it.values['姓名'] || it.values['客户名'] || '（无姓名）';
    return `<div class="hist-item"><div><div class="hi-main">${esc(nm)}</div>
      <div class="hi-sub">${esc(it.deleted_at || '')}</div></div>
      <button class="btn small primary" data-restore="${it.index}">恢复</button></div>`;
  }).join('') : '<div class="empty">回收站是空的</div>';
  list.querySelectorAll('[data-restore]').forEach(b => b.onclick = async () => {
    const rr = await postJSON('/api/roster/restore-trash', { business: state.biz, index: +b.dataset.restore });
    state.roster.rows = rr.rows || []; renderRoster(); closeModal('trashModal'); toast('已恢复');
  });
  openModal('trashModal');
};

$('btnGenSelected').onclick = () => generateBatch('selected');
$('btnGenPending').onclick = () => generateBatch('pending');
async function generateBatch(scope) {
  if (!state.biz) return;
  if (!state.roster.rows.length) { toast('名单为空'); return; }
  await saveRosterRows();
  if (scope === 'selected' && !state.selected.size) { toast('请先勾选要生成的行'); return; }
  if (!(await askConfirm('批量生成', scope === 'selected' ? `生成选中的 ${state.selected.size} 行？` : '生成所有未生成的行？'))) return;
  const btn = scope === 'selected' ? $('btnGenSelected') : $('btnGenPending');
  const old = btn.textContent; btn.disabled = true; btn.textContent = '生成中…';
  try {
    const r = await postJSON('/api/generate/batch', {
      business: state.biz, scope,
      indices: [...state.selected],
      name_template: $('batchNameTpl').value.trim(),
      output_mode: $('outputMode').value || '',
      highlight: $('highlight').value || null,
      shrink_font: $('batchShrink').checked,
      auto_open: state.settings.open_folder_after_generate !== false,
    });
    state.roster.rows = r.rows || state.roster.rows;
    [state.autoNumbers] = [state.autoNumbers];
    renderRoster(); showResult(r); updateAutoNumInfoRefresh();
    loadTemplateIndex();  // 刷新“最近使用”
  } catch (e) { toast('生成失败：' + e.message, 4000); }
  finally { btn.disabled = false; btn.textContent = old; }
}

/* ============ 设置 ============ */
async function openSettings(tab) {
  const r = await api('/api/settings');
  state.settings = r.settings || {};
  const s = state.settings;
  $('setTheme').value = s.theme || 'ink';
  $('setRename').value = s.rename_strategy || 'append_seq';
  $('setOpenFolder').checked = s.open_folder_after_generate !== false;
  $('setClearAfter').checked = !!s.clear_after_generate;
  $('setOpenFiles').checked = !!s.open_generated_files;
  $('setOpenFilesMode').value = s.open_files_mode || 'all';
  $('setAutoPrint').checked = !!s.auto_print_after_open;
  $('setPrintCopies').value = s.print_copies || 1;
  $('setPrinterName').value = s.printer_name || '';
  $('setHighlight').checked = !!s.highlight_filled;
  $('setValidation').checked = s.validation_enabled !== false;
  $('setBuiltin').checked = s.validation_builtin_enabled !== false;
  $('setShrink').checked = s.shrink_overflow_font !== false;
  $('setDateFormat').value = s.date_format || 'YYYY年M月D日';
  $('setNumberMode').value = s.number_manual_mode || 'once';
  renderAutoNumEditor(s.auto_number_fields || {});
  await loadShareIntoForm();
  openModal('settingsModal');
  if (tab) switchSettingsTab(tab);
}
$('btnSettings').onclick = () => openSettings();
document.querySelectorAll('.stab').forEach(b => b.onclick = () => {
  document.querySelectorAll('.stab').forEach(x => x.classList.toggle('active', x === b));
  document.querySelectorAll('.stab-pane').forEach(p => p.classList.toggle('active', p.id === 'stab-' + b.dataset.stab));
});
function renderAutoNumEditor(cfg) {
  const box = $('autoNumRows');
  box.innerHTML = '';
  Object.entries(cfg).forEach(([field, seed]) => addAutoNumRow(field, seed));
}
function addAutoNumRow(field = '', seed = '') {
  const row = document.createElement('div');
  row.className = 'auto-num-row';
  row.innerHTML = `<input placeholder="变量名（如 档案号）" value="${esc(field)}">
    <input placeholder="起始号（如 XJH2026000001）" value="${esc(seed)}">
    <button title="删除">×</button>`;
  row.querySelector('button').onclick = () => row.remove();
  $('autoNumRows').appendChild(row);
}
$('btnAddAutoNum').onclick = () => addAutoNumRow();

$('btnSaveSettings').onclick = async () => {
  const cfg = {};
  $('autoNumRows').querySelectorAll('.auto-num-row').forEach(r => {
    const [f, s] = r.querySelectorAll('input');
    if (f.value.trim()) cfg[f.value.trim()] = s.value.trim();
  });
  const updates = {
    theme: $('setTheme').value,
    rename_strategy: $('setRename').value,
    open_folder_after_generate: $('setOpenFolder').checked,
    clear_after_generate: $('setClearAfter').checked,
    open_generated_files: $('setOpenFiles').checked,
    open_files_mode: $('setOpenFilesMode').value,
    auto_print_after_open: $('setAutoPrint').checked,
    print_copies: Math.max(1, parseInt($('setPrintCopies').value, 10) || 1),
    printer_name: $('setPrinterName').value.trim(),
    highlight_filled: $('setHighlight').checked,
    validation_enabled: $('setValidation').checked,
    validation_builtin_enabled: $('setBuiltin').checked,
    shrink_overflow_font: $('setShrink').checked,
    date_format: $('setDateFormat').value,
    number_manual_mode: $('setNumberMode').value,
    auto_number_fields: cfg,
  };
  try {
    await postJSON('/api/settings', { settings: updates });
    state.settings = { ...state.settings, ...updates };
    applyTheme(updates.theme);

    // 共享设置单独存：开关共享 / 改端口由服务热切换监听（立即生效，无需重启）
    const shareBody = {
      share_mode: $('setShareMode').checked,
      port: parseInt($('setSharePort').value, 10) || 8765,
      whitelist: $('setWhitelist').value,
      allow_remote_host_actions: $('setRemoteHostActions').checked,
    };
    if ($('setClearPassword').checked) shareBody.password = '';
    else if ($('setSharePassword').value.trim()) shareBody.password = $('setSharePassword').value.trim();
    let shareOk = true, shareErr = '', newPort = Number(location.port) || 80;
    try {
      const sr = await postJSON('/api/share/config', shareBody);
      if (sr.state) {
        shareState = sr.state;
        renderAddressBar(sr.state);
        newPort = sr.state.port || newPort;
      }
      if (sr.applied === false) {
        shareOk = false;
        shareErr = sr.bind_error || '共享设置未能生效';
      }
    } catch (e) {
      shareOk = false; shareErr = e.message;
    }

    closeModal('settingsModal');
    if (shareOk) toast('设置已保存，内网共享改动已立即生效', 2600);
    else toast('设置已保存，但共享设置未生效：' + shareErr, 5200);
    // 端口改了：当前页面还挂在旧端口上，稍等片刻跳到新端口
    if (shareOk && String(newPort) !== String(Number(location.port) || 80)) {
      const target = location.protocol + '//' + location.hostname + ':' + newPort + '/';
      toast('端口已改为 ' + newPort + '，即将跳转到新地址…', 1500);
      setTimeout(() => { location.href = target; }, 450);
    }
    loadVariables(); updateAutoNumInfoRefresh();
  } catch (e) { toast(e.message); }
};

/* 配置备份/恢复 */
$('btnBackup').onclick = async () => {
  try {
    const r = await postJSON('/api/config/backup', { include_history: $('backupHistory').checked });
    downloadPath(r.path); toast('正在下载配置包');
  } catch (e) { toast(e.message); }
};
$('restoreInput').onchange = async () => {
  const f = $('restoreInput').files[0]; $('restoreInput').value = '';
  if (!f) return;
  if (!(await askConfirm('导入配置', '导入配置包会覆盖当前设置与规则，确定？'))) return;
  try {
    await postJSON('/api/config/restore', { filename: f.name, content_b64: await fileToB64(f) });
    toast('配置已恢复，正在刷新');
    setTimeout(() => location.reload(), 800);
  } catch (e) { toast(e.message); }
};
$('btnClearHistory').onclick = async () => {
  if (!(await askConfirm('清空历史', '清空当前业务的全部历史数据？'))) return;
  await postJSON('/api/history/clear', { business: state.biz });
  toast('已清空历史');
};

/* ============ 老模板转换 ============ */
$('btnLegacy').onclick = async () => {
  try {
    const h = await api('/api/health');
    const b = h.backends || {};
    $('backendInfo').textContent = (b.word || b.excel)
      ? `本机转换组件：文字 ${b.word || '无'} / 表格 ${b.excel || '无'}`
      : '本机未检测到 WPS/Office，老格式转换不可用（可先另存为 .docx/.xlsx）';
  } catch (e) { /* ignore */ }
  openModal('legacyModal');
};
$('legacyDrop').onclick = () => $('legacyInput').click();
$('legacyDrop').addEventListener('dragover', e => { e.preventDefault(); $('legacyDrop').classList.add('drag'); });
$('legacyDrop').addEventListener('dragleave', () => $('legacyDrop').classList.remove('drag'));
$('legacyDrop').addEventListener('drop', e => { e.preventDefault(); $('legacyDrop').classList.remove('drag'); doLegacy(e.dataTransfer.files); });
$('legacyInput').onchange = () => { const f = Array.from($('legacyInput').files); $('legacyInput').value = ''; doLegacy(f); };
async function doLegacy(files) {
  if (!files.length) return;
  const payload = { business: state.biz || '转换结果', files: [] };
  for (const f of files) payload.files.push({ filename: f.name, content_b64: await fileToB64(f) });
  $('legacyResult').textContent = '转换中…';
  try {
    const r = await postJSON('/api/legacy/convert', payload);
    $('legacyResult').innerHTML = (r.outcomes || []).map(o =>
      `<div class="${o.ok ? 'ok' : 'err'}">${o.ok ? '✓' : '✗'} ${esc(o.source)}${o.ok ? ' → ' + esc(o.target) : ' — ' + esc(o.message)}</div>`
    ).join('') || '<div class="muted">没有结果</div>';
    if ((r.outcomes || []).some(o => o.ok)) {
      await loadBusinesses(); await loadTemplateIndex();
      toast('转换完成，结果在「_已转换」业务下');
    }
  } catch (e) { $('legacyResult').textContent = e.message; }
}

/* ============ 主题切换按钮 ============ */
const THEMES = ['ink', 'light', 'dark', 'sepia'];
$('btnTheme').onclick = async () => {
  const cur = document.documentElement.getAttribute('data-theme') || 'ink';
  const next = THEMES[(THEMES.indexOf(cur) + 1) % THEMES.length];
  applyTheme(next);
  try { await postJSON('/api/settings', { settings: { theme: next } }); state.settings.theme = next; } catch (e) { }
  toast('主题：' + ({ ink: '墨青', light: '明亮', dark: '深空', sepia: '护眼' }[next]));
};

/* ============ 启动 ============ */
init();
