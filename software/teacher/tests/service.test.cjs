const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
let ts;
try { ts = require('typescript'); }
catch { ts = require(process.env.TYPESCRIPT_PATH || 'D:/DevEco Studio/tools/hvigor/hvigor/node_modules/typescript'); }
const source = fs.readFileSync(path.join(__dirname, '../entry/src/main/ets/services/TeacherService.ets'), 'utf8');
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
let response;
let calls = [];
let destroyed = 0;
const network = {
  http: {
    RequestMethod: { GET: 'GET', POST: 'POST' },
    createHttp() {
      return {
        async request(url, options) { calls.push({ url, options }); return response; },
        destroy() { destroyed++; }
      };
    }
  }
};
const mod = { exports: {} };
class FixedDate extends Date {
  static now() { return 123456; }
}
vm.runInNewContext(js, { module: mod, exports: mod.exports, require: () => network, Date: FixedDate, Error, JSON });
const { TeacherService, DemoState, DemoAction } = mod.exports;

test('only approved books and secure addresses are accepted', () => {
  assert.equal(TeacherService.allowedBook('池塘纸船'), true);
  assert.equal(TeacherService.allowedBook('大象巴巴'), false);
  assert.equal(TeacherService.validAddress('http://127.0.0.1:8765'), true);
  assert.equal(TeacherService.validAddress('https://example.org'), true);
  assert.equal(TeacherService.validAddress('http://example.org'), false);
  assert.equal(TeacherService.validAddress('https://user@example.org'), false);
});

test('local publication, reading, question and completion are ordered', () => {
  const service = new TeacherService();
  let state = new DemoState();
  assert.throws(() => service.publishLocal(state, '大象巴巴'));
  state.hardware = true;
  assert.throws(() => service.publishLocal(state, '月亮晚安'));
  state = service.publishLocal(state, '池塘纸船');
  assert.equal(state.phase, 'assigned');
  assert.throws(() => service.publishLocal(state, '池塘纸船'));
  state = service.advanceLocal(state);
  assert.equal(state.phase, 'reading');
  state = service.advanceLocal(state);
  assert.equal(state.questions, 1);
  state = service.advanceLocal(state);
  assert.equal(state.phase, 'finished');
  assert.equal(state.completed, 1);
  assert.equal(state.days[0], state.seconds);
  assert.equal(state.events.length, 4);
  assert.throws(() => service.advanceLocal(state));
  const previousTask = state.taskId;
  state = service.publishLocal(state, '池塘纸船');
  assert.equal(state.phase, 'assigned');
  assert.notEqual(state.taskId, previousTask);
  assert.equal(state.completed, 0);
  assert.equal(state.questions, 0);
  assert.throws(() => service.publishLocal(state, '池塘纸船'));
});

test('network requests carry bearer and action, validate response and release client', async () => {
  const service = new TeacherService();
  response = { responseCode: 200, result: JSON.stringify(new DemoState()) };
  const action = new DemoAction();
  action.action = 'publish';
  action.value = '池塘纸船';
  await service.request('http://127.0.0.1:8765', 'test-token', action);
  const call = calls[calls.length - 1];
  assert.equal(call.url, 'http://127.0.0.1:8765/demo/action');
  assert.equal(call.options.header.Authorization, 'Bearer test-token');
  assert.equal(JSON.parse(call.options.extraData).action, 'publish');
  const before = destroyed;
  response = { responseCode: 403, result: '{}' };
  await assert.rejects(service.request('http://127.0.0.1:8765', 'test-token'));
  assert.equal(destroyed, before + 1);
  response = { responseCode: 200, result: '{}' };
  await assert.rejects(service.request('http://127.0.0.1:8765', 'test-token'));
  await assert.rejects(service.request('http://example.org', 'test-token'));
});
