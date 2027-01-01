const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
let ts;
try { ts = require('typescript'); }
catch { ts = require(process.env.TYPESCRIPT_PATH || 'D:/DevEco Studio/tools/hvigor/hvigor/node_modules/typescript'); }
const source = fs.readFileSync(path.join(__dirname, '../entry/src/main/ets/services/CommunityTypes.ets'), 'utf8');
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const mod = { exports: {} };
vm.runInNewContext(js, { module: mod, exports: mod.exports });
const { validCommunityPage, communitySegmentKey, communitySegments, filterCommunity } = mod.exports;
const item = { id: 'pub-1', kind: 'question', packId: 'pack-1', segmentId: 'seg-1', text: '纸船为什么漂走？', topic: '故事情节' };

test('accepts only usable anonymous content fields', () => {
  assert.equal(validCommunityPage({ materials: [] }), true);
  assert.equal(validCommunityPage({ materials: [item] }), true);
  for (const change of [{ id: '' }, { kind: 'child' }, { topic: '性格' }, { text: '' }, { segmentId: '' }]) {
    assert.equal(validCommunityPage({ materials: [{ ...item, ...change }] }), false);
  }
  assert.equal(validCommunityPage({ materials: [item, item] }), false);
  assert.equal(validCommunityPage({}), false);
});

test('filters by exact book segment and topic, including suggestions', () => {
  const suggestion = { ...item, id: 'pub-2', kind: 'suggestion', packId: 'pack-2', topic: '表达想法' };
  const idea = { ...item, id: 'pub-3', kind: 'idea' };
  const items = [item, suggestion, idea];
  assert.equal(validCommunityPage({ materials: items }), true);
  assert.equal(communitySegments(items).length, 2);
  assert.equal(filterCommunity(items, communitySegmentKey(item), '').length, 2);
  assert.equal(filterCommunity(items, communitySegmentKey(item), '表达想法').length, 0);
  assert.equal(filterCommunity(items, '', '表达想法')[0].id, 'pub-2');
});
