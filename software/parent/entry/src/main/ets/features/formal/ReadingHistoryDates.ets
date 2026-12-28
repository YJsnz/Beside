/** History dates follow the UTC day boundaries used by the service. */
export function historyDate(now: Date, offset: number = 0): string {
  const date = new Date(now.getTime() + offset * 86400000);
  return date.toISOString().slice(0, 10);
}

export function validHistoryRange(first: string, last: string): boolean {
  const valid = (value: string): boolean => {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value < '1970-01-01' || value > '9998-12-31') {
      return false;
    }
    const date = new Date(value + 'T00:00:00Z');
    return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
  };
  return valid(first) && valid(last) && first <= last;
}
