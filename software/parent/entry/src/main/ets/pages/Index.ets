import { HomeWelcomeMascot } from '../features/design/HomeWelcomeMascot';
import { ReadingCharacter } from '../features/design/ReadingCharacter';
import { DemoState, initialState, simulate, BOOKS, VERSIONS, validEndpoint, copyState } from '../features/demo/DemoState';
import { requestState } from '../features/demo/DemoService';
import { FormalDashboard } from '../features/formal/FormalDashboard';
import { ACCENT, INK, MUTED, PAPER, TINT } from '../features/design/Design';

const BG: string = PAPER;

@Entry
@Component
struct Index {
  @State formal: boolean = false;
  @State page: number = 0;
  @State state: DemoState = initialState();
  @State remote: boolean = false;
  @State base: string = 'http://127.0.0.1:8765';
  @State token: string = '';
  @State status: string = '本地模拟';
  @State message: string = '';
  @State selectedDay: number = -1;
  @State busy: boolean = false;
  @State settings: boolean = false;
  private connectedBase: string = '';
  private connectedToken: string = '';
  private timer: number = -1;
  private generation: number = 0;
  private active: boolean = false;

  aboutToAppear(): void {
    this.active = true;
    this.timer = setInterval(() => { this.tick(); }, 3000);
  }
  aboutToDisappear(): void {
    this.active = false;
    this.generation++;
    clearInterval(this.timer);
  }
  async tick(): Promise<void> {
    if (!this.active || this.busy) { return; }
    if (!this.remote) {
      if (this.state.phase === 'reading') {
        const s: DemoState = copyState(this.state);
        s.seconds += 3;
        this.state = s;
      }
      return;
    }
    const generation = this.generation;
    this.busy = true;
    try {
      const s = await requestState(this.connectedBase, this.connectedToken);
      if (this.active && generation === this.generation) {
        this.state = s;
        this.status = s.online ? '服务已连接' : '设备离线';
        if (this.message === '无法获取状态，请检查地址、令牌和网络后重试。') { this.message = ''; }
      }
    } catch (e) {
      if (generation === this.generation) { this.status = '连接失败'; this.message = '无法获取状态，请检查地址、令牌和网络后重试。'; }
    } finally { if (generation === this.generation) { this.busy = false; } }
  }
  async action(kind: string, value: string): Promise<void> {
    if (this.state.hardware || this.busy || (this.remote && (!this.state.online || this.status !== '服务已连接'))) { this.message = '当前状态不允许模拟操作'; return; }
    if (!this.remote) {
      this.state = simulate(this.state, kind, value);
      this.message = kind === 'finish' ? '阅读已完成，周报已更新' : '模拟操作已完成';
      return;
    }
    const generation = this.generation;
    this.busy = true;
    try {
      const s = await requestState(this.connectedBase, this.connectedToken, kind, kind === 'version' ? value : '', this.state.taskId);
      if (generation === this.generation && this.active) {
        this.state = s; this.status = s.online ? '服务已连接' : '设备离线'; this.message = '操作已完成';
      }
    } catch (e) {
      if (generation === this.generation) { this.message = '操作失败，请刷新状态后重试。'; this.status = '连接失败'; }
    } finally { if (generation === this.generation) { this.busy = false; } }
  }
  connect(): void {
    if (!validEndpoint(this.base) || !this.token.trim()) {
      this.message = '请输入 HTTPS 或本机 HTTP 地址及角色令牌'; return;
    }
    this.connectedBase = this.base; this.connectedToken = this.token.trim();
    this.generation++; this.busy = false; this.remote = true; this.state = initialState();
    const empty: DemoState = initialState();
    empty.online = false; empty.phase = 'idle'; empty.book = ''; empty.days = [0,0,0,0,0,0,0]; empty.total = 0;
    this.state = empty;
    this.status = '连接中'; this.settings = false; this.message = '';
    this.tick();
  }
  local(): void {
    this.generation++; this.busy = false; this.connectedToken = ''; this.token = ''; this.remote = false; this.state = initialState();
    this.status = '本地模拟'; this.settings = false; this.message = '';
  }
  fmt(n: number): string {
    const m: number = Math.floor(n / 60);
    const s: number = Math.floor(n % 60);
    return (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
  }
  duration(n: number): string {
    const seconds: number = Math.floor(n);
    const hours: number = Math.floor(seconds / 3600);
    const minutes: number = Math.floor((seconds % 3600) / 60);
    const rest: number = seconds % 60;
    return (hours > 0 ? hours + ' 小时 ' : '') + (minutes > 0 ? minutes + ' 分 ' : '') + rest + ' 秒';
  }
  maxDay(): number {
    let max: number = 1;
    this.state.days.forEach((n: number) => { max = Math.max(max, n); });
    return max;
  }
  phaseLabel(): string {
    if (this.state.phase === 'reading') { return '播放中'; }
    if (this.state.phase === 'finished') { return '已完成'; }
    return '待机';
  }
  @Builder
  Pill(label: string, color: string, bg: string) {
    Text(label).fontSize(12).fontColor(color).padding({ left: 10, right: 10, top: 4, bottom: 4 }).backgroundColor(bg).borderRadius(12)
  }
  @Builder
  CardTitle(title: string, label: string) {
    Row() {
      Text(title).fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
      Text(label).fontSize(12).fontColor(MUTED)
    }.width('100%')
  }
  @Builder
  Shortcut(icon: Resource, label: string, tint: string, target: number) {
    Column({ space: 4 }) {
      Image(icon).width(46).height(46).objectFit(ImageFit.Contain)
      Text(label).fontSize(14).fontWeight(FontWeight.Bold).fontColor(INK)
    }.layoutWeight(1).padding(9).backgroundColor(tint).borderRadius(18)
      .onClick(() => { if (target === 3) { this.formal = true; } else { this.page = target; } })
  }
  @Builder
  Home() {
    Column({ space: 12 }) {
      Stack({ alignContent: Alignment.TopStart }) {
        Image($r('app.media.home_garden')).width('100%').height(238).objectFit(ImageFit.Fill)
        Row() {
          Blank()
          HomeWelcomeMascot({ canvasSize: 220 })
        }.width('100%').position({ x: 6, y: 38 })
        Column({ space: 4 }) {
          Text(this.remote ? '一起读书吧！' : '你好，朵朵！').fontSize(23).fontWeight(FontWeight.Bolder).fontColor('#142744')
          Text('今天也一起读个\n好故事吧！').lineHeight(22).fontSize(15).fontColor('#23354C')
        }.alignItems(HorizontalAlign.Start).position({ x: 8, y: 16 })
        Row() {
          Blank()
          Text(this.state.online ? '设备在线' : '设备离线').fontSize(13).fontColor('#805519')
            .padding(7).backgroundColor('#FFF0B9').borderRadius(14)
        }.width('100%').padding(6)
      }.height(238).width('100%').clip(true)
      Column({ space: 8 }) {
        Row({ space: 10 }) {
          Image($r('app.media.nav_book')).width(38).height(38).padding(5).backgroundColor('#DBFADF').borderRadius(12)
          Column({ space: 7 }) {
            Text('本周阅读任务').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK)
            Progress({ value: this.state.completed, total: Math.max(1, this.state.total) })
              .width('100%').height(8).color('#43D52B').backgroundColor('#E5F4D8')
          }.layoutWeight(1).alignItems(HorizontalAlign.Start)
          Text(this.state.completed + '/' + this.state.total).fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK)
          Text('›').fontSize(24).fontColor(ACCENT).width(30).height(30).textAlign(TextAlign.Center).backgroundColor(TINT).borderRadius(15)
        }.width('100%')
        Text(this.state.book ? '《' + this.state.book + '》 · ' + this.phaseLabel() : '暂无阅读任务').fontSize(14).fontColor(MUTED)
      }.padding(14).width('100%').backgroundColor(Color.White).borderRadius(22).margin({ top: -25 })
        .shadow({ radius: 12, color: '#16649847', offsetY: 4 }).zIndex(2).onClick(() => { this.page = 2; })
      Row({ space: 8 }) {
        this.Shortcut($r('app.media.home_books'), '我的书架', '#E4F5FF', 1)
        this.Shortcut($r('app.media.home_checkin'), '阅读周报', '#FFF5CE', 2)
        this.Shortcut($r('app.media.home_chat'), '正式账号', '#E1FAF6', 3)
      }.width('100%')
      Column({ space: 10 }) {
        Row() {
          Text('阅读设备').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
          Text(this.phaseLabel()).fontSize(12).fontColor('#865017')
            .padding({ left: 10, right: 10, top: 4, bottom: 4 }).backgroundColor('#DDF7E5').borderRadius(12)
        }.width('100%')
        Text(this.state.book ? '《' + this.state.book + '》 · ' + this.state.version : '等待设备放绘本…')
          .fontSize(16).fontColor(INK).width('100%')
        Text('阅读时长 ' + this.fmt(this.state.seconds) + ' · 互动 ' + this.state.questions + ' 次')
          .fontSize(13).fontColor(MUTED).width('100%')
        Progress({ value: this.state.phase === 'finished' ? 100 : this.state.phase === 'reading' ? Math.min(96, 35 + this.state.seconds / 8) : 0, total: 100 })
          .color(ACCENT).height(8)
        if (this.state.phase === 'reading' && !this.state.hardware) {
          Row({ space: 5 }) {
            ForEach(VERSIONS, (v: string) => {
              Button(v).fontSize(12).layoutWeight(1).fontColor(this.state.version === v ? ACCENT : MUTED)
                .backgroundColor(this.state.version === v ? '#DDF7E5' : BG)
                .onClick(() => { this.action('version', v); })
            }, (v: string) => v)
          }.width('100%')
        }
        ForEach(this.state.events.slice(0, 2), (event: string) => {
          Text(event).fontSize(13).fontColor('#6B5844').backgroundColor('#FFF7E8').padding(10).borderRadius(10).width('100%')
        }, (event: string, index: number) => index + event)
      }.padding(16).backgroundColor(Color.White).borderRadius(18).width('100%')
      if (!this.state.hardware) {
        Row({ space: 8 }) {
          Button('模拟孩子提问').layoutWeight(1).backgroundColor('#DDF7E5').fontColor('#197B38')
            .enabled(this.state.phase === 'reading' && !this.busy)
            .onClick(() => { this.action('qa', ''); })
          Button('结束阅读').layoutWeight(1).backgroundColor(ACCENT)
            .enabled(this.state.phase === 'reading' && !this.busy)
            .onClick(() => { this.action('finish', ''); })
        }.width('100%')
        if (this.state.phase !== 'reading' && (!this.remote || this.state.online)) {
          Button('模拟刷书开始阅读').backgroundColor(ACCENT).width('100%')
            .onClick(() => { this.action('scan', this.state.book || BOOKS[0]); })
        }
      }
    }.width('100%')
  }
  @Builder
  BooksPage() {
    Column({ space: 12 }) {
      Stack({ alignContent: Alignment.BottomStart }) {
        Image($r('app.media.page_library')).width('100%').height(148).objectFit(ImageFit.Cover)
        Row() {
          Text(this.state.hardware ? '设备绘本' : '我的绘本库 · ' + BOOKS.length + ' 本')
            .fontSize(17).fontWeight(FontWeight.Bold).fontColor(INK).padding(10).backgroundColor('#F5FFFFFF').borderRadius(16)
          Blank()
        }.width('100%').padding(10)
      }.width('100%').height(148).borderRadius(22).clip(true)
      if (this.state.hardware) {
        Column({ space: 8 }) {
          Text(this.state.book || '暂无可用绘本').fontSize(16).fontColor(INK)
          Text(this.state.version ? '当前可用 · ' + this.state.version : '暂无可用版本').fontSize(13).fontColor(MUTED)
        }.alignItems(HorizontalAlign.Start).padding(16).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 }).width('100%')
      } else {
      Column() {
        ForEach(BOOKS, (book: string, i: number) => {
          Row({ space: 10 }) {
            Image(i === 0 ? $r('app.media.cover_0') : i === 1 ? $r('app.media.cover_1') :
              i === 2 ? $r('app.media.cover_2') : $r('app.media.cover_3'))
              .width(52).height(65).objectFit(ImageFit.Contain)
            Column({ space: 4 }) {
              Text(book).fontSize(16).fontColor(INK).fontWeight(FontWeight.Medium)
              Text(i === 3 ? '新绘本 · 待生成讲解内容' : '已绑定 · 支持多种讲解').fontSize(12).fontColor(MUTED)
            }.alignItems(HorizontalAlign.Start).layoutWeight(1)
            this.Pill(i === 3 ? '待审核' : '已绑定', i === 3 ? '#865017' : '#176744', i === 3 ? '#FFF8E1' : '#DFF0E5')
          }.width('100%').padding({ top: 12, bottom: 12 })
          .onClick(() => {
            if (i === 3) { this.message = '绘本尚未审核，不能播放'; }
            else if (this.remote) { this.message = '联调模式请在设备端选择绘本'; }
            else { this.action('scan', book); this.page = 0; }
          })
          Divider().color('#E1E9E3')
        }, (book: string) => book)
      }.padding({ left: 14, right: 14 }).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 }).width('100%')
      Button('＋ 扫一扫绑定新绘本').backgroundColor(ACCENT).width('100%')
        .onClick(() => { this.message = '贴标录入为演示入口，请在设备端完成实际绑定。'; })
      }
    }.width('100%')
  }
  @Builder
  WeekPage() {
    Column({ space: 12 }) {
      Stack() {
        Image($r('app.media.page_sky')).width('100%').height(128).objectFit(ImageFit.Cover)
        Row() {
          Column({ space: 5 }) {
            Text('本周共读').fontSize(14).fontColor('#285678')
            Text(this.duration(this.state.days.reduce((sum: number, v: number) => sum + v, 0)))
              .fontSize(19).fontWeight(FontWeight.Bolder).fontColor('#142744')
          }.alignItems(HorizontalAlign.Start).layoutWeight(1)
          ReadingCharacter({ variant: 2 })
        }.width('100%').padding(14)
      }.width('100%').height(128).borderRadius(22).clip(true)
      Column({ space: 10 }) {
        Row() {
          Text('本周阅读报告').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
          Text(this.state.phase === 'finished' ? '刚更新' : this.status).fontSize(12).fontColor(MUTED)
        }.width('100%')
        Row({ space: 6 }) {
          ForEach(this.state.days, (day: number, i: number) => {
            Column({ space: 5 }) {
              Blank()
              Column().width('75%').height(Math.max(2, day / this.maxDay() * 70))
                .backgroundColor(this.selectedDay === i ? '#FF9F43' : '#52D358').borderRadius(10)
              Text(['一','二','三','四','五','六','日'][i]).fontSize(12).fontColor(MUTED)
            }.height(100).layoutWeight(1).onClick(() => { this.selectedDay = i; })
          }, (day: number, i: number) => i + ':' + day + ':' + this.maxDay() + ':' + this.selectedDay)
        }.width('100%')
        Text(this.selectedDay >= 0 ? '周' + ['一','二','三','四','五','六','日'][this.selectedDay] + ' · ' + this.fmt(this.state.days[this.selectedDay]) : '点击柱形查看每天的阅读时长')
          .fontSize(13).fontColor(MUTED)
        Text('已完成 ' + this.state.completed + ' / ' + this.state.total).fontSize(14).fontColor(INK)
      }.padding(16).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 }).width('100%')
      Column({ space: 8 }) {
        Row({ space: 8 }) {
          Column({ space: 5 }) {
            Text('兴趣画像').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK).width('100%')
            Text(this.remote ? '当前协议未提供兴趣分类数据' : '自然科学 42%   童话故事 35%   动物 23%')
              .fontSize(14).fontColor(ACCENT).width('100%')
          }.alignItems(HorizontalAlign.Start).layoutWeight(1)
          Image($r('app.media.page_focus')).width(38).height(38)
        }.width('100%')
      }.padding(16).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 }).width('100%')
      Column({ space: 8 }) {
        Text('成长建议').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK).width('100%')
        Text(this.remote ? '暂无服务端建议' : '模拟建议 · 可尝试互动版故事，引导孩子复述。')
          .fontSize(14).fontColor(MUTED).width('100%')
      }.padding(16).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 }).width('100%')
    }.width('100%')
  }
  @Builder
  SettingsPage() {
    Column({ space: 12 }) {
      Row({ space: 10 }) {
        Image($r('app.media.page_settings')).width(40).height(40)
        Text('联调设置').fontSize(21).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
      }.width('100%').padding(12).backgroundColor('#EAF6FF').borderRadius(18)
      Text('使用 HTTPS，或通过端口映射访问本机 HTTP。令牌仅保留在当前运行期间。').fontSize(14).fontColor(MUTED)
      TextInput({ text: this.base, placeholder: '服务基址' }).backgroundColor(PAPER).onChange((v: string) => { this.base = v.trim(); })
      TextInput({ text: this.token, placeholder: '家长角色令牌' }).backgroundColor(PAPER).type(InputType.Password)
        .onChange((v: string) => { this.token = v; })
      Button('连接服务').backgroundColor(ACCENT).width('100%').onClick(() => { this.connect(); })
      Button('使用本地模拟').backgroundColor('#DDF7E5').fontColor('#197B38').width('100%').onClick(() => { this.local(); })
      Button('返回').backgroundColor(BG).fontColor(INK).width('100%').onClick(() => { this.settings = false; this.message = ''; })
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  build() {
    if (this.formal) {
      FormalDashboard({ role: 'parent', onClose: () => { this.formal = false; } })
    } else {
    Column() {
      Row() {
        Text(this.settings ? '连接设置' : ['阅读星球', '绘本馆', '阅读成长'][this.page]).fontSize(24).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
        Text(this.state.hardware ? '真机只读' : this.status).fontSize(12).fontColor(MUTED)
        Button(this.settings ? '返回' : '连接设置').fontSize(13).height(34).margin({ left: 8 }).backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.settings = !this.settings; this.message = ''; })
      }.width('100%').padding(16).backgroundColor(Color.White)
      Scroll() {
        Column({ space: 10 }) {
          if (this.message) {
            Text(this.message).fontSize(13).fontColor('#87501A').backgroundColor('#FFF8E1').padding(10).borderRadius(10).width('100%')
          }
          if (this.settings) { this.SettingsPage() }
          else if (this.page === 0) { this.Home() }
          else if (this.page === 1) { this.BooksPage() }
          else { this.WeekPage() }
        }.width('100%').padding(14)
      }.layoutWeight(1).width('100%').align(Alignment.TopStart).scrollBar(BarState.Auto)
      Row() {
        ForEach(['首页','绘本库','周报'], (label: string, i: number) => {
          Column({ space: 2 }) {
            Image(i === 0 ? $r('app.media.nav_home') : i === 1 ? $r('app.media.nav_book') : $r('app.media.nav_growth'))
              .width(28).height(28).objectFit(ImageFit.Contain).opacity(this.page === i ? 1 : 0.55)
            Text(label).fontSize(12).fontColor(this.page === i ? ACCENT : MUTED)
              .fontWeight(this.page === i ? FontWeight.Bold : FontWeight.Normal)
          }.layoutWeight(1).padding(8).backgroundColor(this.page === i ? TINT : Color.White).borderRadius(12)
            .onClick(() => { this.page = i; this.settings = false; this.message = ''; })
        }, (label: string) => label)
      }.width('100%').backgroundColor(Color.White)
    }.width('100%').height('100%').backgroundColor(BG)
    }
  }
}
