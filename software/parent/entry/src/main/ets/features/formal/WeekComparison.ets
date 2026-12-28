/** 分类报告按 UTC 周一切换。 */
export function shiftWeek(week: string, offset: number): string {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(week) || !Number.isInteger(offset)) { return ''; }
  const date = new Date(week + 'T00:00:00Z');
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== week || date.getUTCDay() !== 1) { return ''; }
  date.setUTCDate(date.getUTCDate() + offset * 7);
  return date.toISOString().slice(0, 10);
}

export function categoryName(category: string): string {
  switch (category) {
    case 'fiction': return '故事';
    case 'science': return '科学';
    case 'nature': return '自然';
    case 'life': return '生活';
    case 'history': return '历史';
    case 'poetry': return '诗歌';
    case 'other': return '其他';
    default: return '未分类';
  }
}

export function trendText(trend: string, delta: number | null): string {
  if (delta === null || trend === 'unknown') { return '数据不足，暂不比较'; }
  if (trend === 'up') { return '上升 ' + Math.abs(delta).toFixed(1) + ' 个百分点'; }
  if (trend === 'down') { return '下降 ' + Math.abs(delta).toFixed(1) + ' 个百分点'; }
  return '持平';
}

export function percentText(value: number | null): string {
  return value === null ? '无记录' : value.toFixed(1) + '%';
}
