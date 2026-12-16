// Private notebook. Render user text only as text nodes, including fenced code.
'use strict';
const $ = id => document.getElementById(id);
const kind = document.body.dataset.kind;
const life = kind === 'life';
const noun = life ? '手记' : '题解';
const csrf = document.querySelector('meta[name=csrf-token]').content;
const today = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
const filters = {kind, page:1, date:'', month:'', tag:'', q:''};
const initial = new URLSearchParams(location.search);
let scope = !life && initial.get('review') === '1' ? 'review' : 'all';
let focusedMonth = today.slice(0,7);
let lastDays = {};
let selected = null;
let requestNumber = 0;
let busy = false;
let dirty = false;
let noticeTimer;

function node(tag, text, style) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (style) e.className = style;
  return e;
}
function action(text, onclick, style) {
  const b = node('button', text, style);
  b.type = 'button';
  b.onclick = onclick;
  return b;
}
function notify(text) {
  clearTimeout(noticeTimer);
  $('toast').textContent = text;
  $('toast').hidden = false;
  noticeTimer = setTimeout(() => $('toast').hidden = true, 2400);
}

async function api(path, method = 'GET', data) {
  const options = {method, cache:'no-store', credentials:'same-origin',headers:{'X-CSRF-Token':csrf}};
  if (data instanceof URLSearchParams) {
    options.body = data;
  } else if (data) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(data);
  }
  const response = await fetch('api/entries' + path, options);
  if (response.status === 401) throw Error('登录已过期，请先复制未保存的内容，再重新登录。');
  if (response.ok && path === '/export') return response.blob();
  const json = await response.json().catch(() => null);
  if (!response.ok || !json) throw Error(json?.error || '暂时无法读取，请稍后再试。');
  return json;
}

