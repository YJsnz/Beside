import { http } from '@kit.NetworkKit';
import { common } from '@kit.AbilityKit';
import { ACCENT, INK, MUTED, TINT } from '../design/Design';
import { PracticeAudio } from './PracticeAudio';
import { canConfirmNarrator, canRecordNarrator, currentNarratorResponse } from './NarratorState';

class NarratorOwner { memberId: string = ''; isSelf: boolean = false; label: string = ''; }
class NarratorItem {
  id: string = ''; ownerMemberId: string = ''; isOwner: boolean = false; purpose: string = '';
  packIds: string[] = []; scopeSha256: string = ''; status: string = ''; sampleReady: boolean = false;
}
class NarratorPage { owners: NarratorOwner[] = []; items: NarratorItem[] = []; }
class NarratorRequest { ownerMemberId: string = ''; packIds: string[] = []; purpose: string = 'reading_narration'; }
class NarratorConfirm { scopeSha256: string = ''; }

@Component
export struct NarratorConsent {
  @Prop @Watch('scopeChanged') childId: string = '';
  @Prop @Watch('scopeChanged') foreground: boolean = true;
  @Prop endpoint: string = '';
  @Prop token: string = '';
  @Prop bookIds: string[] = [];
  @Prop bookTitles: string[] = [];
  @State page: NarratorPage = new NarratorPage();
  @State ownerId: string = '';
  @State bookId: string = '';
  @State target: string = '';
  @State ready: boolean = false;
  @State busy: boolean = false;
  @State message: string = '';
  private generation: number = 0;
  private draft: ArrayBuffer | null = null;
  private audio: PracticeAudio = new PracticeAudio();
  private active: boolean = false;

