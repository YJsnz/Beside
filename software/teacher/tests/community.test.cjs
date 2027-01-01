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
const { validCommunityPage } = mod.exports;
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
