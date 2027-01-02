import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, unlinkSync, rmdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-message-access-'));
const file = join(dir, 'MessageAccessState.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/MessageAccessState.ets', import.meta.url), file);
const { messageAccessOptions } = await import(pathToFileURL(file).href);
process.on('exit', () => { unlinkSync(file); rmdirSync(dir); });

test('社交账号和短信分别显示缺少的接入条件', () => {
  const options = messageAccessOptions();
  assert.deepEqual(options.map(item => item.kind), ['social', 'sms']);
  assert.match(options[0].reason, /未.*接入/);
  assert.match(options[1].reason, /未.*权限/);
});

test('调用方修改展示数据不会改变下次读取的默认状态', () => {
  const options = messageAccessOptions();
  options[0].reason = '';
  options.pop();
  assert.equal(messageAccessOptions().length, 2);
  assert.ok(messageAccessOptions()[0].reason);
});
