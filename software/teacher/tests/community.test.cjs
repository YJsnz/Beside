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
const { validCommunityPage, validCommunityDraft, validCommunityDisplay, communitySegmentKey, communitySegments, filterCommunity,
  moveCommunityDraft, editCommunityDraft } = mod.exports;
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

test('validates draft order and permits revoked material placeholders', () => {
  const draft = { revision: 2, introduction: '一起想一想', items: [
    { id: item.id, guidance: '先读一读', material: item },
    { id: 'revoked', guidance: '', material: null }
  ] };
  assert.equal(validCommunityDraft(draft), true);
  assert.equal(validCommunityDraft({ ...draft, items: [draft.items[0], draft.items[0]] }), false);
  assert.equal(validCommunityDraft({ ...draft, items: [{ id: 'other', guidance: '', material: item }] }), false);
  assert.equal(validCommunityDraft({ ...draft, revision: -1 }), false);
});

test('reorders and edits draft guidance without mutating prior state', () => {
  const items = [{ id: 'a', guidance: '先读' }, { id: 'b', guidance: '讨论' }];
  const moved = moveCommunityDraft(items, 1, -1);
  assert.equal(moved[0].id, 'b');
  assert.equal(items[0].id, 'a');
  const edited = editCommunityDraft(moved, 0, '一起讨论');
  assert.equal(edited[0].guidance, '一起讨论');
  assert.equal(moved[0].guidance, '讨论');
  assert.equal(moveCommunityDraft(items, 0, -1), items);
});

test('display accepts revoked placeholders without guidance', () => {
  const display = { version: 1, introduction: '一起读', items: [{ material: item, guidance: '先读' }, { material: null, guidance: '' }] };
  assert.equal(validCommunityDisplay(display), true);
  assert.equal(validCommunityDisplay({ ...display, items: [{ material: null, guidance: '旧引导' }] }), false);
  assert.equal(validCommunityDisplay({ ...display, version: -1 }), false);
  assert.equal(validCommunityDisplay({ ...display, privateMessages: [] }), false);
  for (const field of ['nickname', 'rank', 'tier', 'ticket', 'privateMessage']) {
    assert.equal(validCommunityDisplay({ ...display, items: [{ material: { ...item, [field]: 'private' }, guidance: '' }] }), false);
  }
});
