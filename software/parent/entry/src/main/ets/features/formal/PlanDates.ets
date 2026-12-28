/** 家庭计划日期使用本地日历，提交格式与服务端一致。 */
export function localPlanDate(now: Date): string {
  const year = now.getFullYear().toString().padStart(4, '0');
  const month = (now.getMonth() + 1).toString().padStart(2, '0');
  const day = now.getDate().toString().padStart(2, '0');
  return year + '-' + month + '-' + day;
}

export function validPlanDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) { return false; }
  const parsed = new Date(value + 'T00:00:00Z');
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

export function validPlanRange(start: string, end: string): boolean {
  return validPlanDate(start) && validPlanDate(end) && start <= end;
}

export class PlanBody {
  pack_id: string = '';
  segment_ids: string[] = [];
  start_date: string = '';
  end_date: string = '';
}

export function buildPlanBody(pack: string, segments: string[], start: string, end: string): PlanBody {
  if (!pack || segments.length === 0 || !validPlanRange(start, end)) {
    throw new Error('计划绘本或日期无效');
  }
  const body = new PlanBody();
  body.pack_id = pack;
  body.segment_ids = segments.slice();
  body.start_date = start;
  body.end_date = end;
  return body;
}
