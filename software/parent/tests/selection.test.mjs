import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-selection-'));
const file = join(dir, 'Selection.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/Selection.ets', import.meta.url), file);
const { selectionIndex } = await import(pathToFileURL(file).href);
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));

test('刷新重排后仍选择当前孩子，撤权后不保留旧索引', () => {
  assert.equal(selectionIndex(['b', 'a'], 'a'), 1);
  assert.equal(selectionIndex(['a', 'b'], 'b'), 1);
  assert.equal(selectionIndex(['a'], 'b'), 0);
  assert.equal(selectionIndex([], 'b'), 0);
});

test('迟到刷新按返回时的当前孩子恢复选择', async () => {
  let selected = 'a';
  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const apply = async () => {
    const ids = await response;
    return ids[selectionIndex(ids, selected)];
  };
  const pending = apply();
  selected = 'b';
  finish(['b', 'a']);
  assert.equal(await pending, 'b');
});
