import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-selection-'));
const file = join(dir, 'Selection.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/Selection.ets', import.meta.url), file);
const { selectionIndex, sameTimelineChild } = await import(pathToFileURL(file).href);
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

test('时间线响应只进入仍在显示的同一孩子', async () => {
  assert.equal(sameTimelineChild(true, 'a', 'a'), true);
  assert.equal(sameTimelineChild(true, 'b', 'a'), false);
  assert.equal(sameTimelineChild(true, '', 'a'), false);
  assert.equal(sameTimelineChild(false, 'a', 'a'), false);
  let selected = 'a';
  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const apply = async () => {
    const owner = await response;
    return sameTimelineChild(true, selected, owner);
  };
  const pending = apply();
  selected = 'b';
  finish('a');
  assert.equal(await pending, false);
});
