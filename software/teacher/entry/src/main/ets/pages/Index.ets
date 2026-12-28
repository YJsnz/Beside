import { ReadingCharacter } from '../features/design/ReadingCharacter';
import { DemoAction, DemoState, TeacherService } from '../services/TeacherService';
import { FormalDashboard } from '../features/formal/FormalDashboard';
import { ACCENT, INK, MUTED, PAPER, TINT } from '../features/design/Design';

@Entry
@Component
struct Index {
  @State formal: boolean = false;
  @State snapshot: DemoState = new DemoState();
  @State selected: string = '池塘纸船';
  @State screen: string = 'board';
  @State confirm: boolean = false;
  @State choosing: boolean = false;
  @State connected: boolean = false;
  @State busy: boolean = false;
  @State local: boolean = true;
  @State address: string = 'http://127.0.0.1:8765';
  @State token: string = '';
  @State message: string = '';
  private service: TeacherService = new TeacherService();
  private timer: number = -1;
  private generation: number = 0;
  private reading: boolean = false;
  private activeAddress: string = '';
  private activeToken: string = '';
  private books: string[] = ['池塘纸船', '月亮晚安', '好饿的毛毛虫', '大象巴巴'];

  aboutToAppear(): void {
    this.snapshot.online = true;
    this.timer = setInterval(() => { this.poll(); }, 3000);
  }

  aboutToDisappear(): void {
    clearInterval(this.timer);
    this.generation++;
  }

  async poll(): Promise<void> {
    if (this.local || this.busy || this.reading) { return; }
    const current = this.generation;
    this.reading = true;
    try {
      const next = await this.service.request(this.activeAddress, this.activeToken);
      if (current === this.generation) {
        this.snapshot = next;
        this.connected = true;
        if (this.message === '正在连接服务' || this.message.startsWith('连接失败')) { this.message = ''; }
      }
    } catch (e) {
      if (current === this.generation) {
        this.connected = false;
        this.message = '连接失败，请检查地址、令牌和端口转发后重试';
      }
    } finally {
      this.reading = false;
    }
  }

  allowed(book: string): boolean {
    return TeacherService.allowedBook(book) && (!this.snapshot.hardware || book === '池塘纸船');
  }

  async publish(): Promise<void> {
    if (this.busy || !this.allowed(this.selected) ||
      (this.snapshot.phase !== 'idle' && this.snapshot.phase !== 'finished')) { return; }
    this.confirm = false;
    this.busy = true;
    const current = ++this.generation;
    try {
      if (this.local) {
        this.snapshot = this.service.publishLocal(this.snapshot, this.selected);
      } else {
        const action = new DemoAction();
        action.action = 'publish';
        action.value = this.selected;
        action.taskId = this.snapshot.taskId;
        const next = await this.service.request(this.activeAddress, this.activeToken, action);
        if (current !== this.generation) { return; }
        this.snapshot = next;
        this.connected = true;
      }
      this.message = '任务已发布';
    } catch (e) {
      if (current === this.generation) {
        this.connected = false;
        this.message = '发布失败，请刷新状态确认后再重试';
      }
    } finally {
      if (current === this.generation) { this.busy = false; }
    }
  }

  advance(): void {
    try {
      this.snapshot = this.service.advanceLocal(this.snapshot);
      this.message = '';
    } catch (e) {
      this.message = '请先发布任务';
    }
  }

  connect(): void {
    if (!TeacherService.validAddress(this.address) || this.token.trim().length === 0) {
      this.message = '请填写 HTTPS 或本机转发地址及教师令牌';
      return;
    }
    this.generation++;
    this.activeAddress = this.address;
    this.activeToken = this.token;
    this.busy = false;
    this.local = false;
    this.connected = false;
    this.snapshot = new DemoState();
    this.message = '正在连接服务';
    this.screen = 'board';
    this.poll();
  }

  phaseLabel(): string {
    if (this.snapshot.phase === 'assigned') { return '待阅读'; }
    if (this.snapshot.phase === 'reading') { return '阅读中'; }
    if (this.snapshot.phase === 'finished') { return '已完成'; }
    return '未开始';
  }

  rate(): number {
    return this.snapshot.total > 0 ? Math.floor(this.snapshot.completed * 100 / this.snapshot.total) : 0;
  }

  @Builder
  Pill(text: string, foreground: string, background: string) {
    Text(text).fontSize(12).fontColor(foreground).backgroundColor(background)
      .padding({ left: 10, right: 10, top: 4, bottom: 4 }).borderRadius(14)
  }

  @Builder
  Heading(title: string, suffix: string, color: string, background: string) {
    Row() {
      Text(title).fontSize(16).fontWeight(FontWeight.Bold).fontColor('#182032').layoutWeight(1)
      this.Pill(suffix, color, background)
    }.width('100%')
  }

