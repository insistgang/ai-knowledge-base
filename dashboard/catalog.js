'use strict';

// Shared by the standalone browser page and the Node regression tests.
const Catalog = (() => {
  const norm = value => String(value ?? '').normalize('NFKC').toLowerCase();
  const dayMs = 86400000;
  function dayNumber(date) {
    return Date.parse(date + 'T00:00:00Z') / dayMs;
  }

  function indexArticle(article) {
    let link = '';
    let key = 'id:' + article.id;
    let title = article.title || article.id;
    try {
      const url = new URL(article.source_url);
      if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password) {
        link = url.href;
        const path = url.pathname.replace(/\/+$/, '');
        key = url.origin + path;
        if (url.hostname === 'github.com') {
          key = 'https://github.com' + path.toLowerCase();
          if (/^\/[^/]+\/[^/]+$/.test(path)) title = path.slice(1);
        }
      }
    } catch { /* A source without a valid URL can still be read locally. */ }
    const search = [
      article.title, article.summary, article.reason, article.source, article.source_url,
      article.status, article.id, ...(article.tags || []), ...(article.audience || []),
      ...(article.tech_highlights || []), ...(article.risks || [])
    ].map(norm).join(' ');
    return {...article, key, link, name:title, search, day:dayNumber(article.date)};
  }

  function filterRows(rows, filters, latest, saved = new Set()) {
    const words = norm(filters.q).split(/\s+/).filter(Boolean);
    const end = dayNumber(latest);
    const matches = rows.filter(row =>
      (!filters.saved || saved.has(row.key)) &&
      (!filters.status || row.status === filters.status) &&
      (!filters.source || row.source === filters.source) &&
      (!filters.min || row.score >= filters.min) &&
      (!filters.tag || (row.tags || []).some(tag => norm(tag.trim()) === norm(filters.tag))) &&
      (!filters.date || row.date === filters.date) &&
      (!filters.days || (row.day <= end && row.day > end - filters.days)) &&
      words.every(word => row.search.includes(word))
    );
    // The input is already newest first. Stable sort retains recency on ties.
    if (filters.sort === 'score') matches.sort((a, b) => b.score - a.score);
    if (filters.sort === 'name') matches.sort((a, b) => a.name.localeCompare(b.name, 'en', {sensitivity:'base'}));
    return matches;
  }

  function trend(rows, latest, length = 30) {
    const end = dayNumber(latest);
    if (!Number.isFinite(end)) return [];
    const counts = new Map();
    for (const row of rows) counts.set(row.date, (counts.get(row.date) || 0) + 1);
    return Array.from({length}, (_, index) => {
      const date = new Date((end - length + 1 + index) * dayMs).toISOString().slice(0,10);
      return {date, count:counts.get(date) || 0};
    });
  }

  function totals(rows) {
    const sum = rows.reduce((total, row) => total + row.score, 0);
    return {
      average: rows.length ? (sum / rows.length).toFixed(1) : '—',
      high: rows.filter(row => row.score >= 9).length,
      reviewed: rows.filter(row => row.status === 'reviewed').length
    };
  }
  return {norm, indexArticle, filterRows, trend, totals};
})();
if (typeof module !== 'undefined' && module.exports) module.exports = Catalog;
