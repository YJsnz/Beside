import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-simulation-'));
const file = join(dir, 'SimulationState.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/SimulationState.ets', import.meta.url), file);
const { validSimulationResult } = await import(pathToFileURL(file).href);
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));

const item = { simulated: true, segmentId: 's1', question: '船去哪了？', referenceAnswer: '漂走了。' };
test('仅展示当前段落带模拟标记的完整结果', () => {
  assert.equal(validSimulationResult({ simulated: true, items: [item] }, 's1'), true);
  assert.equal(validSimulationResult({ simulated: true, items: [item] }, 's2'), false);
  assert.equal(validSimulationResult({ simulated: false, items: [item] }, 's1'), false);
  assert.equal(validSimulationResult({ simulated: true, items: [{ ...item, simulated: false }] }, 's1'), false);
  assert.equal(validSimulationResult({ simulated: true, items: [{ ...item, referenceAnswer: '' }] }, 's1'), false);
  assert.equal(validSimulationResult({ simulated: true, items: [] }, 's1'), false);
});