  @Builder
  BookCard(book: string) {
    Row() {
      Image(book === '池塘纸船' ? $r('app.media.cover_0') : book === '月亮晚安' ? $r('app.media.cover_1') :
        book === '好饿的毛毛虫' ? $r('app.media.cover_2') : $r('app.media.cover_3'))
        .width(44).height(56).objectFit(ImageFit.Contain).margin({ right: 10 })
      Column({ space: 3 }) {
        Text('《' + book + '》').fontSize(15).fontColor('#182032')
        Text(this.allowed(book) ? '白名单已通过' : (book === '大象巴巴' ? '内容审核中' : '真机仅支持池塘纸船'))
          .fontSize(12).fontColor('#5C6578')
      }.alignItems(HorizontalAlign.Start).layoutWeight(1)
      if (book === this.selected) {
        Text('✓').fontSize(18).fontColor(ACCENT).fontWeight(FontWeight.Bold)
      }
    }.width('100%').padding(10).borderRadius(18)
      .backgroundColor(book === this.selected ? '#DDF7E5' : '#F4F8FD')
      .opacity(this.allowed(book) ? 1 : 0.55)
      .onClick(() => {
        if (this.snapshot.phase === 'idle' || this.snapshot.phase === 'finished') {
          this.selected = book; this.choosing = false;
        }
      })
  }

  @Builder
  PublishCard() {
    Column({ space: 10 }) {
      Row() {
        Text('发布本周阅读任务').fontSize(16).fontWeight(FontWeight.Bold).fontColor('#182032').layoutWeight(1)
        Text(this.snapshot.phase === 'idle' ? '未发布' : '已发布').fontSize(12)
          .fontColor(this.snapshot.phase === 'idle' ? '#865017' : '#176744')
          .backgroundColor(this.snapshot.phase === 'idle' ? '#FFF8E1' : '#DFF0E5')
          .padding({ left: 10, right: 10, top: 4, bottom: 4 }).borderRadius(14)
      }.width('100%')
      Button('《' + this.selected + '》  ▾').width('100%').height(42)
        .backgroundColor('#DDF7E5').fontColor('#197B38')
        .enabled(this.snapshot.phase === 'idle' || this.snapshot.phase === 'finished')
        .onClick(() => { this.choosing = !this.choosing; })
      if (this.choosing) {
        ForEach(this.books, (book: string) => { this.BookCard(book) }, (book: string) => book)
      }
      if (!TeacherService.allowedBook(this.selected) || (this.snapshot.hardware && this.selected !== '池塘纸船')) {
        Text(this.selected === '大象巴巴' ? '内容审核中，暂不可发布' : '真机联调仅支持池塘纸船')
          .fontSize(13).fontColor('#865017').width('100%')
      }
      Text(this.snapshot.hardware ? '讲解版本  童话' : '讲解版本  童话 · 科普 · 互动')
        .fontSize(13).fontColor('#5C6578').width('100%')
      Button(this.snapshot.phase === 'finished' ? '发布新任务' :
        this.snapshot.phase === 'idle' ? '发布任务到 ' + this.snapshot.total + ' 个家庭' : '✓ 已发布')
        .width('100%').height(44).backgroundColor('#197B38').fontColor('#FFFFFF')
        .enabled((this.snapshot.phase === 'idle' || this.snapshot.phase === 'finished') && TeacherService.allowedBook(this.selected) &&
          (!this.snapshot.hardware || this.selected === '池塘纸船') && !this.busy && (this.local || this.connected))
        .onClick(() => { this.confirm = true; })
    }.width('100%').padding(16).backgroundColor('#FFFFFF').borderRadius(22).shadow({ radius: 9, color: '#12649847', offsetY: 3 })
  }

  @Builder
  SampleKid(name: string, color: string) {
    Row({ space: 10 }) {
      Text(name.substring(0, 1)).width(34).height(34).textAlign(TextAlign.Center)
        .fontColor('#405467').backgroundColor(color).borderRadius(17)
      Column({ space: 3 }) {
        Text(name).fontSize(15).fontColor('#182032')
        Text('等待阅读').fontSize(12).fontColor('#5C6578')
      }.alignItems(HorizontalAlign.Start).layoutWeight(1)
      this.Pill('待阅读', '#865017', '#FFF8E1')
    }.width('100%').padding({ top: 5, bottom: 5 })
  }

