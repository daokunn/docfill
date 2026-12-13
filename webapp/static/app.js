/* DocFill 本地网页版 · 前端逻辑 */
'use strict';

const API = '';
let SESSION = '';
let TEMPLATES = [];   // [{file, variables:[{name,optional}]}]
let ROWS = [];        // [ {col: value} ]
let HEADERS = [];     // 列名
let PARSED = null;    // 最近一次智能解析结果

const $ = (id) => document.getElementById(id);

function toast(msg, ms = 2600) {
  const t = $('toast');
  t.textContent = msg; t.hidden = false;
  clearTimeout(t._timer);
  t._timer = setTimeout(() => { t.hidden = true; }, ms);
}

async function api(path, opts = {}) {
  try {
    const res = await fetch(API + path, opts);
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      const data = await res.json();
      if (!res.ok && data.error) throw new Error(data.error);
      return data;
    }
    return res;
  } catch (e) {
    if (e.message && !e.message.includes('Failed to fetch')) throw e;
    throw new Error('无法连接本地服务，请确认启动程序仍在运行');
  }
}

/* 文件转 base64（去掉 data URL 前缀），后端统一走 JSON，零 multipart 依赖 */
function fileToB64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload  = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = () => reject(new Error('读取文件失败：' + file.name));
    reader.readAsDataURL(file);
  });
}
function postJSON(path, payload) {
  return api(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  });
}

/* ---------- 步骤导航 ---------- */
function gotoStep(n) {
  document.querySelectorAll('.step').forEach(s =>
    s.classList.toggle('active', +s.dataset.step === n));
  document.querySelectorAll('.panel').forEach(p =>
    p.classList.toggle('active', +p.id.replace('panel', '') === n));
}
document.querySelectorAll('.step').forEach(b =>
  b.addEventListener('click', () => gotoStep(+b.dataset.step)));

/* ---------- 会话初始化 ---------- */
async function init() {
  try {
    const h = await api('/api/health');
    const st = $('backendStatus');
    st.textContent = '● 服务已连接 v' + h.version;
    st.className = 'backend-status on';
    const s = await api('/api/session', { method: 'POST' });
    SESSION = s.session_id;
    $('backendInfo').textContent = h.backends.word || h.backends.excel
      ? `本机转换组件：文字 ${h.backends.word || '无'} / 表格 ${h.backends.excel || '无'}`
      : '本机未检测到 WPS/Office，老格式转换不可用（新格式不受影响）';
  } catch (e) {
    const st = $('backendStatus');
    st.textContent = '● ' + e.message;
    st.className = 'backend-status off';
  }
}

/* ---------- 步骤1：模板上传 ---------- */
function setupDrop(zoneId, inputId, handler) {
  const zone = $(zoneId), input = $(inputId);
  zone.addEventListener('click', () => input.click());
  input.addEventListener('change', () => { handler(input.files); input.value = ''; });
  zone.addEventListener('dragover', e => { e.preventDefault(); zone.classList.add('drag'); });
  zone.addEventListener('dragleave', () => zone.classList.remove('drag'));
  zone.addEventListener('drop', e => {
    e.preventDefault(); zone.classList.remove('drag'); handler(e.dataTransfer.files);
  });
}

async function handleTemplates(files) {
  if (!files.length) return;
  if (!SESSION) { const s = await api('/api/session', { method: 'POST' }); SESSION = s.session_id; }
  toast('正在识别模板变量…');
  try {
    for (const f of files) {
      const r = await postJSON('/api/template/add', {
        session_id: SESSION, filename: f.name, content_b64: await fileToB64(f)
      });
      TEMPLATES.push({ file: r.file, variables: r.variables });
    }
    renderTemplates();
    toast(`已添加 ${files.length} 个模板`);
  } catch (e) { toast(e.message); }
}

