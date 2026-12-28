import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-parent-test-'));
const file = join(dir, 'DemoState.ts');
copyFileSync(new URL('../entry/src/main/ets/features/demo/DemoState.ets', import.meta.url), file);
const { initialState, simulate, validEndpoint, validate } = await import(pathToFileURL(file).href);
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));

test('离线刷书、切换讲解、提问、结束更新周报', () => {
  const initial = initialState();
  const reading = simulate(initial, 'scan', '池塘纸船');
  assert.equal(initial.phase, 'assigned');
  assert.equal(reading.phase, 'reading');
  const version = simulate(reading, 'version', '科普版');
  assert.equal(version.version, '科普版');
  const qa = simulate(version, 'qa', '');
  assert.equal(qa.questions, 1);
  const finished = simulate({ ...qa, seconds: 60 }, 'finish', '');
  assert.equal(finished.phase, 'finished');
  assert.equal(finished.completed, 1);
  assert.equal(finished.days.reduce((a,b) => a+b, 0), initial.days.reduce((a,b) => a+b, 0) + 60);
  assert.equal(simulate(finished, 'finish', '').completed, 1);
});
test('未审核绘本、无阅读提问和真机模拟操作被拒绝', () => {
  const initial = initialState();
  assert.equal(simulate(initial, 'scan', '大象巴巴').phase, 'assigned');
  assert.equal(simulate(initial, 'qa', '').questions, 0);
  const hardware = { ...initial, hardware: true };
  assert.deepEqual(simulate(hardware, 'scan', '月亮晚安'), hardware);
});
test('联调地址和状态校验', () => {
  for (const url of ['https://example.org', 'http://127.0.0.1:8765', 'http://localhost:8765']) assert.equal(validEndpoint(url), true);
  for (const url of ['http://example.org', 'http://127.0.0.1.evil.org', 'https://user@example.org', 'https://example.org/path']) assert.equal(validEndpoint(url), false);
  assert.equal(validate(JSON.stringify(initialState())).days.length, 7);
  assert.throws(() => validate(JSON.stringify({ ...initialState(), days: [1] })));
  assert.throws(() => validate(JSON.stringify({ ...initialState(), phase: 'unknown' })));
});