  @Builder
  BoardCard() {
    Column({ space: 10 }) {
      Row() {
        Text('班级完成看板').fontSize(16).fontWeight(FontWeight.Bold).fontColor('#182032').layoutWeight(1)
        Text('完成率 ' + Math.floor(this.snapshot.completed * 100 / this.snapshot.total) + '%')
          .fontSize(12).fontColor('#176744').backgroundColor('#DFF0E5')
          .padding({ left: 10, right: 10, top: 4, bottom: 4 }).borderRadius(14)
      }.width('100%')
      Row() {
        Row().width(Math.floor(this.snapshot.completed * 100 / this.snapshot.total) + '%')
          .height(9).borderRadius(5).backgroundColor('#43D52B')
      }.width('100%').height(9).borderRadius(5).backgroundColor('#E1E9E3')
      Text('已完成 ' + this.snapshot.completed + ' / ' + this.snapshot.total + ' 个家庭')
        .fontSize(13).fontColor('#5C6578').width('100%')
      Row({ space: 10 }) {
        Text(this.local ? '朵' : '阅').fontSize(17).fontColor('#865017').backgroundColor('#DDF7E5').width(36).height(36)
          .textAlign(TextAlign.Center).borderRadius(18)
        Column({ space: 3 }) {
          Text(this.local ? '朵朵' : '任务阅读状态').fontSize(15).fontColor('#182032')
          Text(this.snapshot.book.length > 0 ? '《' + this.snapshot.book + '》' : '等待任务发布')
            .fontSize(12).fontColor('#5C6578')
        }.alignItems(HorizontalAlign.Start).layoutWeight(1)
        Text(this.snapshot.phase === 'assigned' ? '待阅读' :
          this.snapshot.phase === 'reading' ? '阅读中' :
          this.snapshot.phase === 'finished' ? '已完成' : '未开始')
          .fontSize(12).fontColor('#197B38').backgroundColor('#DDF7E5')
          .padding({ left: 10, right: 10, top: 4, bottom: 4 }).borderRadius(14)
      }.width('100%').padding({ top: 8, bottom: 4 })
      Text('累计 ' + (this.snapshot.seconds < 60 ? this.snapshot.seconds + ' 秒' :
        Math.floor(this.snapshot.seconds / 60) + ' 分 ' + this.snapshot.seconds % 60 + ' 秒') +
        ' · 提问 ' + this.snapshot.questions + ' 次')
        .fontSize(13).fontColor('#5C6578').width('100%')
      if (this.local) {
        ForEach(['乐乐', '果果', '豆豆', '悠悠'], (name: string, index: number) => {
          Divider().color('#E1E9E3')
          this.SampleKid(name, index % 2 === 0 ? '#DDF7E5' : '#DFF0E5')
        }, (name: string) => name)
        Text('以上为本地演示名册').fontSize(11).fontColor('#5C6578').width('100%')
      }
    }.width('100%').padding(16).backgroundColor('#FFFFFF').borderRadius(22).shadow({ radius: 9, color: '#12649847', offsetY: 3 })
  }

  @Builder
  FeedCard() {
    Column({ space: 7 }) {
      Text('🔔 实时动态').fontSize(16).fontWeight(FontWeight.Bold).fontColor('#182032').width('100%')
      if (this.snapshot.events.length === 0) {
        Row({ space: 8 }) {
          Text('暂无动态，等待任务发布…').fontSize(13).fontColor('#5C6578').layoutWeight(1)
          ReadingCharacter({ variant: 1, compact: true })
        }.width('100%')
      } else {
        ForEach(this.snapshot.events.slice(0, 6), (event: string, index: number) => {
          Text(event).fontSize(13).fontColor('#5C6578').width('100%').padding({ top: 6, bottom: 6 })
          Divider().color('#E1E9E3')
        }, (event: string, index: number) => index.toString() + event)
      }
    }.width('100%').padding(16).backgroundColor('#FFFFFF').borderRadius(22).shadow({ radius: 9, color: '#12649847', offsetY: 3 })
  }

  @Builder
  Settings() {
    Column({ space: 12 }) {
      Row({ space: 10 }) {
        Image($r('app.media.page_settings')).width(40).height(40)
        Text('联调设置').fontSize(21).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
      }.width('100%').padding(12).backgroundColor('#EAF6FF').borderRadius(18)
      Text('服务地址').fontSize(14).width('100%')
      TextInput({ text: this.address, placeholder: 'https://服务域名' }).backgroundColor(PAPER)
        .onChange((value: string) => { this.address = value.trim(); })
      Text('教师令牌（仅本次运行使用）').fontSize(14).width('100%')
      TextInput({ text: this.token, placeholder: '输入教师令牌' }).backgroundColor(PAPER).type(InputType.Password)
        .onChange((value: string) => { this.token = value; })
      Text('仅支持 HTTPS 或 127.0.0.1 / localhost 的 HTTP 端口转发。')
        .fontSize(13).fontColor('#5C6578').width('100%')
      Button('连接服务').width('100%').backgroundColor('#197B38').onClick(() => { this.connect(); })
      Button('使用本地模拟').width('100%').backgroundColor('#DDF7E5').fontColor('#197B38')
        .onClick(() => {
          this.generation++;
          this.busy = false;
          this.activeAddress = '';
          this.activeToken = '';
          this.local = true;
          this.choosing = false;
          this.connected = false;
          this.token = '';
          this.snapshot = new DemoState();
          this.snapshot.online = true;
          this.message = '已切换至本地模拟';
          this.screen = 'board';
        })
    }.width('100%').padding(16).backgroundColor('#FFFFFF').borderRadius(22).shadow({ radius: 9, color: '#12649847', offsetY: 3 })
  }

