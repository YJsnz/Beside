import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-position-'));
const file = join(dir, 'position.ts');
writeFileSync(file, readFileSync(new URL('../software/parent/entry/src/main/ets/features/formal/AssistantPosition.ets', import.meta.url), 'utf8'));
const { captureAssistantPosition, restoreAssistantPosition } = await import(pathToFileURL(file).href);
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));

test('详情返回保留轮次、滚动位置和未发送草稿', () => {
  const saved = captureAssistantPosition('session-a', 17, 1342.5, '还没发的问题', 'pack-a', 806);
  assert.deepEqual(restoreAssistantPosition(saved, 'session-a'), saved);
  assert.equal(saved.sequence, 17);
  assert.equal(saved.offset, 1342.5);
  assert.equal(saved.pageOffset, 806);
  assert.equal(saved.draft, '还没发的问题');
  assert.equal(saved.packId, 'pack-a');
  assert.equal(restoreAssistantPosition(saved, 'session-b'), null);
  assert.equal(restoreAssistantPosition(saved, ''), null);
  assert.equal(captureAssistantPosition('a', 1, NaN, '', '').offset, 0);
});
