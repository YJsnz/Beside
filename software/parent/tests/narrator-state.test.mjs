import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, unlinkSync, rmdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-narrator-'));
const file = join(dir, 'NarratorState.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/NarratorState.ets', import.meta.url), file);
const { canConfirmNarrator, canRecordNarrator, currentNarratorResponse } = await import(pathToFileURL(file).href);
process.on('exit', () => { unlinkSync(file); rmdirSync(dir); });

test('只有声音本人可确认，确认后才可录制', () => {
  assert.equal(canConfirmNarrator(true, 'pending'), true);
  assert.equal(canConfirmNarrator(false, 'pending'), false);
  for (const status of ['pending', 'revoked', 'unknown']) {
    assert.equal(canRecordNarrator(true, status, false), false);
  }
  assert.equal(canRecordNarrator(false, 'confirmed', false), false);
  assert.equal(canRecordNarrator(true, 'confirmed', true), false);
  assert.equal(canRecordNarrator(true, 'confirmed', false), true);
});

test('切换孩子或退到后台后丢弃迟到的许可和录音', () => {
  assert.equal(currentNarratorResponse(true, true, 2, 2), true);
  assert.equal(currentNarratorResponse(true, true, 3, 2), false);
  assert.equal(currentNarratorResponse(true, false, 2, 2), false);
  assert.equal(currentNarratorResponse(false, true, 2, 2), false);
});