  build() {
    if (this.formal) {
      FormalDashboard({ role: 'teacher', onClose: () => { this.formal = false; } })
    } else {
    Stack() {
      Column() {
        Stack({ alignContent: Alignment.TopStart }) {
          Image($r('app.media.home_garden')).width('100%').height(190).objectFit(ImageFit.Fill)
          Row() {
            Blank()
            Image($r('app.media.character_teacher')).width('48%').height(170).objectFit(ImageFit.Contain)
          }.width('100%').position({ x: 0, y: 20 })
          Column({ space: 6 }) {
            Text(this.local ? '园丁班' : '班级阅读').fontSize(26).fontWeight(FontWeight.Bolder).fontColor('#142744')
            Text(this.local ? '王老师，您好！' : '教师工作台').fontSize(17).fontWeight(FontWeight.Bold).fontColor(INK)
            Text(this.local ? '本地模拟' : (this.connected ? '班级通道已连接' : '班级通道未连接')).fontSize(13).fontColor(MUTED)
            Row({ space: 5 }) {
              Button('正式账号').padding(7).fontSize(13).height(34).backgroundColor('#FFF0B9').fontColor('#805519')
                .onClick(() => { this.formal = true; })
              Button('设置').padding(7).height(34).fontSize(13).backgroundColor(Color.White).fontColor(ACCENT)
                .onClick(() => { this.screen = this.screen === 'settings' ? 'board' : 'settings'; })
            }
          }.alignItems(HorizontalAlign.Start).position({ x: 6, y: 9 })
        }.height(190).width('100%').clip(true)
        if (this.message.length > 0) {
          Text(this.message).fontSize(13).fontColor('#197B38').width('100%').padding(8)
        }
        Scroll() {
          Column({ space: 12 }) {
            if (this.screen === 'settings') {
              this.Settings()
            } else {
              if (this.local) {
                Text('模拟数据 · 讲解内容须经白名单审核').fontSize(12).fontColor('#865017')
                  .backgroundColor('#FFF8E1').borderRadius(12).padding(7).width('100%')
              }
              this.PublishCard()
              this.BoardCard()
              this.FeedCard()
              if (this.local && this.snapshot.phase !== 'idle' && this.snapshot.phase !== 'finished') {
                Button('模拟下一步').width('100%').backgroundColor('#DDF7E5').fontColor('#197B38')
                  .onClick(() => { this.advance(); })
              }
              if (!this.local && !this.connected) {
                Button('重新连接').width('100%').backgroundColor('#DDF7E5').fontColor('#197B38')
                  .onClick(() => { this.poll(); })
              }
            }
          }.width('100%').alignItems(HorizontalAlign.Start).justifyContent(FlexAlign.Start)
        }.layoutWeight(1).margin({ top: 12 }).scrollBar(BarState.Auto).align(Alignment.TopStart)
      }.width('100%').height('100%').constraintSize({ maxWidth: 680 }).padding(16).backgroundColor(PAPER)
      if (this.confirm) {
        Column().width('100%').height('100%').backgroundColor('#66142744').hitTestBehavior(HitTestMode.Block)
        Column({ space: 14 }) {
          Image($r('app.media.page_library')).width('100%').height(100).objectFit(ImageFit.Cover).borderRadius(18)
          Text('确认发布任务').fontSize(21).fontWeight(FontWeight.Bold).fontColor('#182032')
          Text('将《' + this.selected + '》发布到 ' + this.snapshot.total + ' 个家庭。' +
            (this.snapshot.hardware ? '真机使用童话版。' : '童话、科普和互动版本将一起发放。'))
            .fontSize(15).fontColor('#405467')
          Button('确认发布').width('100%').backgroundColor('#197B38').onClick(() => { this.publish(); })
          Button('返回修改').width('100%').backgroundColor('#DDF7E5').fontColor('#197B38')
            .onClick(() => { this.confirm = false; })
        }.width('86%').constraintSize({ maxWidth: 420 }).padding(20).backgroundColor('#FFFFFF').borderRadius(24)
      }
    }.width('100%').height('100%').backgroundColor('#F9FBF8')
    }
  }
}
