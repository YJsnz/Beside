import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const root = new URL('../', import.meta.url);
const canonical = readFileSync(new URL('software/shared/src/main/ets/session/SessionStore.ets', root), 'utf8');
for (const role of ['parent', 'teacher']) {
  const copy = readFileSync(new URL('software/' + role + '/entry/src/main/ets/services/SessionStore.ets', root), 'utf8');
  assert.equal(copy, canonical, role + ' 会话存储须与共享版本一致');
}
const dir = mkdtempSync(join(tmpdir(), 'beside-session-'));
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));
writeFileSync(join(dir, 'store.ts'), canonical.replace(/^import .*;\r?\n/gm, '')
  .replace(/^/, "import { asset, util } from './mock.mjs';\n"));
writeFileSync(join(dir, 'mock.mjs'), `
const rows = new Map();
const key = q => Buffer.from(q.get('alias')).toString();
const missing = () => { throw Object.assign(new Error('missing'), { code: 24000002 }); };
export const util = { TextEncoder: class { encodeInto(s) { return new TextEncoder().encode(s); } },
  TextDecoder: class { decodeToString(b) { return new TextDecoder().decode(b); } } };
export const asset = {
  Tag: { ALIAS: 'alias', SECRET: 'secret', RETURN_TYPE: 'return', ACCESSIBILITY: 'access' },
  ReturnType: { ALL: 0 }, Accessibility: { DEVICE_UNLOCKED: 2 },
  async query(q) { const row = rows.get(key(q)); return row ? [new Map(row)] : []; },
  async update(q, a) { const row = rows.get(key(q)); if (!row) missing(); for (const [k,v] of a) row.set(k,v); },
  async add(a) { rows.set(key(a), new Map(a)); },
  async remove(q) { if (!rows.delete(key(q))) missing(); }
};`);
const store = await import(pathToFileURL(join(dir, 'store.ts')).href);

test('两种角色分别保存、更新和退出', async () => {
  const parent = Object.assign(new store.StoredSession(), { role: 'parent', endpoint: 'https://parent.test', token: 'A'.repeat(43) });
  const teacher = Object.assign(new store.StoredSession(), { role: 'teacher', endpoint: 'https://teacher.test', token: 'B'.repeat(43) });
  await store.saveSession(parent); await store.saveSession(teacher);
  assert.equal((await store.readSession('parent')).token, parent.token);
  parent.token = 'C'.repeat(43); await store.saveSession(parent);
  await store.clearSession('parent');
  assert.equal(await store.readSession('parent'), null);
  assert.equal((await store.readSession('teacher')).token, teacher.token);
  await store.clearSession('teacher');
});