function renderTemplates() {
  const box = $('tplList');
  box.innerHTML = '';
  TEMPLATES.forEach((t, i) => {
    const div = document.createElement('div');
    div.className = 'file-item';
    const names = t.variables.map(v => v.name).join('、') || '（无变量）';
    div.innerHTML = `<span class="badge">${i + 1}</span>
      <span class="fname">${esc(t.file)}</span>
      <span class="fvars">${esc(names)}</span>
      <button class="btn" title="移除">×</button>`;
    div.querySelector('button').onclick = () => { TEMPLATES.splice(i, 1); renderTemplates(); };
    box.appendChild(div);
  });
  renderVarSummary();
  updateNameField();
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

/* ---------- 步骤2：数据 ---------- */
$('btnParse').onclick = async () => {
  const text = $('pasteText').value.trim();
  if (!text) { toast('请先粘贴文本'); return; }
  toast('正在识别…');
  try {
    PARSED = await api('/api/parse', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text, business: $('businessName').value.trim() })
    });
    const box = $('parseResult');
    const fields = PARSED.fields || [];
    box.innerHTML = fields.length
      ? fields.map(f => `<span class="pill"><b>${esc(f.label)}</b>${esc(f.value)}</span>`).join('')
      : '<span class="muted">没有识别到字段，可以手动在表格里填写</span>';
    if (PARSED.rule_errors && PARSED.rule_errors.length)
      box.innerHTML += `<div class="muted">规则提示：${esc(PARSED.rule_errors.join('；'))}</div>`;
    $('btnAddParsed').disabled = fields.length === 0;
  } catch (e) { toast(e.message); }
};

$('btnAddParsed').onclick = () => {
  if (!PARSED) return;
  const row = {};
  (PARSED.fields || []).forEach(f => { row[f.field] = f.value; });
  addRows([row]);
  PARSED = null;
  $('btnAddParsed').disabled = true;
  $('pasteText').value = '';
  $('parseResult').innerHTML = '';
  toast('已加入表格');
};

async function handleDataFile(files) {
  if (!files.length) return;
  if (!SESSION) { const s = await api('/api/session', { method: 'POST' }); SESSION = s.session_id; }
  const f = files[0];
  toast('正在读取表格…');
  try {
    const r = await postJSON('/api/table/import', {
      session_id: SESSION, filename: f.name, content_b64: await fileToB64(f)
    });
    HEADERS = r.header.slice();
    addRows(r.rows.map(rowArr => {
      const o = {}; HEADERS.forEach((h, i) => o[h] = rowArr[i] ?? ''); return o;
    }));
    $('importInfo').innerHTML = `已导入 <b>${r.rows.length}</b> 行 · ${esc(r.kind)}` +
      (r.warnings && r.warnings.length ? `<div class="muted">${esc(r.warnings.join('；'))}</div>` : '');
    toast(`导入 ${r.rows.length} 行`);
  } catch (e) { toast(e.message); }
}

function addRows(rows) {
  rows.forEach(r => ROWS.push(r));
  // 收集所有列名
  rows.forEach(r => Object.keys(r).forEach(k => { if (!HEADERS.includes(k)) HEADERS.push(k); }));
  renderTable();
  updateNameField();
  updateFilenamePreview();
}

function renderTable() {
  const table = $('dataTable');
  table.querySelector('thead').innerHTML = '<tr>' +
    HEADERS.map((h, i) => `<th>${esc(h)}<button class="link" data-col="${i}" title="删除列">×</button></th>`).join('') +
    '<th></th></tr>';
  table.querySelectorAll('thead .link').forEach(b => b.onclick = () => {
    const col = HEADERS[+b.dataset.col];
    HEADERS = HEADERS.filter(h => h !== col);
    ROWS.forEach(r => delete r[col]);
    renderTable(); updateNameField();
  });
  const tbody = table.querySelector('tbody');
  tbody.innerHTML = ROWS.map((r, ri) => '<tr>' +
    HEADERS.map(h => `<td><input value="${esc(r[h] ?? '')}" data-r="${ri}" data-c="${esc(h)}"></td>`).join('') +
    `<td><button class="link" data-del="${ri}">×</button></td></tr>`).join('');
  tbody.querySelectorAll('input').forEach(inp => inp.oninput = () => {
    ROWS[+inp.dataset.r][inp.dataset.c] = inp.value;
    updateFilenamePreview();
  });
  tbody.querySelectorAll('[data-del]').forEach(b => b.onclick = () => {
    ROWS.splice(+b.dataset.del, 1); renderTable(); updateFilenamePreview();
  });
  $('rowCount').textContent = `共 ${ROWS.length} 行`;
}

$('btnAddRow').onclick = () => { addRows([{}]); };
$('btnClearRows').onclick = () => {
  ROWS = []; HEADERS = []; renderTable(); updateNameField(); updateFilenamePreview();
};

