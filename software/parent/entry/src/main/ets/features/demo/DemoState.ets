export interface DemoState {
  online: boolean;
  book: string;
  phase: string;
  seconds: number;
  questions: number;
  events: string[];
  days: number[];
  completed: number;
  total: number;
  version: string;
  taskId: string;
  hardware: boolean;
}

export const BOOKS: string[] = ['池塘纸船', '月亮晚安', '好饿的毛毛虫', '大象巴巴'];
export const VERSIONS: string[] = ['童话版', '科普版', '互动版'];

export function initialState(): DemoState {
  return { online: true, book: '池塘纸船', phase: 'assigned', seconds: 0, questions: 0,
    events: [], days: [1080, 1920, 1440, 2460, 1680, 2820, 2160], completed: 0,
    total: 1, version: '童话版', taskId: 'local-1', hardware: false };
}

export function copyState(old: DemoState): DemoState {
  return { online: old.online, book: old.book, phase: old.phase, seconds: old.seconds,
    questions: old.questions, events: old.events.slice(), days: old.days.slice(),
    completed: old.completed, total: old.total, version: old.version, taskId: old.taskId, hardware: old.hardware };
}

export function simulate(old: DemoState, action: string, value: string): DemoState {
  if (old.hardware) { return old; }
  const s: DemoState = copyState(old);
  if (action === 'scan' && BOOKS.slice(0, 3).includes(value)) {
    s.book = value; s.phase = 'reading'; s.seconds = 0; s.questions = 0;
    s.version = '童话版'; s.taskId = 'local-' + Date.now();
    s.events.unshift('开始阅读《' + value + '》');
  } else if (action === 'version' && s.phase === 'reading' && VERSIONS.includes(value)) {
    s.version = value; s.events.unshift('切换为' + value);
  } else if (action === 'qa' && s.phase === 'reading') {
    s.questions++;
    let answer: string = '孩子可以结合图画说说自己的发现。';
    if (s.book === '池塘纸船') { answer = '风可以推着纸船前进。'; }
    else if (s.book === '月亮晚安') { answer = '月亮被太阳照亮的部分看起来会变化。'; }
    else if (s.book === '好饿的毛毛虫') { answer = '毛毛虫长大需要吃食物。'; }
    s.events.unshift('孩子提问 · ' + s.book + ' · ' + answer + '（模拟）');
  } else if (action === 'finish' && s.phase === 'reading') {
    s.phase = 'finished'; s.completed = 1; s.days[(new Date().getDay() + 6) % 7] += s.seconds;
    s.events.unshift('《' + s.book + '》阅读完成');
  }
  s.events = s.events.slice(0, 20);
  return s;
}

export function validEndpoint(url: string): boolean {
  return /^https:\/\/[a-zA-Z0-9.-]+(:[0-9]+)?$/.test(url) ||
    /^http:\/\/(127\.0\.0\.1|localhost|\[::1\])(:[0-9]+)?$/.test(url);
}

export function validate(data: string): DemoState {
  const s = JSON.parse(data) as DemoState;
  if (!s || typeof s.online !== 'boolean' || typeof s.hardware !== 'boolean' ||
    typeof s.book !== 'string' || typeof s.phase !== 'string' ||
    !['idle', 'assigned', 'reading', 'finished'].includes(s.phase) ||
    typeof s.seconds !== 'number' || s.seconds < 0 || typeof s.questions !== 'number' ||
    typeof s.completed !== 'number' || typeof s.total !== 'number' ||
    typeof s.version !== 'string' || typeof s.taskId !== 'string' ||
    !Array.isArray(s.events) || !Array.isArray(s.days) || s.days.length !== 7 ||
    s.days.some((n: number) => typeof n !== 'number' || n < 0) ||
    s.events.some((e: string) => typeof e !== 'string')) {
    throw new Error('服务返回的数据格式无效');
  }
  return s;
}
