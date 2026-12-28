import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, copyFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-plan-dates-'));
const file = join(dir, 'PlanDates.ts');
copyFileSync(new URL('../entry/src/main/ets/features/formal/PlanDates.ets', import.meta.url), file);
const { buildPlanBody, localPlanDate, validPlanDate, validPlanRange } = await import(pathToFileURL(file).href);
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));

test('使用本地日历生成计划日期', () => {
  assert.equal(localPlanDate(new Date(2028, 1, 29, 23, 59)), '2028-02-29');
});

test('提交所选绘本、页段和日期并拒绝无效计划', () => {
  const segments = ['s1', 's2'];
  const body = buildPlanBody('pack', segments, '2028-02-29', '2028-03-02');
  segments.push('s3');
  assert.deepEqual({ ...body }, { pack_id: 'pack', segment_ids: ['s1', 's2'],
    start_date: '2028-02-29', end_date: '2028-03-02' });
  assert.throws(() => buildPlanBody('pack', [], '2028-02-29', '2028-03-02'));
  assert.throws(() => buildPlanBody('pack', ['s1'], '2028-03-02', '2028-02-29'));
});

test('校验真实日期和计划顺序', () => {
  assert.equal(validPlanDate('2028-02-29'), true);
  for (const date of ['2027-02-29', '2028-04-31', '2028-13-01', '2028-2-01', '', '0000-01-01']) {
    assert.equal(validPlanDate(date), false);
  }
  assert.equal(validPlanRange('2028-02-29', '2028-03-02'), true);
  assert.equal(validPlanRange('2028-02-29', '2028-02-29'), true);
  assert.equal(validPlanRange('2028-03-02', '2028-02-29'), false);
});