  aboutToAppear(): void { this.active = true; this.load(); }
  aboutToDisappear(): void { this.active = false; this.clear(); }
  scopeChanged(): void { this.clear(); if (this.active && this.foreground) { this.load(); } }
  clear(): void {
    this.generation++; this.audio.cancel(); this.draft = null; this.target = ''; this.ready = false;
    this.ownerId = ''; this.bookId = ''; this.page = new NarratorPage(); this.message = ''; this.busy = false;
  }
  path(): string { return '/v1/children/' + encodeURIComponent(this.childId) + '/narrator-consents'; }
  title(id: string): string {
    const index = this.bookIds.indexOf(id); return index >= 0 ? this.bookTitles[index] : id;
  }
  ownerLabel(id: string): string {
    const owner = this.page.owners.find((entry: NarratorOwner) => entry.memberId === id);
    return owner ? owner.label : '监护人';
  }
  statusLabel(status: string): string {
    return status === 'pending' ? '等待本人确认' : status === 'confirmed' ? '已确认' : '已撤回';
  }
  async request(path: string, method: http.RequestMethod, body: string | ArrayBuffer = '', wav: boolean = false): Promise<string> {
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = { method: method, connectTimeout: 5000, readTimeout: 10000,
        header: { 'Content-Type': wav ? 'audio/wav' : 'application/json', 'Authorization': 'Bearer ' + this.token },
        extraData: body };
      const result = await client.request(this.endpoint + path, options);
      if (result.responseCode !== 200 && result.responseCode !== 201) { throw new Error('请求失败或许可已变更'); }
      return typeof result.result === 'string' ? result.result : '';
    } finally { client.destroy(); }
  }
  async load(): Promise<void> {
    if (!this.active || !this.foreground || !this.childId || !this.token || this.busy) { return; }
    const g = this.generation; this.busy = true;
    try {
      const page = JSON.parse(await this.request(this.path(), http.RequestMethod.GET)) as NarratorPage;
      if (currentNarratorResponse(this.active, this.foreground, this.generation, g)) { this.page = page; }
    } catch (e) { if (g === this.generation) { this.page = new NarratorPage(); this.message = '许可加载失败'; } }
    finally { if (g === this.generation) { this.busy = false; } }
  }
  async change(action: string, item?: NarratorItem): Promise<void> {
    if (this.busy || !this.childId || !this.foreground) { return; }
    const g = this.generation; this.busy = true; this.message = '';
    try {
      if (action === 'create') {
        if (!this.ownerId || !this.bookId) { throw new Error('请选择声音本人和绘本'); }
        const body = new NarratorRequest(); body.ownerMemberId = this.ownerId; body.packIds = [this.bookId];
        await this.request(this.path(), http.RequestMethod.POST, JSON.stringify(body));
        if (g !== this.generation) { return; }
        this.ownerId = ''; this.bookId = ''; this.message = '已发起许可，请声音本人确认';
      } else if (item && action === 'confirm') {
        const body = new NarratorConfirm(); body.scopeSha256 = item.scopeSha256;
        await this.request(this.path() + '/' + encodeURIComponent(item.id) + '/confirm', http.RequestMethod.POST, JSON.stringify(body));
        if (g !== this.generation) { return; }
        this.message = '已确认指定用途与绘本';
      } else if (item && action === 'revoke') {
        await this.request(this.path() + '/' + encodeURIComponent(item.id), http.RequestMethod.DELETE);
        if (g !== this.generation) { return; }
        if (this.target === item.id) { this.audio.cancel(); this.draft = null; this.target = ''; this.ready = false; }
        this.message = '已撤回许可并清除样本';
      }
    } catch (e) { if (g === this.generation) { this.message = e instanceof Error ? e.message : '操作失败'; } }
    finally { if (g === this.generation) { this.busy = false; } }
    if (g === this.generation) { await this.load(); }
  }
  async record(item: NarratorItem): Promise<void> {
    if (this.busy || !canRecordNarrator(item.isOwner, item.status, item.sampleReady)) { return; }
    const g = this.generation; this.busy = true; this.target = item.id; this.draft = null; this.ready = false;
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const data = await this.audio.record(context);
      if (currentNarratorResponse(this.active, this.foreground, this.generation, g)) { this.draft = data; this.ready = true; }
    } catch (e) { if (g === this.generation) { this.target = ''; this.message = '录音失败，请检查麦克风权限'; } }
    finally { if (g === this.generation) { this.busy = false; } }
  }
  async send(): Promise<void> {
    if (this.busy || !this.draft || !this.target || !this.foreground) { return; }
    const g = this.generation; this.busy = true;
    try {
      await this.request(this.path() + '/' + encodeURIComponent(this.target) + '/sample', http.RequestMethod.PUT, this.draft, true);
      if (g === this.generation) { this.draft = null; this.target = ''; this.ready = false; this.message = '私有样本已保存'; }
    } catch (e) { if (g === this.generation) { this.message = '上传失败，可重试或丢弃录音'; } }
    finally { if (g === this.generation) { this.busy = false; } }
    if (g === this.generation && !this.ready) { await this.load(); }
  }

  build() {
    Column({ space: 10 }) {
      Text('父母专属朗读').fontSize(20).fontWeight(FontWeight.Bold).fontColor(INK)
      Text('声音本人须用自己的账号确认。仅限所选绘本的审核正文，撤回后样本会清除。').fontColor(MUTED)
      if (this.message) { Text(this.message).fontColor('#865017') }
      Button('刷新许可').enabled(!this.busy).onClick(() => { this.load(); })
      Text('选择声音本人').fontColor(INK)
      ForEach(this.page.owners, (owner: NarratorOwner) => {
        Button(owner.label + (owner.isSelf ? ' · 本人' : '')).enabled(!this.busy)
          .backgroundColor(this.ownerId === owner.memberId ? TINT : '#F3F6FA').fontColor(ACCENT)
          .onClick(() => { this.ownerId = owner.memberId; })
      }, (owner: NarratorOwner) => owner.memberId)
      Text('选择指定绘本版本').fontColor(INK)
      ForEach(this.bookIds, (id: string) => {
        Button(this.title(id)).enabled(!this.busy).backgroundColor(this.bookId === id ? TINT : '#F3F6FA')
          .fontColor(ACCENT).onClick(() => { this.bookId = id; })
      }, (id: string) => id)
      Button('申请此书朗读许可').enabled(!this.busy && !!this.ownerId && !!this.bookId)
        .onClick(() => { this.change('create'); })
      ForEach(this.page.items, (item: NarratorItem) => {
        Column({ space: 8 }) {
          Text(item.packIds.map((id: string) => this.title(id)).join('、') + ' · 朗读正文').fontColor(INK)
          Text(this.ownerLabel(item.ownerMemberId) + (item.isOwner ? ' · 本人' : '') + ' · ' + this.statusLabel(item.status) +
            (item.sampleReady ? ' · 样本已保存' : ''))
            .fontColor(MUTED)
          if (canConfirmNarrator(item.isOwner, item.status)) {
            Button('本人确认上述用途和绘本').enabled(!this.busy).onClick(() => { this.change('confirm', item); })
          }
          if (canRecordNarrator(item.isOwner, item.status, item.sampleReady)) {
            Button('本人录制样本（最多 10 秒）').enabled(!this.busy).onClick(() => { this.record(item); })
          }
          if (this.target === item.id && this.ready) {
            Button('试听本次录音').enabled(!this.busy).onClick(() => {
              if (this.draft) { this.audio.play(this.draft).catch(() => { this.message = '试听失败'; }); }
            })
            Button('上传私有样本').enabled(!this.busy).onClick(() => { this.send(); })
            Button('丢弃录音').enabled(!this.busy).onClick(() => {
              this.audio.cancel(); this.draft = null; this.target = ''; this.ready = false;
            })
          }
          if (item.status !== 'revoked') {
            Button('撤回此许可').enabled(!this.busy).onClick(() => { this.change('revoke', item); })
          }
        }.width('100%').padding(12).backgroundColor('#F3F6FA').borderRadius(16)
      }, (item: NarratorItem) => item.id + ':' + item.status + ':' + item.sampleReady.toString())
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
}
