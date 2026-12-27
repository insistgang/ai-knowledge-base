'use strict';

(() => {
  const $ = id => document.getElementById(id);
  const {articles, stats, cost, generated_at: timestamp} = JSON.parse($('dashboard-data').textContent);
  const rows = articles.map(Catalog.indexArticle);
  const pageSize = 12;
  const storageKey = 'ai-kb:saved:v1';
  const topics = Object.entries(stats.tag_counts).sort((a,b) =>
    b[1]-a[1] || a[0].localeCompare(b[0]));
  const statuses = {reviewed:'已审核', draft:'草稿', published:'已发布', archived:'已归档'};
  const labels = {developer:'开发者', researcher:'研究者', student:'学生', architect:'架构师',
    'data-scientist':'数据科学家', 'product-manager':'产品经理', 'data-engineer':'数据工程师'};
  const ui = {saved:false, tag:'', size:pageSize, expanded:false};
  let matches = [];
  let highlightTerms = [];
  let readable = [];
  let position = 0;
  let remember = true;
  let saved;
  let toast;
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || '[]');
    saved = new Set(Array.isArray(stored) ? stored.filter(key => typeof key === 'string') : []);
  } catch {
    saved = new Set();
    remember = false;
  }

  function node(type, className, text) {
    const element = document.createElement(type);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function button(text, className, handler) {
    const element = node('button', className, text);
    element.addEventListener('click', handler);
    return element;
  }
  function graphic(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    const use = document.createElementNS(svg.namespaceURI,'use');
    use.setAttribute('href','#i-' + name);
    svg.setAttribute('aria-hidden','true');
    svg.append(use);
    return svg;
  }
  function external(text, href, className) {
    const anchor = node('a', className, text);
    anchor.href = href;
    anchor.rel = 'noopener noreferrer';
    anchor.target = '_blank';
    anchor.append(graphic('external'));
    return anchor;
  }
  function message(text) {
    const region = document.querySelector('dialog[open] .notice') || $('notice');
    clearTimeout(toast);
    for (const item of document.querySelectorAll('.notice')) item.textContent = '';
    region.textContent = text;
    toast = setTimeout(() => { region.textContent = ''; }, 2700);
  }
  function press(element, on) { element.setAttribute('aria-pressed', String(on)); }
  function theme(dark) {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    $('theme').replaceChildren(graphic(dark ? 'sun' : 'moon'));
    $('theme').title = dark ? '切换至浅色' : '切换至深色';
    $('theme').setAttribute('aria-label', $('theme').title);
  }
  let preferred;
  try { preferred = localStorage.getItem('ai-kb:theme'); } catch { /* Optional setting. */ }
  theme(preferred ? preferred === 'dark' : matchMedia('(prefers-color-scheme:dark)').matches);
  $('theme').onclick = () => {
    theme(document.documentElement.dataset.theme !== 'dark');
    try { localStorage.setItem('ai-kb:theme', document.documentElement.dataset.theme); } catch { /* Session only. */ }
  };

  // A deterministic tile avoids sending the list of viewed projects to an image host.
  function tile(key) {
    let seed = 17;
    for (const char of key) seed = (Math.imul(seed, 31) + char.codePointAt(0)) >>> 0;
    const hue = [170,208,263,26,342,222,150][seed % 7];
    const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 36 36');
    svg.setAttribute('class','avatar');
    svg.setAttribute('aria-hidden','true');
    svg.style.backgroundColor = 'hsl(' + hue + ' 52% 93%)';
    for (let i=0; i<25; i++) {
      const x = i % 5, y = Math.floor(i / 5);
      const bit = y * 3 + Math.min(x, 4-x);
      if (!(seed & (1 << bit)) && i !== 12) continue;
      const rect = document.createElementNS(svg.namespaceURI,'rect');
      rect.setAttribute('x', 6 + x * 5);
      rect.setAttribute('y', 6 + y * 5);
      rect.setAttribute('width', 4.5);
      rect.setAttribute('height', 4.5);
      rect.setAttribute('rx', 1);
      rect.setAttribute('fill', 'hsl(' + hue + ' 48% 39%)');
      svg.append(rect);
    }
    return svg;
  }

  // Build highlights as text nodes, never as markup from a query or corpus record.
  function highlight(element, text) {
    const words = highlightTerms;
    const value = String(text || '');
    if (!words.length) {
      element.textContent = value;
      return;
    }
    const lower = value.toLowerCase();
    let start = 0;
    while (start < value.length) {
      let index = -1, length = 0;
      for (const word of words) {
        const at = lower.indexOf(word, start);
        if (at >= 0 && (index < 0 || at < index || (at === index && word.length > length))) {
          index = at;
          length = word.length;
        }
      }
      if (index < 0) break;
      element.append(value.slice(start, index), node('mark','',value.slice(index, index+length)));
      start = index + length;
    }
    element.append(value.slice(start));
  }

  function filters() {
    return {
      q:$('query').value.trim(), status:$('status').value, source:$('source').value,
      min:Number($('min').value), days:Number($('period').value) || 0,
      date:$('period').value === 'day' ? $('date').value : '',
      saved:ui.saved, tag:ui.tag, sort:$('sort').value
    };
  }
  function filterPanel(open) {
    $('filters').classList.toggle('open',open);
    $('toggleFilters').setAttribute('aria-expanded',String(open));
  }
  function reset() {
    for (const field of ['query','period','date','status','source','min']) $(field).value = '';
    ui.tag = '';
    $('tagQuery').value = '';
    setupTopics();
    render();
  }
  function switchView(savedOnly) {
    ui.saved = savedOnly;
    filterPanel(false);
    reset();
    window.scrollTo(0, 0);
  }
  function chooseTag(tag) {
    const normalized = Catalog.norm(tag.trim());
    ui.tag = ui.tag === normalized ? '' : normalized;
    render();
    if (matchMedia('(max-width:800px)').matches) filterPanel(false);
    document.querySelector('.toolbar').scrollIntoView({block:'start'});
  }
  function activeFilters(f) {
    const chips = [];
    function add(label, field) {
      const chip = button(label, '', () => {
        if (field === 'tag') ui.tag = '';
        else $(field).value = '';
        if (field === 'period') $('date').value = '';
        render();
        $('query').focus({preventScroll:true});
      });
      chip.append(graphic('close'));
      chip.setAttribute('aria-label','清除 ' + label);
      chips.push(chip);
    }
    if (f.tag) add('#' + f.tag,'tag');
    if (f.date || f.days) add(f.date || '近 ' + f.days + ' 天','period');
    if (f.min) add('≥ ' + f.min + ' 分','min');
    if (f.status) add(statuses[f.status] || f.status,'status');
    if (f.source) add(f.source,'source');
    const exact = Catalog.norm(f.q);
    if (!f.tag && Object.hasOwn(stats.tag_counts, exact)) {
      const shortcut = button('精确筛选 #' + exact, 'suggestion', () => chooseTag(exact));
      shortcut.prepend(graphic('filter'));
      chips.push(shortcut);
    }
    $('active').replaceChildren(...chips);
    $('clear').hidden = !chips.length && !f.q;
    $('toggleFilters').classList.toggle('filtered', Boolean(chips.length));
  }
  function setupFilters() {
    const sources = [...new Set(rows.map(row => row.source))].sort();
    for (const source of sources) $('source').add(new Option(source,source));
    $('sourceBox').hidden = sources.length < 2;
    for (const status of new Set(rows.map(row => row.status))) {
      $('status').add(new Option(statuses[status] || status,status));
    }
    for (let i=10; i>0; i--) $('min').add(new Option(i === 10 ? '10 分' : i + ' 分及以上', i));
    $('query').oninput = () => render();
    for (const id of ['status','source','min','date','sort']) $(id).onchange = () => render();
    $('period').onchange = () => {
      if ($('period').value === 'day') $('date').value ||= stats.latest_date;
      render();
    };
    $('date').max = stats.latest_date;
    $('toggleFilters').onclick = () => filterPanel(!$('filters').classList.contains('open'));
    $('apply').onclick = () => {
      filterPanel(false);
      $('toggleFilters').focus();
    };
    $('all').onclick = () => switchView(false);
    $('saved').onclick = () => switchView(true);
    $('reset').onclick = $('clear').onclick = reset;
    $('restore').onclick = () => {
      if (ui.saved && !rows.some(row => saved.has(row.key))) switchView(false);
      else reset();
    };
    $('top').onclick = () => { window.scrollTo(0,0); $('query').focus({preventScroll:true}); };
    $('tagQuery').oninput = setupTopics;
    $('moreTags').onclick = () => {
      ui.expanded = !ui.expanded;
      $('tagQuery').value = '';
      setupTopics();
      if (ui.expanded) $('tagQuery').focus();
    };
    setupTopics();
  }
  function setupTopics() {
    $('tagQuery').hidden = !ui.expanded;
    const word = Catalog.norm($('tagQuery').value.trim());
    const filtered = topics.filter(([tag]) => Catalog.norm(tag).includes(word));
    if (word) filtered.sort(([a],[b]) => Number(Catalog.norm(b) === word) - Number(Catalog.norm(a) === word));
    $('topics').replaceChildren(...filtered.slice(0,ui.expanded ? 16 : 8).map(([tag,count]) => {
      const btn = button(tag, '', () => chooseTag(tag));
      btn.dataset.tag = tag;
      btn.append(node('span','',count));
      btn.title = '全库有 ' + count + ' 个项目使用该标签';
      press(btn, tag === ui.tag);
      return btn;
    }));
    if (!filtered.length) $('topics').append(node('p','muted','未找到该标签'));
    $('moreTags').hidden = topics.length <= 8;
    $('moreTags').textContent = ui.expanded ? '收起标签' : '更多标签';
    $('moreTags').setAttribute('aria-expanded', String(ui.expanded));
  }
  function drawOverview(f) {
    const numbers = Catalog.totals(matches);
    $('stamp').textContent = stats.total ? '更新至 ' + stats.latest_date + ' UTC' : '暂无收录';
    $('metricTotal').textContent = matches.length;
    $('countUnit').textContent = ui.saved ? '个稍后读项目' : ($('clear').hidden ? '个开源项目' : '个匹配项目');
    $('metricReviewed').textContent = numbers.reviewed;
    $('metricAverage').textContent = numbers.average;
    $('metricHigh').textContent = numbers.high;
    // When a day is selected, leave neighboring bars visible for comparison.
    const series = f.date ? Catalog.filterRows(rows,{...f,date:''},stats.latest_date,saved) : matches;
    const length = f.days === 7 ? 7 : 30;
    const anchor = f.date && Date.parse(stats.latest_date) - Date.parse(f.date) >= length * 86400000
      ? f.date : stats.latest_date;
    const days = Catalog.trend(series, anchor, length);
    $('trendName').textContent = anchor === stats.latest_date ? '近 ' + length + ' 天收录' : '截至所选日 30 天';
    const max = Math.max(1,...days.map(day => day.count));
    $('trendTotal').textContent = days.reduce((sum,d) => sum + d.count,0) + ' 个';
    const label = day => day ? day.date.slice(5).replace('-','/') + ' · ' + day.count + ' 个' : '—';
    const show = day => { $('dayInfo').textContent = label(day); };
    const marked = days.findIndex(d => d.date === f.date);
    const cursor = marked >= 0 ? marked : days.length-1;
    show(days[cursor]);
    $('bars').replaceChildren(...days.map((day, i) => {
      const bar = button('',day.count ? '' : 'zero', () => {
        const turnOff = day.date === f.date;
        $('period').value = turnOff ? '' : 'day';
        $('date').value = turnOff ? '' : day.date;
        render();
        $('bars').children[i]?.focus({preventScroll:true});
      });
      bar.tabIndex = i === cursor ? 0 : -1;
      press(bar, day.date === f.date);
      bar.title = day.date + ' 收录 ' + day.count + ' 个，点击切换日期筛选';
      bar.setAttribute('aria-label',bar.title);
      bar.style.setProperty('--height',100 * day.count / max + '%');
      bar.append(node('i'));
      bar.onmouseenter = bar.onfocus = () => show(day);
      bar.onmouseleave = bar.onblur = () => show(days[cursor]);
      bar.onkeydown = event => {
        const at = {ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:days.length-1}[event.key];
        if (at == null) return;
        event.preventDefault();
        $('bars').children[at]?.focus();
      };
      return bar;
    }));
    $('axis').replaceChildren(...days.filter((_,i) => length === 7 ? i % 2 === 0 : (i % 7 === 0 && i < 28 || i === days.length-1))
      .map(day => node('span','',day.date.slice(5).replace('-','/'))));
  }

  function saveButton(row) {
    const toggle = button('', 'save', () => {
      const added = !saved.has(row.key);
      if (added) saved.add(row.key);
      else saved.delete(row.key);
      try { localStorage.setItem(storageKey,JSON.stringify([...saved])); }
      catch { remember = false; }
      const text = added ? '已加入稍后读' : '已移出稍后读';
      message(text + (remember ? '' : ' · 仅本次有效'));
      sync(toggle);
      if (ui.saved) {
        render(true);
        if (!$('reader').open) ($('articleList').querySelector('.save') || $('saved')).focus({preventScroll:true});
      } else {
        updateCount();
        const other = $('articleList').querySelectorAll('.save');
        for (const btn of other) if (btn.dataset.key === row.key) sync(btn);
      }
    });
    function sync(btn) {
      const active = saved.has(row.key);
      press(btn,active);
      btn.title = active ? '移出稍后读' : '加入稍后读';
      btn.setAttribute('aria-label',btn.title + ' ' + row.name);
    }
    toggle.dataset.key = row.key;
    toggle.append(graphic('bookmark'));
    sync(toggle);
    return toggle;
  }
  function updateCount() {
    $('savedCount').textContent = rows.filter(row => saved.has(row.key)).length;
  }
  function projectTitle(row, detail) {
    const heading = node(detail ? 'h2' : 'h3');
    const title = detail ? heading : button('', 'title', () => openRow(row));
    const split = row.name.indexOf('/');
    if (split > 0) {
      const owner = node('span', 'owner');
      highlight(owner, row.name.slice(0,split));
      owner.append(' / ');
      title.append(owner);
    }
    const name = node('span');
    highlight(name,row.name.slice(split+1));
    title.append(name);
    if (detail) heading.id = 'projectName';
    else {
      title.dataset.id = row.id;
      title.setAttribute('aria-haspopup','dialog');
      heading.append(title);
    }
    return heading;
  }
  function scoreBadge(row) {
    const badge = node('span',row.score >= 9 ? 'score high' : 'score',row.score || '—');
    if (row.score) badge.append(node('small','','分'));
    badge.title = row.score ? '主题相关性 ' + row.score + ' / 10，非 GitHub 星数' : '未评分';
    badge.setAttribute('aria-label',badge.title);
    return badge;
  }
  function metadata(row, detail) {
    const meta = node('div','meta');
    const stamp = node('time','',row.date);
    stamp.dateTime = row.collected_at;
    stamp.title = '收录时间 ' + row.collected_at;
    const status = node('span',row.status === 'reviewed' ? 'checked' : '',statuses[row.status] || row.status);
    status.title = '采集工作流记录的审核状态';
    meta.append(status, stamp);
    if (detail) meta.append(node('span','',row.source));
    else if (row.link) {
      const source = external('原项目',row.link);
      source.setAttribute('aria-label','查看原项目 ' + row.name);
      meta.append(source);
    }
    return meta;
  }
  function tags(row, detail) {
    const chips = node('div','chips');
    const shown = detail ? row.tags : row.tags.slice(0,matchMedia('(max-width:450px)').matches ? 2 : 3);
    for (const tag of shown) {
      const chip = button(tag,'tag',() => {
        if (detail) closeReader();
        chooseTag(tag);
      });
      press(chip, Catalog.norm(tag.trim()) === ui.tag);
      chip.title = '筛选标签 ' + tag;
      chips.append(chip);
    }
    if (shown.length < row.tags.length) {
      const more = button('+' + (row.tags.length-shown.length),'tag',() => openRow(row));
      more.title = '阅读详情和全部标签';
      chips.append(more);
    }
    return chips;
  }
  function project(row) {
    const article = node('article','project');
    const header = node('div','project-head');
    header.append(tile(row.key), projectTitle(row,false),scoreBadge(row),saveButton(row));
    const summary = node('p','excerpt');
    highlight(summary,row.summary || row.title);
    const foot = node('div','project-foot');
    foot.append(tags(row,false),metadata(row,false));
    article.append(header,summary,foot);
    article.onclick = event => {
      if (!event.target.closest('button, a') && !window.getSelection()?.toString()) openRow(row);
    };
    return article;
  }
  function appendPage(start) {
    const shown = Math.min(ui.size,matches.length);
    $('articleList').append(...matches.slice(start,shown).map(project));
    $('visibleCount').textContent = shown < matches.length
      ? '显示 ' + shown + ' / ' + matches.length : '共 ' + matches.length + ' 个';
    $('more').hidden = shown === matches.length;
    $('more').textContent = '加载更多 · 还有 ' + (matches.length-shown) + ' 个';
  }
  $('more').onclick = () => {
    const start = ui.size;
    ui.size += pageSize;
    appendPage(start);
    const first = $('articleList').children[start];
    first?.querySelector('.title')?.focus({preventScroll:true});
    first?.scrollIntoView({block:'start'});
  };
  function render(preserveSize = false) {
    if (!preserveSize) ui.size = pageSize;
    const f = filters();
    highlightTerms = [...new Set(Catalog.norm(f.q).split(/\s+/).filter(Boolean))];
    matches = Catalog.filterRows(rows,f,stats.latest_date,saved);
    $('date').hidden = $('period').value !== 'day';
    press($('all'),!ui.saved);
    press($('saved'),ui.saved);
    for (const tag of $('topics').children) press(tag,tag.dataset.tag === ui.tag);
    updateCount();
    activeFilters(f);
    drawOverview(f);
    $('sectionName').textContent = ui.saved ? '稍后读' : ($('clear').hidden ? '全部项目' : '搜索结果');
    $('apply').textContent = '查看 ' + matches.length + ' 个结果';
    $('articleList').replaceChildren();
    appendPage(0);
    $('empty').hidden = Boolean(matches.length);
    if (!matches.length) {
      const blank = ui.saved && !rows.some(row => saved.has(row.key));
      $('emptyTitle').textContent = blank ? '还没有稍后读项目' : '没有匹配的项目';
      $('emptyText').textContent = blank ? '在项目标题旁点书签，即可保存在当前浏览器。' : '试试减少关键词，或放宽时间、评分和标签条件。';
      $('restore').textContent = blank ? '浏览项目库' : '清除筛选';
    }
  }

  // Keep the result set and scroll position behind a single navigable dialog.
  const reader = $('reader');
  const hashFor = row => '#read=' + encodeURIComponent(row.key);
  function openRow(row) {
    readable = matches.slice();
    position = readable.indexOf(row);
    history.pushState({fromIndex:true},'',hashFor(row));
    read();
  }
  function move(delta) {
    if (!readable[position+delta]) return;
    position += delta;
    history.replaceState(history.state,'',hashFor(readable[position]));
    read();
  }
  function closeReader() {
    reader.close();
    if (history.state?.fromIndex) history.back();
    else history.replaceState(null,'',location.href.split('#')[0]);
  }
  function syncLocation() {
    if (!location.hash.startsWith('#read=')) {
      if (reader.open) reader.close();
      return;
    }
    const row = rows.find(item => hashFor(item) === location.hash);
    if (!row) {
      if (reader.open) reader.close();
      message('当前快照未收录该项目，可尝试重新搜索');
      return;
    }
    readable = matches.includes(row) ? matches.slice() : rows;
    position = readable.indexOf(row);
    read();
  }
  function read() {
    reader.querySelector('.notice').textContent = '';
    const row = readable[position];
    const paper = $('paper');
    const top = node('div','paper-head');
    top.append(tile(row.key),projectTitle(row,true),scoreBadge(row),saveButton(row));
    paper.replaceChildren(top, metadata(row,true));
    function paragraph(text) {
      const p = node('p');
      highlight(p,text);
      return p;
    }
    function section(name, items) {
      if (!items.length) return;
      const list = node('ul');
      for (const item of items) {
        const li = node('li');
        highlight(li,item);
        list.append(li);
      }
      paper.append(node('h3','',name),list);
    }
    paper.append(node('h3','','AI 摘要'),paragraph(row.summary || row.title),tags(row,true));
    section('技术亮点',row.tech_highlights);
    if (row.reason) {
      const note = node('section','callout');
      note.append(node('h3','','相关性评分依据'),paragraph(row.reason));
      paper.append(note);
    }
    section('局限与注意事项',row.risks);
    if (row.audience.length) {
      paper.append(node('h3','','适合读者'),paragraph(row.audience.map(x=>labels[x] || x).join('、')));
    }
    paper.append(node('p','muted disclaimer','内容来自采集时的模型分析，项目现状和使用条件请以原始仓库为准。'));
    if (/^knowledge\/articles\/[^/]+\.json$/.test(row.file)) {
      const path = row.file.split('/').map(encodeURIComponent).join('/');
      paper.append(external('查看收录记录','https://github.com/insistgang/ai-knowledge-base/blob/main/' + path,'record'));
    }
    $('position').textContent = '项目详情　' + (position+1) + ' / ' + readable.length;
    $('previous').disabled = position === 0;
    $('next').disabled = position === readable.length-1;
    $('sourceLink').hidden = !row.link;
    if (row.link) $('sourceLink').href = row.link;
    else $('sourceLink').removeAttribute('href');
    if (!reader.open) reader.showModal();
    paper.scrollTop = 0;
  }
  reader.oncancel = event => { event.preventDefault(); closeReader(); };
  reader.querySelector('.close').onclick = closeReader;
  $('previous').onclick = () => move(-1);
  $('next').onclick = () => move(1);
  $('copy').onclick = async () => {
    const link = 'https://insistgang.top/ai-knowledge-base/' + hashFor(readable[position]);
    try {
      await navigator.clipboard.writeText(link);
      message('已复制公开条目链接');
    } catch { window.prompt('复制公开条目链接',link); }
  };
  window.addEventListener('hashchange',syncLocation);
  document.addEventListener('keydown', event => {
    if (event.altKey || event.metaKey || event.ctrlKey || event.isComposing) return;
    if (reader.open) {
      if (event.key === 'ArrowLeft') move(-1);
      if (event.key === 'ArrowRight') move(1);
    } else if (event.key === '/' && !$('report').open && !event.target.matches('input,select,textarea')) {
      event.preventDefault();
      $('query').focus();
    }
  });

  $('about').onclick = () => {
    $('coverage').textContent = stats.raw_total + ' 条历史记录，按来源地址合并 ' +
      stats.duplicates_hidden + ' 条重复记录，保留 ' + stats.total + ' 个项目的最新版本。' +
      (timestamp === '-' ? '' : '数据时间为 ' + timestamp + ' UTC。') +
      '按 UTC 收录日统计。近 7 天和近 30 天以最新收录日为终点，选择单日时保留相邻日期供对比。';
    const counts = new Map();
    for (const row of matches) counts.set(row.score,(counts.get(row.score)||0)+1);
    const max = Math.max(1,...counts.values());
    $('scores').replaceChildren(...[...counts].sort((a,b)=>b[0]-a[0]).map(([score,count]) => {
      const item = node('div','score-row');
      const bar = node('i'), fill = node('b');
      fill.style.width = 100*count/max + '%';
      bar.append(fill);
      item.append(node('span','',score ? score+' 分' : '未评'),bar,node('span','',count));
      return item;
    }));
    if (!matches.length) $('scores').textContent = '当前条件下没有项目';
    $('costDate').textContent = cost.available ? cost.date : '';
    $('cost').replaceChildren();
    if (!cost.available) $('cost').textContent = '暂无成本记录';
    else {
      const {total,budget} = cost;
      const usd = value => '$' + Number(value).toFixed(6);
      $('cost').append(
        node('p','',total.calls+' 次调用 · '+total.total_tokens.toLocaleString()+' tokens · 估算 '+usd(total.estimated_cost_usd)),
        node('p','muted','每日预算 '+usd(budget.budget_usd)+'，剩余 '+usd(budget.remaining_usd)+(budget.exceeded?'（已超预算）':'')+'。费用来自采集批次，不随筛选变化。')
      );
      for (const run of cost.runs) {
        $('cost').append(node('p','run',run.model + ' · ' + run.source + ' · ' + run.calls +
          ' 次 · ' + run.total_tokens.toLocaleString() + ' tokens · ' + usd(run.estimated_cost_usd)));
      }
    }
    $('report').showModal();
    $('report').querySelector('.paper').scrollTop = 0;
  };
  $('report').querySelector('.close').onclick = () => $('report').close();
  for (const dialog of document.querySelectorAll('dialog')) {
    dialog.onclick = event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
        if (dialog === reader) closeReader();
        else dialog.close();
      }
    };
  }
  setupFilters();
  render();
  syncLocation();
})();
