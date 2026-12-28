import { http } from '@kit.NetworkKit';

export class DemoState {
  online: boolean = false;
  book: string = '';
  phase: string = 'idle';
  seconds: number = 0;
  questions: number = 0;
  events: string[] = [];
  days: number[] = [0, 0, 0, 0, 0, 0, 0];
  completed: number = 0;
  total: number = 28;
  version: string = '';
  taskId: string = '';
  hardware: boolean = false;
}

export class DemoAction {
  action: string = '';
  value: string = '';
  taskId: string = '';
}

export class TeacherService {
  private static localSequence: number = 0;
  static allowedBook(book: string): boolean {
    return book === '池塘纸船' || book === '月亮晚安' || book === '好饿的毛毛虫';
  }

  static validAddress(address: string): boolean {
    // 明文仅允许通过设备端口转发的本机地址。
    return /^https:\/\/[A-Za-z0-9.-]+(:[0-9]+)?$/.test(address) ||
      /^http:\/\/(127\.0\.0\.1|localhost)(:[0-9]+)?$/.test(address);
  }

  static validState(s: DemoState): boolean {
    if (s === null || typeof s !== 'object') { return false; }
    return typeof s.online === 'boolean' && typeof s.book === 'string' &&
      ['idle', 'assigned', 'reading', 'finished'].indexOf(s.phase) >= 0 &&
      Array.isArray(s.events) && s.events.every((event: string) => typeof event === 'string') &&
      Array.isArray(s.days) && s.days.length === 7 &&
      s.days.every((day: number) => typeof day === 'number' && Number.isFinite(day) && day >= 0) &&
      typeof s.seconds === 'number' && Number.isFinite(s.seconds) && s.seconds >= 0 &&
      typeof s.questions === 'number' && Number.isFinite(s.questions) && s.questions >= 0 &&
      typeof s.completed === 'number' && typeof s.total === 'number' &&
      s.completed >= 0 && s.total > 0 && s.completed <= s.total &&
      typeof s.version === 'string' && typeof s.taskId === 'string' && typeof s.hardware === 'boolean';
  }

  async request(address: string, token: string, action?: DemoAction): Promise<DemoState> {
    if (!TeacherService.validAddress(address) || token.trim().length === 0) {
      throw new Error('请配置 HTTPS 或本机转发地址及教师令牌');
    }
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = {
        method: action ? http.RequestMethod.POST : http.RequestMethod.GET,
        header: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token },
        connectTimeout: 5000,
        readTimeout: 5000,
        extraData: action ? JSON.stringify(action) : ''
      };
      const result = await client.request(address + (action ? '/demo/action' : '/demo/state'), options);
      if (result.responseCode !== 200) {
        throw new Error('服务请求失败，状态码 ' + result.responseCode);
      }
      if (typeof result.result !== 'string') {
        throw new Error('服务响应格式错误');
      }
      const state = JSON.parse(result.result) as DemoState;
      if (!TeacherService.validState(state)) {
        throw new Error('服务状态格式错误');
      }
      return state;
    } finally {
      client.destroy();
    }
  }

  publishLocal(old: DemoState, book: string): DemoState {
    if (!TeacherService.allowedBook(book) || (old.hardware && book !== '池塘纸船')) {
      throw new Error('该绘本未获授权');
    }
    if (old.phase !== 'idle' && old.phase !== 'finished') {
      throw new Error('当前任务已发布，请勿重复提交');
    }
    const state = new DemoState();
    state.book = book;
    state.phase = 'assigned';
    TeacherService.localSequence += 1;
    state.taskId = 'local-' + Date.now().toString() + '-' + TeacherService.localSequence.toString();
    state.version = '1';
    state.online = true;
    state.events = ['任务发布《' + book + '》', ...old.events];
    return state;
  }

  advanceLocal(old: DemoState): DemoState {
    if (old.phase === 'idle' || old.phase === 'finished') {
      throw new Error('请先发布任务');
    }
    const state = JSON.parse(JSON.stringify(old)) as DemoState;
    if (state.phase === 'assigned') {
      state.phase = 'reading';
      state.events.unshift('朵朵开始阅读《' + state.book + '》');
    } else if (state.questions === 0) {
      state.questions = 1;
      state.seconds += 60;
      state.events.unshift('朵朵提问，已获得回答');
    } else {
      state.phase = 'finished';
      state.seconds += 60;
      state.completed = 1;
      state.events.unshift('朵朵完成阅读');
    }
    state.days[0] = state.seconds;
    return state;
  }
}
