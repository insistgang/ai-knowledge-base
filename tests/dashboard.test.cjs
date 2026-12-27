const test = require('node:test');
const assert = require('node:assert/strict');
const reader = require('../dashboard/catalog.js');

const rows = [
  { id: 'A', title: 'Data/Lens: 示例', summary: '向量搜索', tags: ['rag', 'go'],
    tech_highlights: ['FTS5'], source_url: 'https://github.com/Data/Lens/',
    date: '2026-12-27', score: 8, status: 'reviewed' },
  { id: 'B', title: 'Tools/Index', summary: '向量数据库', tags: ['rag', 'python'],
    risks: ['资源占用'], date: '2026-12-25', score: 9, status: 'draft' },
  { id: 'C', title: 'Cloud', tags: ['storage'], date: '2026-12-20', score: 6, status: 'draft' }
].map(reader.indexArticle);
const select = filters => reader.filterRows(rows, filters, '2026-12-27').map(row => row.id);

test('all keywords must match, including text in other fields', () => {
  assert.deepEqual(select({q:'  ＲＡＧ  向量  fts5 '}), ['A']);
  assert.deepEqual(select({q:'资源占用'}), ['B']);
  assert.deepEqual(select({q:'向量 storage'}), []);
  assert.deepEqual(select({q:'向量', tag:'go', status:'reviewed', min:8}), ['A']);
  assert.deepEqual(select({tag:'rag', min:9}), ['B']);
  assert.deepEqual(select({tag:'agg'}), []);
  assert.deepEqual(select({sort:'score'}), ['B','A','C']);
  assert.deepEqual(select({}), ['A','B','C']);
});

test('date range uses snapshot day and fills missing UTC dates with zero', () => {
  assert.deepEqual(select({days:7}), ['A','B']);
  assert.deepEqual(select({date:'2026-12-25'}), ['B']);
  const days = reader.trend(rows, '2026-12-27', 3);
  assert.deepEqual(days.map(d=>d.count), [1,0,1]);
  assert.deepEqual(reader.trend([], '-', 3), []);
  assert.equal(reader.trend([], '2024-03-01', 2)[0].date,'2024-02-29');
});

test('stable saved identities survive a new article id, unsafe links are omitted', () => {
  const refresh = reader.indexArticle({id:'A2', source_url:'https://github.com/data/lens?x=2'});
  assert.equal(refresh.key, rows[0].key);
  for (const source_url of ['javascript:void(0)','data:text/plain,test','', 'https://u:p@example.com']) {
    assert.equal(reader.indexArticle({id:'bad',source_url}).link,'');
  }
  assert.deepEqual(reader.filterRows(rows, {saved:true}, '2026-12-27', new Set([refresh.key])), [rows[0]]);
});

test('summary reflects the selected portfolio, including an empty subset', () => {
  assert.deepEqual(reader.totals(rows), {average:'7.7', high:1, reviewed:1});
  assert.deepEqual(reader.totals([]), {average:'—', high:0, reviewed:0});
});