function renderCard(item) {
  const card = action('', () => openDetail(item.id), 'entry');
  const meta = node('span', undefined, 'entry-meta');
  meta.append(node('time', item.date));
  if (item.pinned) meta.append(node('strong','置顶'));
  if (item.mood) meta.append(node('em',item.mood));
  if (item.platform) meta.append(node('strong',item.platform));
  if (item.review) meta.append(node('em','待复习'));
  const summary = item.preview.split('```')[0].replace(/^(?:#{1,4}|>|[-*]) +/gm,'').replace(/\*\*|`{1,3}/g,'').trim() || '代码片段';
  card.append(meta,node('b',item.title),node('span',summary,'excerpt'));
  if (item.tags.length) {
    const tags = node('span',undefined,'meta-tags');
    tags.append(...item.tags.map(tag => node('span','# ' + tag)));
    card.append(tags);
  }
  return card;
}

function resetFilters() {
  scope = 'all';
  $('query').value = '';
  focusedMonth = today.slice(0,7);
  Object.assign(filters, {date:'', month:'', q:'', tag:''});
  loadList();
}

async function loadList(page = 1) {
  filters.page = page;
  const n = ++requestNumber;
  const params = new URLSearchParams(filters);
  if (scope !== 'all') params.set(scope,'1');
  const active = !!(filters.date || filters.month || filters.q || filters.tag || scope !== 'all');
  $('clear').hidden = !active;
  $('clear-date').hidden = !(filters.date || filters.month);
  $('clear-date').textContent = (filters.date || filters.month) + ' ×';
  document.querySelectorAll('[data-filter]').forEach(b => b.setAttribute('aria-pressed',b.dataset.filter===scope));
  $('total').textContent = '读取中…';
  try {
    const data = await api('/search','POST',params);
    if (n !== requestNumber) return;
    const {entries, counts, tags, days} = data;
    $('life-count').textContent = counts.life;
    $('solution-count').textContent = counts.solution;
    if (!life) $('pending').textContent = counts.review || '';
    $('total').textContent = '共 ' + data.total + ' 篇';
    const choices = new Set(tags);
    if (filters.tag) choices.add(filters.tag);
    $('tags').replaceChildren(new Option('全部标签',''),...[...choices].map(tag => new Option(tag,tag)));
    $('tags').value = filters.tag;
    lastDays = days;
    calendar();
    $('entries').replaceChildren(...entries.map(renderCard));
    if (!entries.length) {
      const empty = node('div',undefined,'empty');
      empty.append(node('h2',active ? '没有符合条件的记录' : '写下第一篇' + noun),
        node('p',active ? '换个关键词，或清空筛选看看。' : life ? '可以从今天最开心的一件事写起。' : '粘贴原题链接，记录解法、复杂度和代码。'),
        action(active ? '清空筛选' : '写' + noun,active ? resetFilters : () => editEntry(), 'primary'));
      $('entries').append(empty);
    }
    filters.page = data.page;
    $('pages').hidden = data.pages <= 1;
    $('prev').disabled = data.page === 1;
    $('next').disabled = data.page === data.pages;
    $('page').textContent = data.page + ' / ' + data.pages;
  } catch(e) {
    if (n !== requestNumber) return;
    $('total').textContent = '';
    $('pages').hidden = true;
    $('entries').replaceChildren(node('p',e.message,'err'),action('重新加载',()=>loadList(page)));
  }
}

function calendar() {
  const [year,month] = focusedMonth.split('-').map(Number);
  const start = new Date(focusedMonth + '-01T00:00:00Z');
  const end = new Date(start);
  end.setUTCMonth(month,0);
  $('month').textContent = year + ' 年 ' + month + ' 月';
  $('month').title = '筛选整月';
  $('earlier').disabled = focusedMonth === '0001-01';
  $('later').disabled = focusedMonth === '9999-12';
  const grid = $('days');
  grid.replaceChildren(...Array.from('一二三四五六日', x => node('span',x)));
  for (let i=0; i<(start.getUTCDay()+6)%7; i++) grid.append(node('span'));
  let total = 0;
  for (let i=1; i<=end.getUTCDate(); i++) {
    const date = focusedMonth + '-' + String(i).padStart(2,'0');
    const count = lastDays[date] || 0;
    const cell = action(i, () => chooseDate(filters.date === date ? '' : date));
    cell.setAttribute('aria-pressed', date === filters.date);
    cell.title = date + ' · ' + count + ' 篇';
    cell.setAttribute('aria-label',cell.title);
    if (count) { cell.dataset.count = count; total++; }
    if (date === today) cell.classList.add('today');
    grid.append(cell);
  }
  $('active-days').textContent = '本月记录了 ' + total + ' 天';
}
function chooseDate(date) {
  filters.date = date.length === 10 ? date : '';
  filters.month = date.length === 7 ? date : '';
  loadList();
  if (innerWidth <= 700) document.querySelector('.tools').scrollIntoView({block:'start'});
}
function shiftMonth(amount) {
  const start = new Date(focusedMonth + '-01T00:00:00Z');
  start.setUTCMonth(start.getUTCMonth()+amount);
  focusedMonth = start.toISOString().slice(0,7);
  calendar();
}
$('earlier').onclick = () => shiftMonth(-1);
$('later').onclick = () => shiftMonth(1);
$('today').onclick = () => { focusedMonth = today.slice(0,7); chooseDate(today); };
$('month').onclick = () => chooseDate(focusedMonth);
$('clear-date').onclick = () => chooseDate('');
$('clear').onclick = resetFilters;
$('tags').onchange = () => { filters.tag = $('tags').value; loadList(); };
let debounce;
$('query').oninput = () => {
  filters.q = $('query').value.trim();
  clearTimeout(debounce);
  debounce = setTimeout(() => loadList(),250);
};
document.querySelectorAll('[data-filter]').forEach(b => b.onclick = () => {
  scope = b.dataset.filter;
  loadList();
});
for (const [id, step] of [['prev',-1],['next',1]]) {
  $(id).onclick = () => {
    loadList(filters.page + step);
    document.querySelector('.tools').scrollIntoView();
  };
}

// Small Markdown subset. Neither HTML nor remote embeds are evaluated.
function inline(parent,line) {
  const re = /`([^`]+)`|\*\*([^*]+)\*\*/g;
  let pos = 0;
  for (const match of line.matchAll(re)) {
    parent.append(line.slice(pos,match.index),match[1] ? node('code',match[1]) : node('strong',match[2]));
    pos = match.index + match[0].length;
  }
  parent.append(line.slice(pos));
}
function codeBlock(target,language,text) {
  const bar = node('div',undefined,'codebar');
  const copy = action('复制代码',async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = '已复制';
    } catch {
      copy.textContent = '请手动复制';
    }
    setTimeout(() => copy.textContent='复制代码',1800);
  });
  bar.append(node('span',language || 'code'),copy);
  target.append(bar,node('pre',text));
}
function markdown(target,body) {
  const lines = body.replace(/\r\n?/g,'\n').split('\n');
  const fragment = document.createDocumentFragment();
  let list = null;
  for (let i=0;i<lines.length;i++) {
    const line = lines[i];
    const bullet = line.match(/^\s*(?:[-*+] |(\d+)\. )(.+)/);
    if (bullet) {
      const type = bullet[1] ? 'ol' : 'ul';
      if (list?.localName!==type) {
        list = node(type);
        fragment.append(list);
      }
      const li = node('li');
      inline(li,bullet[2]);
      list.append(li);
      continue;
    }
    list = null;
    const fence = line.match(/^\s*```(.*)$/);
    if (fence) {
      const code = [];
      while (++i<lines.length && !/^\s*```\s*$/.test(lines[i])) code.push(lines[i]);
      codeBlock(fragment, fence[1].trim().slice(0,30), code.join('\n'));
      continue;
    }
    const header = line.match(/^(#{1,3}) (.+)/);
    const block = node(header ? 'h'+(header[1].length+1) : line.startsWith('> ') ? 'blockquote' : 'p');
    inline(block,header ? header[2] : line.replace(/^> /,''));
    fragment.append(block);
  }
  target.replaceChildren(fragment);
}

function preview(show) {
  $('body').hidden = show;
  $('rendered').hidden = !show;
  $('write').setAttribute('aria-pressed',!show);
  $('preview').setAttribute('aria-pressed',show);
  if (show) markdown($('rendered'),$('body').value || '还没有内容');
}
$('preview').onclick = () => preview(true);
$('write').onclick = () => preview(false);
function insert(text) {
  preview(false);
  const field = $('body');
  const at = field.selectionEnd;
  const before = at && field.value[at-1]!=='\n' ? '\n' : '';
  if (field.value.length + text.length + before.length > field.maxLength) {
    $('save-error').textContent = '正文过长，无法插入。';
    return;
  }
  field.setRangeText(before+text,at,at,'end');
  field.focus();
  field.dispatchEvent(new Event('input',{bubbles:true}));
}
const codeTemplate = '```cpp\n\n```\n';
$('template').onclick = () => insert(life
  ? '## 今天的小事\n\n## 此刻的感受\n\n## 明天想做的事\n'
  : '## 题目大意\n\n## 解题思路\n\n## 复杂度分析\n- 时间复杂度：\n- 空间复杂度：\n\n## 代码\n'+codeTemplate+'\n## 易错点\n');
$('fence').onclick = () => {
  const body = $('body');
  const old = body.value;
  insert(life ? '```\n\n```\n' : codeTemplate);
  if (body.value !== old) body.selectionStart = body.selectionEnd = body.selectionEnd - 5;
};
function lengthLabel() {
  $('length').textContent = $('body').value.length + ' / 30000';
}
function editEntry(entry = null, seed = {}) {
  detailRequest++;
  selected = entry;
  const values = entry || seed;
  $('edit-label').textContent = (entry ? '编辑' : '写') + noun;
  $('compose').reset();
  $('save-error').textContent = '';
  $('title').value = values.title || '';
  $('body').value = values.body || '';
  $('date').value = values.date || filters.date || today;
  $('labels').value = (values.tags || []).join('，');
  $('pinned').checked = !!values.pinned;
  if (life) $('mood').value = values.mood || '';
  else {
    $('review').checked = !!values.review;
    $('platform').value = values.platform || '';
    $('url').value = values.url || '';
  }
  lengthLabel();
  preview(false);
  dirty = false;
  $('editor').showModal();
  $('editor').scrollTop = 0;
  $('title').focus();
}
$('new').onclick = () => editEntry();
$('compose').oninput = () => {dirty = true;lengthLabel()};
window.addEventListener('beforeunload', e => {
  if (dirty || busy) { e.preventDefault(); e.returnValue = true; }
});
function closeDialog(d) {
  if (busy || (dirty && !window.confirm('还有未保存的内容，确定放弃吗？'))) return;
  dirty = false;
  d.close();
}
document.querySelectorAll('dialog').forEach(d => {
  d.oncancel = e => { e.preventDefault(); closeDialog(d); };
  d.querySelectorAll('[data-close]').forEach(b => b.onclick = () => closeDialog(d));
});
function setBusy(state) {
  busy = state;
  document.querySelectorAll('dialog button,dialog input,dialog textarea,dialog select').forEach(b => b.disabled=state);
}
$('compose').onsubmit = async e => {
  e.preventDefault();
  if (busy) return;
  const data = {
    kind, title:$('title').value.trim(), date:$('date').value, body:$('body').value,
    tags:$('labels').value.split(/[,，]/).map(t=>t.trim()).filter(Boolean),
    pinned:$('pinned').checked, mood:life ? $('mood').value : '',
    platform:life ? '' : $('platform').value.trim(), url:life ? '' : $('url').value.trim(),
    review:!life && $('review').checked
  };
  if (!data.body.trim()) {
    $('save-error').textContent = '请填写正文';
    preview(false); $('body').focus(); return;
  }
  setBusy(true);
  $('save-error').textContent = '';
  try {
    const saved = selected
      ? await api('/'+selected.id, 'PUT', {...data, version:selected.version})
      : await api('','POST',data);
    dirty = false;
    $('editor').close();
    if (selected) loadList(filters.page);
    else resetFilters();
    focusedMonth = saved.entry.date.slice(0,7);
    showReader(saved.entry);
  } catch(e) {
    $('save-error').textContent = e.message;
  } finally {setBusy(false)}
};

let detailRequest=0;
async function openDetail(id) {
  const n = ++detailRequest;
  try {
    const {entry} = await api('/'+id);
    if (n===detailRequest && !$('editor').open) showReader(entry);
  } catch(e) {notify(e.message)}
}
function showReader(entry) {
  selected = entry;
  $('detail-error').textContent = '';
  $('confirm-box').hidden = true;
  $('heading').textContent = entry.title;
  $('metadata').textContent = [entry.date,entry.mood,entry.platform, entry.pinned ? '置顶':'', entry.review ? '待复习':''].filter(Boolean).join(' · ');
  $('read-tags').textContent = entry.tags.map(t=>'# '+t).join('   ');
  $('source').hidden = !entry.url || !/^https?:\/\//i.test(entry.url);
  if (!$('source').hidden) $('source').href = entry.url;
  markdown($('content'),entry.body);
  if (!life) $('toggle-review').textContent = entry.review ? '完成复习' : '加入复习';
  if (!$('reader').open) $('reader').showModal();
  $('reader').scrollTop = 0;
}
$('edit').onclick = () => { $('reader').close(); editEntry(selected); };
function download(blob,filename) {
  const url = URL.createObjectURL(blob);
  const link = node('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}
$('download').onclick = () => {
  const text = ['# '+selected.title,$('metadata').textContent,$('read-tags').textContent,selected.url,selected.body].filter(Boolean).join('\n\n');
  download(new Blob([text],{type:'text/markdown;charset=utf-8'}),noun+'-'+selected.date+'-'+selected.id+'.md');
};
$('export').onclick = async () => {
  $('export').disabled = true;
  try { download(await api('/export'),'oj-notebook-'+today+'.json'); }
  catch(e) { notify(e.message); }
  finally { $('export').disabled = false; }
};
$('delete').onclick = () => {
  $('confirm-box').hidden = false;
  $('cancel-delete').focus();
  $('confirm-box').scrollIntoView({block:'center'});
};
$('cancel-delete').onclick = () => $('confirm-box').hidden = true;
async function changeEntry(remove) {
  if (busy) return;
  setBusy(true);
  try {
    if (remove) {
      await api('/'+selected.id,'DELETE',{version:selected.version});
      $('reader').close();
      notify('已删除'+noun);
    } else {
      const {entry} = await api('/'+selected.id,'PUT',{...selected,review:!selected.review});
      showReader(entry);
    }
    loadList(filters.page);
  } catch(e) {
    $('detail-error').textContent = e.message;
    $('detail-error').scrollIntoView({block:'center'});
  } finally {setBusy(false)}
}
$('confirm-delete').onclick = () => changeEntry(true);
if (!life) $('toggle-review').onclick = () => changeEntry(false);

loadList();
const seed = new URLSearchParams(location.hash.slice(1));
if (!life && seed.get('new')==='1') {
  const url = seed.get('url') || '';
  const platform = seed.get('platform');
  const isCF = platform==='Codeforces' && /^https:\/\/codeforces\.com\/problemset\/problem\/\d+\/[A-Za-z0-9]+$/.test(url);
  const isLuogu = platform==='洛谷' && /^https:\/\/www\.luogu\.com\.cn\/problem\/[PB]\d+$/.test(url);
  if (isCF || isLuogu) {
    const tag = (seed.get('tag')||'').slice(0,24);
    editEntry(null,{title:(seed.get('title')||'').slice(0,120),url,platform,tags:tag?[tag]:[]});
  }
  history.replaceState(null,'',location.pathname+location.search);
}