/* ---------- 步骤3：设置 ---------- */
function renderVarSummary() {
  const box = $('varSummary');
  const all = [];
  TEMPLATES.forEach(t => t.variables.forEach(v => {
    if (!all.find(x => x.name === v.name)) all.push(v);
  }));
  box.innerHTML = all.length
    ? all.map(v => `<span class="var-chip ${v.optional ? 'optional' : ''}">${esc(v.name)}${v.optional ? '（可选）' : ''}</span>`).join('')
    : '<span class="muted">上传模板后会显示</span>';
}

function updateNameField() {
  const sel = $('nameField');
  const cur = sel.value;
  sel.innerHTML = '<option value="">（不用）</option>' +
    HEADERS.map(h => `<option value="${esc(h)}">${esc(h)}</option>`).join('');
  if (HEADERS.includes(cur)) sel.value = cur;
  else if (HEADERS.includes('姓名')) sel.value = '姓名';
}

async function updateFilenamePreview() {
  const tpl = $('nameTemplate').value.trim();
  const code = $('filenamePreview');
  if (!tpl || !ROWS.length) { code.textContent = '（先填数据）'; return; }
  try {
    const r = await api('/api/filename', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ template: tpl, variables: ROWS[0], template_rel_path: '' })
    });
    code.textContent = r.filename;
  } catch (e) { code.textContent = '预览失败'; }
}
$('nameTemplate').addEventListener('input', updateFilenamePreview);
$('nameField').addEventListener('change', updateFilenamePreview);

/* ---------- 步骤4：生成 ---------- */
$('btnGenerate').onclick = async () => {
  if (!TEMPLATES.length) { toast('请先上传模板'); gotoStep(1); return; }
  if (!ROWS.length) { toast('请先导入数据'); gotoStep(2); return; }
  const btn = $('btnGenerate');
  btn.disabled = true; btn.textContent = '正在生成…';
  $('genStatus').textContent = '处理中，请稍候…';
  $('genResult').innerHTML = '';
  try {
    const payload = {
      session_id: SESSION,
      rows: ROWS,
      template_files: TEMPLATES.map(t => t.file),
      name_template: $('nameTemplate').value.trim(),
      name_field: $('nameField').value,
      output_mode: $('outputMode').value,
      highlight_color: $('highlight').value || null,
      shrink_font: $('shrinkFont').checked
    };
    const res = await fetch(API + '/api/generate', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      throw new Error(d.error || '生成失败');
    }
    const report = JSON.parse(res.headers.get('X-Report') || '{}');
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'DocFill-results.zip'; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 10000);

    $('genStatus').textContent = `完成：成功 ${report.success} 个` +
      (report.gen_failures ? `，失败 ${report.gen_failures} 个` : '');
    $('genResult').innerHTML = (report.items || []).map(i =>
      `<div class="${i.kind === 'ok' ? 'ok' : 'err'}">${i.kind === 'ok' ? '✓' : '✗'} ${esc(i.name)}${i.error ? ' — ' + esc(i.error) : ''}</div>`
    ).join('');
    toast('已下载结果压缩包');
  } catch (e) {
    $('genStatus').textContent = '生成失败：' + e.message;
    toast(e.message);
  } finally {
    btn.disabled = false; btn.textContent = '开始生成并下载';
  }
};

/* ---------- 老模板转换 ---------- */
$('btnLegacy').onclick = () => { $('legacyModal').hidden = false; };
$('legacyClose').onclick = () => { $('legacyModal').hidden = true; };
setupDrop('legacyDrop', 'legacyInput', async files => {
  if (!SESSION) { const s = await api('/api/session', { method: 'POST' }); SESSION = s.session_id; }
  const payload = { session_id: SESSION, files: [] };
  for (const f of files) payload.files.push({ filename: f.name, content_b64: await fileToB64(f) });
  $('legacyResult').textContent = '转换中…';
  try {
    const r = await postJSON('/api/legacy/convert', payload);
    $('legacyResult').innerHTML = r.outcomes.map(o =>
      `<div class="${o.ok ? 'ok' : 'err'}">${o.ok ? '✓' : '✗'} ${esc(o.source)}${o.ok ? ' → 已转换' : ' — ' + esc(o.message)}</div>`
    ).join('');
  } catch (e) { $('legacyResult').textContent = e.message; }
});

/* ---------- 初始化 ---------- */
setupDrop('tplDrop', 'tplInput', handleTemplates);
setupDrop('dataDrop', 'dataInput', handleDataFile);
init();
