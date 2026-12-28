import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const dir = mkdtempSync(join(tmpdir(), 'beside-week-'));
process.on('exit', () => rmSync(dir, { recursive: true, force: true }));
writeFileSync(join(dir, 'week.ts'), readFileSync(new URL(
  '../software/parent/entry/src/main/ets/features/formal/WeekComparison.ets', import.meta.url), 'utf8'));
const { shiftWeek, categoryName, trendText, percentText } = await import(pathToFileURL(join(dir, 'week.ts')).href);

test('跨年周切换并拒绝无效日期', () => {
  assert.equal(shiftWeek('2026-12-28', 1), '2027-01-04');
  assert.equal(shiftWeek('2027-01-04', -1), '2026-12-28');
  assert.equal(shiftWeek('2026-12-29', 1), '');
  assert.equal(shiftWeek('2026-02-30', 1), '');
});

test('分类与趋势如实显示无基准及百分点', () => {
  assert.equal(categoryName('science'), '科学');
  assert.equal(categoryName('unclassified'), '未分类');
  assert.equal(trendText('unknown', null), '数据不足，暂不比较');
  assert.equal(trendText('up', 12.5), '上升 12.5 个百分点');
  assert.equal(trendText('down', -2), '下降 2.0 个百分点');
  assert.equal(trendText('flat', 0), '持平');
  assert.equal(percentText(null), '无记录');
  assert.equal(percentText(0), '0.0%');
});
