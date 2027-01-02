import { ReadingCharacter } from '../design/ReadingCharacter';
import { ACCENT, INK, MUTED, PAPER, TINT, LINE, WARM } from '../design/Design';
import { http } from '@kit.NetworkKit';
import { common } from '@kit.AbilityKit';
import { selectStoryPack } from './StoryPackFile';
import { StoredSession, readSession, saveSession, clearSession } from '../../services/SessionStore';
import { InboxItem, InboxPage, InboxOpened, validInboxPage, notificationLabel } from '../../services/NotificationTypes';
import { CommunityMaterial, CommunityPage, validCommunityPage, communityTopics, communitySegmentKey, communitySegments, filterCommunity, CommunityDraft, CommunityDraftInput, CommunityDraftBody, CommunityDraftResult, validCommunityDraft, moveCommunityDraft, editCommunityDraft, CommunityDisplay, CommunityDisplayItem, CommunityPublishBody, CommunityPublishResult, validCommunityDisplay } from '../../services/CommunityTypes';
function validEndpoint(url: string): boolean {
  return /^https:\/\/[a-zA-Z0-9.-]+(:[0-9]+)?$/.test(url) ||
    /^http:\/\/(127\.0\.0\.1|localhost)(:[0-9]+)?$/.test(url);
}

class LoginBody { auth_subject: string = ''; password: string = ''; }
class QuestionItem {
  id: string = ''; childId: string = ''; nickname: string = ''; title: string = '';
  segmentId: string = ''; page: number = 0; sourceText: string = ''; question: string = '';
  revision: number = 0; status: string = ''; reviewReason: string = '';
}
class QuestionPage { items: QuestionItem[] = []; }
class AnswerDraft { expectedRevision: number = 0; answer: string = ''; quote: string = ''; }
class DiscussionItem {
  id: string = ''; kind: string = ''; source_id: string = ''; teacher_id: string = '';
  guardian_id: string = ''; nickname: string = ''; class_name: string = ''; title: string = '';
  question: string = ''; unread: number = 0;
}
class DiscussionPage { items: DiscussionItem[] = []; }
class DiscussionMessage { sequence: number = 0; mine: boolean = false; body: string = ''; sentAt: string = ''; }
class MessagePage { items: DiscussionMessage[] = []; hasMore: boolean = false; }
class SendMessageBody { clientId: string = ''; body: string = ''; }
class ReadPositionBody { sequence: number = 0; }
class LoginResult { token: string = ''; }
class ClassBody { name: string = ''; }
class ClassResult { classId: string = ''; }
class InviteResult { code: string = ''; validHours: number = 0; }
class Enrollment { id: string = ''; nickname: string = ''; status: string = ''; childId: string = ''; }
class DecisionBody { approved: boolean = false; }
class Recent { id: string = ''; bookId: string = ''; startedAt: string = ''; finished: boolean = false; effectiveMs: number = 0; }
class Plan { id: string = ''; packId: string = ''; startDate: string = ''; endDate: string = ''; }
class Child {
  id: string = ''; nickname: string = ''; daysMs: number[] = []; questions: number = 0;
  recent: Recent[] = []; plans: Plan[] = [];
}
class DeviceProgress { status: string = ''; lastSyncAt: string = ''; }
class StudentProgress {
  childId: string = ''; nickname: string = ''; status: string = '';
  deliveryCount: number = 0; readyCount: number = 0; lastSyncAt: string = '';
  devices: DeviceProgress[] = [];
}
class Task {
  id: string = ''; packId: string = ''; revision: number = 0; total: number = 0; completed: number = 0;
  reading: number = 0; segmentIds: string[] = []; dueDate: string = ''; activityMode: string = 'reading'; cancelled: boolean = false; students: StudentProgress[] = []; currentRevision: number = 0;
}
class Teaching { id: string = ''; accountId: string = ''; role: string = ''; }
class TeacherInvitation { id: string = ''; className: string = ''; }
class TeacherInviteBody { accountId: string = ''; }
class Classroom {
  id: string = ''; name: string = ''; tasks: Task[] = []; enrollments: Enrollment[] = [];
  isLead: boolean = false; teachers: Teaching[] = [];
}
class Segment { id: string = ''; page: number = 0; text: string = ''; }
class Pack { id: string = ''; title: string = ''; classId: string = ''; segmentIds: string[] = []; segments: Segment[] = []; }
class StoryApplication { applicationId: string = ''; status: string = ''; reason: string = ''; packId: string = ''; }
class Dashboard {
  application: string = ''; weekStart: string = ''; accountId: string = ''; children: Child[] = [];
  classes: Classroom[] = []; packs: Pack[] = []; teacherInvitations: TeacherInvitation[] = [];
}
class PublishBody {
  classId: string = ''; packId: string = ''; requestKey: string = '';
  segmentIds: string[] = []; childIds: string[] = []; dueDate: string = ''; activityMode: string = 'reading';
}
class TierPublishBody extends PublishBody { tier: string = ''; tierRevision: number = 0; }
class ReviseBody {
  expectedRevision: number = 0; packId: string = ''; segmentIds: string[] = []; childIds: string[] = []; dueDate: string = ''; activityMode: string = 'reading';
}
class PlanBody { pack_id: string = ''; segment_ids: string[] = []; start_date: string = ''; end_date: string = ''; }
class TierSetting {
  tier: string = ''; difficulty: number = 1; targetMinutes: number = 10; questionCount: number = 1; revision: number = 0;
}
class TierPage { items: TierSetting[] = []; }
class TierBody { expectedRevision: number = 0; difficulty: number = 1; targetMinutes: number = 10; questionCount: number = 1; }
class NarrationRule {
  basicPackId: string = ''; detailPackId: string = ''; thinkingPackId: string = '';
  detailRequires: string | null = null; thinkingRequires: string | null = null; enabled: boolean = true; revision: number = 0;
}
class NarrationPage { items: NarrationRule[] = []; }
class NarrationBody {
  detailPackId: string = ''; thinkingPackId: string = ''; detailRequires: string | null = null;
  thinkingRequires: string | null = null; enabled: boolean = true; expectedRevision: number = 0;
}
class EvidenceAssignment {
  assignmentId: string = ''; childId: string = ''; status: string = ''; effectiveMs: number = 0;
  questions: number = 0; sessions: number = 0;
}
class TaskEvidence {
  taskId: string = ''; revision: number = 0; packId: string = ''; category: string = '';
  difficulty: number | null = null; tier: string | null = null; total: number = 0; completed: number = 0;
  effectiveMs: number = 0; questions: number = 0; assignments: EvidenceAssignment[] = [];
}
class TierAdvice {
  taskId: string = ''; revision: number = 0; currentTier: string | null = null;
  suggestedTier: string | null = null; sampleCount: number = 0; completedCount: number = 0; reason: string = '';
}
class GroupBody {
  requestKey: string = ''; sourceRevision: number = 0; assignmentIds: string[] = [];
  tier: string = ''; tierRevision: number = 0; segmentIds: string[] = []; reason: string = '';
}
class GroupDecision {
  id: string = ''; sourceRevision: number = 0; targetRevision: number = 0; reason: string = ''; members: number = 0;
  beforePolicy: TierSetting | null = null; afterPolicy: TierSetting = new TierSetting();
}
class GroupHistory { items: GroupDecision[] = []; }
class GroupResult { decisionId: string = ''; revision: number = 0; }
class CycleSetting { revision: number = 0; startDate: string = ''; endDate: string = ''; dailyMinutes: number = 15; }
class CycleResult { resourceMs: number | null = null; cycle: CycleSetting | null = null; }
class CycleBody { expectedRevision: number = 0; startDate: string = ''; endDate: string = ''; dailyMinutes: number = 15; }
class ReminderCandidate { assignmentId: string = ''; childId: string = ''; nickname: string = ''; packId: string = ''; }
class ReminderPage { items: ReminderCandidate[] = []; }
class ReminderBody { requestKey: string = ''; assignmentIds: string[] = []; }
class ReminderResult { requestId: string = ''; deliveryCount: number = 0; status: string = ''; }

@Component
export struct FormalDashboard {
  @State storySelected: boolean = false;
  @State storyApplicationId: string = '';
  @State storyStatus: string = '';
  private storyBundle: ArrayBuffer | null = null;
  private storyClass: string = '';
  private storyGeneration: number = 0;
  private storyPicking: boolean = false;

  clearStorySelection(): void {
    this.storyGeneration++; this.storyBundle = null; this.storyClass = ''; this.storySelected = false;
  }

  async pickStory(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || this.busy || !this.foreground) { return; }
    this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = '';
    const generation = this.storyGeneration; this.busy = true; this.storyPicking = true;
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const bundle = await selectStoryPack(context);
      if (!this.active || !this.foreground || generation !== this.storyGeneration || !bundle) { return; }
      this.storyBundle = bundle; this.storyClass = classroom.id; this.storySelected = true;
    } catch (e) { this.message = '请选择不超过 16 MB 的教学书包 ZIP'; }
    finally { this.storyPicking = false; this.busy = false; }
  }

  async submitStory(): Promise<void> {
    const bundle = this.storyBundle; const classId = this.storyClass;
    if (!bundle || !classId || this.busy || !this.foreground || this.data.classes[this.selected]?.id !== classId) { return; }
    this.busy = true; const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = { method: http.RequestMethod.POST, connectTimeout: 5000, readTimeout: 30000,
        header: { 'Content-Type': 'application/zip', 'Authorization': 'Bearer ' + this.token, 'X-Class-Submission-Confirmed': 'true' },
        extraData: bundle };
      const result = await client.request(this.endpoint + '/v1/classes/' + encodeURIComponent(classId) + '/story-applications', options);
      if (result.responseCode !== 200 || typeof result.result !== 'string') { throw new Error('提交失败'); }
      const application = JSON.parse(result.result) as StoryApplication;
      if (this.active && this.foreground && this.data.classes[this.selected]?.id === classId && application.applicationId) {
        this.storyApplicationId = application.applicationId; this.storyStatus = '等待审核'; this.message = '教学绘本已提交';
      }
    } catch (e) { this.message = '提交失败，请核对授权、书包格式和网络'; }
    finally { client.destroy(); this.clearStorySelection(); this.busy = false; }
  }

  async refreshStoryStatus(): Promise<void> {
    const classroom = this.data.classes[this.selected]; const id = this.storyApplicationId;
    if (!classroom || !id || this.busy || !this.foreground) { return; }
    this.busy = true;
    try {
      const raw = await this.request('/v1/classes/' + encodeURIComponent(classroom.id) + '/story-applications/' + encodeURIComponent(id), http.RequestMethod.GET);
      const result = JSON.parse(raw) as StoryApplication;
      if (this.active && this.foreground && this.storyApplicationId === id) {
        this.storyStatus = result.status === 'approved' ? '已通过，可分配' : result.status === 'rejected' ? '已退回 · ' + result.reason : '等待审核';
        if (result.status === 'approved') { await this.refresh(); }
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '查询失败'; }
    finally { this.busy = false; }
  }
  @State inboxItems: InboxItem[] = [];
  @State inboxError: string = '';
  @State inboxBefore: string = '';
  @State inboxOpenedId: string = '';
  @State inboxDetail: InboxOpened | null = null;
  private inboxGeneration: number = 0;
  clearInbox(): void {
    this.inboxGeneration++; this.inboxError = ''; this.inboxItems = []; this.inboxBefore = ''; this.inboxOpenedId = '';
    this.inboxDetail = null;
  }
  async refreshInbox(append: boolean = false): Promise<void> {
    if (!this.active || !this.foreground || !this.token || (append && !this.inboxBefore)) { return; }
    const generation = ++this.inboxGeneration;
    const path = '/v1/app/' + this.role + '/notifications';
    const before = append ? '?before=' + encodeURIComponent(this.inboxBefore) : '';
    try {
      const page = JSON.parse(await this.request(path + before, http.RequestMethod.GET)) as InboxPage;
      if (!validInboxPage(page)) { throw new Error('通知格式错误'); }
      let detail: InboxOpened | null = null;
      if (this.inboxOpenedId) {
        detail = JSON.parse(await this.request(path + '/' + encodeURIComponent(this.inboxOpenedId) + '/open',
          http.RequestMethod.POST, '{}')) as InboxOpened;
        if (detail.kind !== 'class_task' || !detail.resourceId) { detail = null; }
      }
      if (!this.active || !this.foreground || generation !== this.inboxGeneration) { return; }
      this.inboxItems = append ? this.inboxItems.concat(page.items) : page.items;
      this.inboxBefore = page.nextBefore || ''; this.inboxDetail = detail;
      if (!detail) { this.inboxOpenedId = ''; }
    } catch (e) {
      if (generation === this.inboxGeneration) { this.clearInbox(); }
    }
  }
  async openInbox(item: InboxItem): Promise<void> {
    if (this.busy || !this.foreground) { return; }
    this.busy = true; this.message = ''; const generation = this.inboxGeneration;
    let thread = ''; this.inboxError = '';
    try {
      const path = '/v1/app/' + this.role + '/notifications/' + encodeURIComponent(item.id) + '/open';
      const detail = JSON.parse(await this.request(path, http.RequestMethod.POST, '{}')) as InboxOpened;
      if (!this.active || !this.foreground || generation !== this.inboxGeneration || !detail.resourceId) { return; }
      if (detail.kind === 'discussion') { thread = detail.resourceId; }
      else if (detail.kind === 'class_task') { this.inboxOpenedId = item.id; this.inboxDetail = detail; }
      else { throw new Error('通知类型不可用'); }
      await this.refreshInbox();
    } catch (e) {
      this.clearInbox(); this.inboxError = '通知已不可用，请刷新后重试';
    } finally { this.busy = false; }
    if (thread && this.active && this.foreground) { this.tab = 4; await this.selectDiscussion(thread); }
  }
  @Builder
  NotificationInbox() {
    Column({ space: 10 }) {
      this.Title('消息收件箱')
      if (this.inboxError) { Text(this.inboxError).fontColor(INK) }
      Button('刷新收件箱').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.inboxError = ''; this.inboxOpenedId = ''; this.inboxDetail = null; this.refreshInbox(); })
      if (this.inboxDetail) {
        Text(this.inboxDetail.title || '班级阅读任务').fontSize(18).fontWeight(FontWeight.Bold).fontColor(INK)
        Text(this.inboxDetail.dueDate ? '截止日期 ' + this.inboxDetail.dueDate : '未设置截止日期').fontColor(MUTED)
        Button('返回收件箱').backgroundColor(TINT).fontColor(ACCENT)
          .onClick(() => { this.inboxOpenedId = ''; this.inboxDetail = null; })
      } else {
        if (!this.inboxItems.length) { Text('暂无可查看的通知').fontColor(MUTED) }
        ForEach(this.inboxItems, (item: InboxItem) => {
          Column({ space: 4 }) {
            Button(notificationLabel(item.kind) + (item.readAt ? ' · 已读' : ' · 未读'))
              .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.openInbox(item); })
            Text(item.createdAt).fontSize(12).fontColor(MUTED)
          }.width('100%')
        }, (item: InboxItem) => item.id + ':' + (item.readAt || ''))
        if (this.inboxBefore) {
          Button('加载更早通知').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.refreshInbox(true); })
        }
      }
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
  @State reminderTask: string = '';
  @State reminderItems: ReminderCandidate[] = [];
  @State reminderSelected: string[] = [];
  @State reminderPreview: boolean = false;
  private reminderGeneration: number = 0;
  private reminderRequest: string = '';
  @State cycleTask: string = '';
  @State cycleVersion: number = 0;
  @State cycleStart: string = '';
  @State cycleEnd: string = '';
  @State cycleMinutes: string = '15';
  @State cycleResource: number | null = null;
  @State groupTask: string = '';
  @State groupRevision: number = 0;
  @State groupAssignments: string[] = [];
  @State groupSegments: string[] = [];
  @State groupTier: string = '';
  @State groupReason: string = '';
  @State groupPreview: boolean = false;
  @State groupHistory: GroupDecision[] = [];
  @State groupHistoryTask: string = '';
  private groupRequest: string = '';
  private groupGeneration: number = 0;
  private groupActive: boolean = false;
  @State advice: TierAdvice = new TierAdvice();
  @State evidence: TaskEvidence = new TaskEvidence();
  private evidenceGeneration: number = 0;
  @State tiers: TierSetting[] = [];
  @State tierIndex: number = 0;
  @State tierDifficulty: string = '1';
  @State tierMinutes: string = '10';
  @State tierQuestions: string = '1';
  @State tierLoadedClass: string = '';
  @State taskTier: string = '';
  private tierGeneration: number = 0;
  @StorageLink('besideForeground') @Watch('onVisibilityChanged') foreground: boolean = true;
  @State threads: DiscussionItem[] = [];
  @State messages: DiscussionMessage[] = [];
  @State threadId: string = '';
  @State discussionText: string = '';
  @State moreMessages: boolean = false;
  @State unreadCount: number = 0;
  private messageKey: string = '';
  private messageBody: string = '';
  @State questionItems: QuestionItem[] = [];
  @State communityItems: CommunityMaterial[] = [];
  @State communitySegment: string = '';
  @State communityTopic: string = '';
  @State communityError: string = '';
  @State communityLoadedClass: string = '';
  private communityGeneration: number = 0;
  @State communityDraftOpen: boolean = false;
  @State communityDraftDirty: boolean = false;
  @State communityDraftBusy: boolean = false;
  @State communityDraftRevision: number = 0;
  @State communityIntroduction: string = '';
  @State communityDraftItems: CommunityDraftInput[] = [];
  @State communityDraftMessage: string = '';
  private communityDraftGeneration: number = 0;
  private communityDraftClass: string = '';
  @State communityPresentationMode: number = 0;
  @State communityDisplay: CommunityDisplay = new CommunityDisplay();
  @State communityPresentationBusy: boolean = false;
  @State communityPresentationError: string = '';
  private communityPresentationGeneration: number = 0;
  @State draftId: string = '';
  @State draftAnswer: string = '';
  @State draftQuote: string = '';
  @Prop role: string = 'parent';
  onClose: () => void = () => {};
  @State address: string = 'http://127.0.0.1:8000';
  @State username: string = '';
  @State password: string = '';
  @State signedIn: boolean = false;
  @State busy: boolean = false;
  @State message: string = '';
  @State data: Dashboard = new Dashboard();
  @State selected: number = 0;
  @State packIndex: number = 0;
  @State narrationRules: NarrationRule[] = [];
  @State narrationClass: string = '';
  @State narrationBasic: number = -1;
  @State narrationDetail: number = -1;
  @State narrationThinking: number = -1;
  @State narrationDetailRequires: string | null = 'basic';
  @State narrationThinkingRequires: string | null = 'detail';
  @State narrationEnabled: boolean = true;
  @State narrationRevision: number = 0;
  private narrationGeneration: number = 0;
  @State tab: number = 0;
  @State confirm: boolean = false;
  @State taskFilter: number = 0;
  @State detailId: string = '';
  @State cancelId: string = '';
  @State className: string = '';
  @State teacherAccount: string = '';
  @State endTeachingId: string = '';
  @State inviteCode: string = '';
  @State inviteClassId: string = '';
  @State taskSegments: string[] = [];
  @State taskChildren: string[] = [];
  @State taskDue: string = '';
  @State taskActivityMode: string = 'reading';
  @State editTaskId: string = '';
  @State editRevision: number = 0;
  @State editStarted: string[] = [];
  private classRequestKey: string = '';
  private token: string = '';
  private endpoint: string = '';
  private requestKey: string = '';
  private active: boolean = true;
  private timer: number = -1;

  onVisibilityChanged(): void {
    if (!this.foreground && !this.storyPicking) { this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = ''; }
    if (!this.foreground) { this.clearDiscussionCache(); this.clearTiers(); this.clearNarration(); this.clearEvidence(); this.clearGrouping(); this.clearCommunity(); this.clearCommunityDraft(); }
    else if (this.signedIn && !this.busy) { this.reload(); }
  }

  aboutToAppear(): void {
    this.active = true;
    this.timer = setInterval(() => { if (this.foreground && this.signedIn && !this.busy && !this.confirm) { this.reload(); } }, 15000);
    this.restoreSession();
  }

  async restoreSession(): Promise<void> {
    if (this.busy || this.signedIn) { return; }
    this.busy = true;
    try {
      const saved = await readSession(this.role);
      if (!saved || !validEndpoint(saved.endpoint) || !this.active) { return; }
      this.endpoint = saved.endpoint; this.address = saved.endpoint; this.token = saved.token;
      await this.refresh();
      try { await this.refreshNotifications(); } catch (e) { this.unreadCount = 0; }
      if (this.active) { this.signedIn = true; this.message = '已恢复登录'; }
    } catch (e) {
      this.token = ''; this.message = '无法恢复登录，请检查网络后重试';
    } finally { this.busy = false; }
  }
  aboutToDisappear(): void {
    this.active = false; clearInterval(this.timer); this.token = ''; this.password = '';
    this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = '';
    this.clearDiscussionCache(); this.clearTiers(); this.clearNarration(); this.clearEvidence(); this.clearGrouping(); this.clearCommunity(); this.clearCommunityDraft(); this.questionItems = [];
  }

  async request(path: string, method: http.RequestMethod, body: string = '', key: string = ''): Promise<string> {
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = {
        method: method, connectTimeout: 5000, readTimeout: 10000,
        header: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + this.token, 'Idempotency-Key': key },
        extraData: method === http.RequestMethod.POST && !body ? '{}' : body
      };
      const result = await client.request(this.endpoint + path, options);
      if (result.responseCode !== 200 && result.responseCode !== 201) {
        if (result.responseCode === 401) {
          this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = '';
          this.token = ''; this.signedIn = false; this.data = new Dashboard(); this.clearDiscussionCache(); this.clearTiers(); this.clearNarration(); this.clearEvidence(); this.clearGrouping(); this.clearCommunity(); this.clearCommunityDraft();
          try { await clearSession(this.role); } catch (e) { this.message = '安全存储清理失败'; }
        }
        if (result.responseCode === 403) { throw new Error('当前账号没有操作权限'); }
        if (result.responseCode === 409) { throw new Error('请求冲突，请刷新后重试'); }
        throw new Error(result.responseCode === 401 ? '登录失效或账号密码错误' : '服务请求失败，请检查网络与服务');
      }
      if (typeof result.result !== 'string') { throw new Error('服务响应格式错误'); }
      return result.result;
    } finally { client.destroy(); }
  }

  async createClassroom(): Promise<void> {
    if (this.busy) { return; }
    if (!this.className.trim() || this.className.length > 100) { this.message = '请输入班级名称'; return; }
    if (!this.classRequestKey) {
      this.classRequestKey = Date.now().toString() + Math.floor(Math.random() * 1000000).toString();
    }
    const body = new ClassBody(); body.name = this.className.trim();
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/teacher/classes', http.RequestMethod.POST, JSON.stringify(body), this.classRequestKey);
      const result = JSON.parse(raw) as ClassResult;
      this.className = ''; this.classRequestKey = ''; this.inviteCode = '';
      try {
        await this.refresh();
        const index = this.data.classes.findIndex((c: Classroom) => c.id === result.classId);
        if (index >= 0) { this.selected = index; }
        this.message = '班级已创建';
      } catch (e) { this.message = '班级已创建，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '创建失败，可重试'; }
    finally { this.busy = false; }
  }

  async createInvite(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (this.busy || !classroom) { return; }
    this.busy = true; this.message = ''; this.inviteCode = '';
    try {
      const raw = await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/invite',
        http.RequestMethod.POST);
      const result = JSON.parse(raw) as InviteResult;
      this.inviteCode = result.code;
      this.inviteClassId = classroom.id;
      this.message = '班码有效期 ' + result.validHours + ' 小时，旧班码已停用';
    } catch (e) { this.message = e instanceof Error ? e.message : '生成班码失败'; }
    finally { this.busy = false; }
  }

  async teachingAction(action: string, id: string = ''): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (this.busy || (action !== 'accept' && !classroom)) { return; }
    if (action === 'invite' && !this.teacherAccount.trim()) { this.message = '请输入教师账号编号'; return; }
    this.busy = true; this.message = '';
    try {
      if (action === 'accept') {
        await this.request('/v1/teacher/invitations/' + encodeURIComponent(id) + '/accept', http.RequestMethod.POST);
      } else if (action === 'invite') {
        const body = new TeacherInviteBody(); body.accountId = this.teacherAccount.trim();
        await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/teachers/invite',
          http.RequestMethod.POST, JSON.stringify(body));
        this.teacherAccount = '';
      } else if (action === 'end' && this.endTeachingId === id) {
        await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/teachers/' +
          encodeURIComponent(id) + '/end', http.RequestMethod.POST);
        this.endTeachingId = '';
      } else { return; }
      try { await this.refresh(); this.message = action === 'invite' ? '邀请已发送' : '任教关系已更新'; }
      catch (e) { this.message = '操作已完成，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '操作失败'; }
    finally { this.busy = false; }
  }

  async decideEnrollment(id: string, approved: boolean): Promise<void> {
    if (this.busy || !id) { return; }
    const body = new DecisionBody(); body.approved = approved;
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/teacher/enrollments/' + encodeURIComponent(id) + '/decision',
        http.RequestMethod.POST, JSON.stringify(body));
      try { await this.refresh(); this.message = approved ? '已批准入班' : '已拒绝申请'; }
      catch (e) { this.message = '审批已完成，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '审批失败'; }
    finally { this.busy = false; }
  }
  clearGrouping(): void {
    this.clearReminders();
    this.groupGeneration++; this.groupTask = ''; this.groupRevision = 0; this.groupAssignments = [];
    this.groupSegments = []; this.groupTier = ''; this.groupReason = ''; this.groupPreview = false;
    this.groupHistory = []; this.groupHistoryTask = ''; this.groupRequest = '';
    this.cycleTask = ''; this.cycleVersion = 0; this.cycleStart = ''; this.cycleEnd = ''; this.cycleMinutes = '15'; this.cycleResource = null;
    if (this.groupActive) { this.confirm = false; }
    this.groupActive = false;
  }
  clearReminders(): void {
    this.reminderGeneration++; this.reminderTask = ''; this.reminderItems = [];
    this.reminderSelected = []; this.reminderPreview = false; this.reminderRequest = '';
  }
  async loadReminders(task: Task): Promise<void> {
    if (this.busy) { return; }
    this.clearReminders(); const generation = this.reminderGeneration;
    this.busy = true; this.message = '';
    try {
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/reminder-candidates';
      const result = JSON.parse(await this.request(path, http.RequestMethod.GET)) as ReminderPage;
      if (!this.active || !this.foreground || generation !== this.reminderGeneration || this.detailId !== this.taskKey(task)) { return; }
      this.reminderTask = this.taskKey(task); this.reminderItems = result.items;
      if (!result.items.length) { this.message = '暂无符合提醒条件的学生'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载提醒名单失败'; }
    finally { this.busy = false; }
  }
  async sendReminders(task: Task): Promise<void> {
    if (this.busy || !this.reminderPreview || this.reminderTask !== this.taskKey(task) || !this.reminderSelected.length) { return; }
    this.busy = true; this.message = ''; const generation = this.reminderGeneration;
    try {
      const body = new ReminderBody(); body.requestKey = this.reminderRequest; body.assignmentIds = this.reminderSelected.slice();
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/reminders';
      const result = JSON.parse(await this.request(path, http.RequestMethod.POST, JSON.stringify(body))) as ReminderResult;
      if (generation === this.reminderGeneration) {
        this.clearReminders(); this.message = '已排队投递 ' + result.deliveryCount + ' 条设备提醒';
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '提醒发送失败，可重试或重新加载名单'; }
    finally { this.busy = false; }
  }
  taskKey(task: Task): string { return task.id + ':' + task.revision.toString(); }
  async openCycle(task: Task): Promise<void> {
    if (this.busy) { return; }
    this.clearGrouping(); this.groupActive = true; this.confirm = true;
    const generation = this.groupGeneration; this.busy = true; this.message = '';
    try {
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/cycle';
      const result = JSON.parse(await this.request(path, http.RequestMethod.GET)) as CycleResult;
      if (!this.foreground || generation !== this.groupGeneration) { return; }
      this.cycleTask = this.taskKey(task); this.cycleResource = result.resourceMs;
      const today = new Date().toISOString().slice(0, 10);
      this.cycleVersion = result.cycle?.revision || 0; this.cycleStart = result.cycle?.startDate || today;
      this.cycleEnd = result.cycle?.endDate || today; this.cycleMinutes = (result.cycle?.dailyMinutes || 15).toString();
    } catch (e) { this.clearGrouping(); this.message = e instanceof Error ? e.message : '加载周期失败'; }
    finally { this.busy = false; }
  }
  async saveCycle(task: Task): Promise<void> {
    if (this.busy || !/^\d+$/.test(this.cycleMinutes) || Number(this.cycleMinutes) < 1 || Number(this.cycleMinutes) > 120) { return; }
    const body = new CycleBody(); body.expectedRevision = this.cycleVersion; body.startDate = this.cycleStart;
    body.endDate = this.cycleEnd; body.dailyMinutes = Number(this.cycleMinutes); this.busy = true;
    try {
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/cycle';
      await this.request(path, http.RequestMethod.PUT, JSON.stringify(body));
      this.clearGrouping(); this.message = '阅读周期已保存';
    } catch (e) { this.message = e instanceof Error ? e.message : '保存周期失败，请重新加载'; }
    finally { this.busy = false; }
  }
  async beginGrouping(task: Task): Promise<void> {
    if (this.busy) { return; }
    this.clearGrouping(); this.groupActive = true; this.confirm = true;
    const generation = this.groupGeneration;
    await this.loadEvidence(task);
    if (generation !== this.groupGeneration || this.evidence.taskId !== task.id || this.evidence.revision !== task.revision) {
      this.clearGrouping(); return;
    }
    await this.loadTiers();
    if (generation !== this.groupGeneration || !this.foreground || this.tierLoadedClass !== this.data.classes[this.selected]?.id) {
      this.clearGrouping(); return;
    }
    this.groupTask = task.id; this.groupRevision = task.revision; this.groupSegments = task.segmentIds.slice();
    this.groupTier = this.tiers.length ? this.tiers[0].tier : '';
  }
  changeGroup(): void { this.groupPreview = false; this.groupRequest = ''; }
  async submitGroup(): Promise<void> {
    if (this.busy || !this.groupPreview || !this.groupTask || !this.groupAssignments.length || !this.groupSegments.length) { return; }
    const setting = this.tiers.find((t: TierSetting) => t.tier === this.groupTier);
    if (!setting || !this.groupReason.trim()) { return; }
    if (!this.groupRequest) { this.groupRequest = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString(); }
    const body = new GroupBody(); body.requestKey = this.groupRequest; body.sourceRevision = this.groupRevision;
    body.assignmentIds = this.groupAssignments.slice(); body.segmentIds = this.groupSegments.slice();
    body.tier = setting.tier; body.tierRevision = setting.revision; body.reason = this.groupReason.trim();
    this.busy = true; this.message = ''; const generation = this.groupGeneration;
    try {
      const raw = await this.request('/v1/teacher/tasks/' + encodeURIComponent(this.groupTask) + '/groups',
        http.RequestMethod.POST, JSON.stringify(body));
      const result = JSON.parse(raw) as GroupResult;
      if (!result.decisionId) { throw new Error('分组响应格式错误'); }
      if (!this.foreground || generation !== this.groupGeneration) { return; }
      this.clearGrouping(); this.clearEvidence();
      try { await this.refresh(); this.message = '分组已保存，新的设备投递已排队'; }
      catch (e) { this.message = '分组已保存，请稍后刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '分组未确认，可重试同一请求'; }
    finally { this.busy = false; }
  }
  async loadGroupHistory(task: Task): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; const generation = this.groupGeneration;
    try {
      const raw = await this.request('/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/groups', http.RequestMethod.GET);
      const result = JSON.parse(raw) as GroupHistory;
      if (!Array.isArray(result.items)) { throw new Error('分组记录格式错误'); }
      if (this.active && this.foreground && generation === this.groupGeneration && this.detailId === this.taskKey(task)) {
        this.groupHistory = result.items; this.groupHistoryTask = task.id;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载分组记录失败'; }
    finally { this.busy = false; }
  }
  clearEvidence(): void { this.evidenceGeneration++; this.evidence = new TaskEvidence(); this.advice = new TierAdvice(); }
  tierName(tier: string | null): string {
    return tier === 'basic' ? '基础' : tier === 'advanced' ? '进阶' : tier === 'high' ? '高阶' : '未设置';
  }
  async loadAdvice(task: Task): Promise<void> {
    if (this.busy) { return; }
    const generation = this.evidenceGeneration; this.busy = true; this.message = '';
    try {
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/tier-advice';
      const result = JSON.parse(await this.request(path, http.RequestMethod.GET)) as TierAdvice;
      if (result.taskId !== task.id || result.revision !== task.revision) { throw new Error('建议格式错误'); }
      if (this.active && this.foreground && generation === this.evidenceGeneration && this.detailId === this.taskKey(task)) {
        this.advice = result;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载建议失败'; }
    finally { this.busy = false; }
  }
  async loadEvidence(task: Task): Promise<void> {
    if (this.busy) { return; }
    this.clearEvidence(); const generation = this.evidenceGeneration;
    this.busy = true; this.message = '';
    try {
      const path = '/v1/teacher/tasks/' + encodeURIComponent(task.id) + '/revisions/' + task.revision + '/evidence';
      const result = JSON.parse(await this.request(path, http.RequestMethod.GET)) as TaskEvidence;
      if (!Array.isArray(result.assignments) || result.taskId !== task.id || result.revision !== task.revision) {
        throw new Error('分层依据格式错误');
      }
      if (this.active && this.foreground && generation === this.evidenceGeneration && this.detailId === this.taskKey(task)) {
        this.evidence = result;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载依据失败'; }
    finally { this.busy = false; }
  }
  clearTiers(): void {
    this.tierGeneration++; this.tiers = []; this.tierLoadedClass = ''; this.tierIndex = 0;
    this.tierDifficulty = '1'; this.tierMinutes = '10'; this.tierQuestions = '1';
  }

  clearNarration(): void {
    this.narrationGeneration++; this.narrationRules = []; this.narrationClass = '';
    this.narrationBasic = -1; this.narrationDetail = -1; this.narrationThinking = -1;
    this.narrationDetailRequires = 'basic'; this.narrationThinkingRequires = 'detail';
    this.narrationEnabled = true; this.narrationRevision = 0;
  }

  async loadNarration(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || this.busy) { return; }
    this.clearNarration(); const generation = this.narrationGeneration;
    this.busy = true;
    try {
      const raw = await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/narration-rules', http.RequestMethod.GET);
      if (!this.active || !this.foreground || generation !== this.narrationGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      const page = JSON.parse(raw) as NarrationPage;
      if (!Array.isArray(page.items)) { throw new Error('听法规则格式错误'); }
      this.narrationRules = page.items; this.narrationClass = classroom.id;
    } catch (e) { this.message = '加载听法规则失败或权限已变更'; }
    finally { this.busy = false; }
  }

  selectNarrationBasic(index: number): void {
    const pack = this.data.packs[index];
    if (!pack) { return; }
    const rule = this.narrationRules.find((r: NarrationRule) => r.basicPackId === pack.id);
    this.narrationBasic = index;
    this.narrationDetail = rule ? this.data.packs.findIndex((p: Pack) => p.id === rule.detailPackId) : -1;
    this.narrationThinking = rule ? this.data.packs.findIndex((p: Pack) => p.id === rule.thinkingPackId) : -1;
    this.narrationDetailRequires = rule ? rule.detailRequires : 'basic';
    this.narrationThinkingRequires = rule ? rule.thinkingRequires : 'detail';
    this.narrationEnabled = rule ? rule.enabled : true; this.narrationRevision = rule ? rule.revision : 0;
  }

  async saveNarration(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    const basic = this.data.packs[this.narrationBasic], detail = this.data.packs[this.narrationDetail];
    const thinking = this.data.packs[this.narrationThinking];
    if (this.busy || !classroom || classroom.id !== this.narrationClass || !basic || !detail || !thinking ||
      basic.id === detail.id || basic.id === thinking.id || detail.id === thinking.id) { return; }
    const body = new NarrationBody(); body.detailPackId = detail.id; body.thinkingPackId = thinking.id;
    body.detailRequires = this.narrationDetailRequires; body.thinkingRequires = this.narrationThinkingRequires;
    body.enabled = this.narrationEnabled; body.expectedRevision = this.narrationRevision;
    const generation = this.narrationGeneration; this.busy = true;
    try {
      const raw = await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/narration-rules/' +
        encodeURIComponent(basic.id), http.RequestMethod.PUT, JSON.stringify(body));
      if (!this.active || !this.foreground || generation !== this.narrationGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      const result = JSON.parse(raw) as NarrationRule;
      this.narrationRules = this.narrationRules.filter((r: NarrationRule) => r.basicPackId !== basic.id).concat([result]);
      this.selectNarrationBasic(this.narrationBasic); this.message = '听法规则已保存';
    } catch (e) { this.message = '保存失败，请核对同书页段和规则版本'; }
    finally { this.busy = false; }
  }
  selectTier(index: number): void {
    this.tierIndex = index;
    const key = ['basic', 'advanced', 'high'][index];
    const item = this.tiers.find((t: TierSetting) => t.tier === key);
    this.tierDifficulty = (item ? item.difficulty : [1, 3, 5][index]).toString();
    this.tierMinutes = (item ? item.targetMinutes : [10, 20, 30][index]).toString();
    this.tierQuestions = (item ? item.questionCount : [1, 2, 3][index]).toString();
  }
  async loadTiers(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (this.busy || !classroom) { return; }
    this.clearTiers(); const generation = this.tierGeneration;
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/tiers', http.RequestMethod.GET);
      const result = JSON.parse(raw) as TierPage;
      if (!Array.isArray(result.items)) { throw new Error('档位数据格式错误'); }
      if (!this.active || !this.foreground || generation !== this.tierGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      this.tiers = result.items; this.tierLoadedClass = classroom.id; this.selectTier(0);
    } catch (e) { this.message = e instanceof Error ? e.message : '加载档位失败'; }
    finally { this.busy = false; }
  }
  validTier(): boolean {
    if (!/^\d+$/.test(this.tierDifficulty) || !/^\d+$/.test(this.tierMinutes) || !/^\d+$/.test(this.tierQuestions)) { return false; }
    const d = Number(this.tierDifficulty); const m = Number(this.tierMinutes); const q = Number(this.tierQuestions);
    return d >= 1 && d <= 5 && m >= 1 && m <= 120 && q >= 0 && q <= 20;
  }
  async saveTier(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (this.busy || !classroom || this.tierLoadedClass !== classroom.id || !this.validTier()) { return; }
    const key = ['basic', 'advanced', 'high'][this.tierIndex];
    const old = this.tiers.find((t: TierSetting) => t.tier === key);
    const body = new TierBody(); body.expectedRevision = old ? old.revision : 0;
    body.difficulty = Number(this.tierDifficulty); body.targetMinutes = Number(this.tierMinutes);
    body.questionCount = Number(this.tierQuestions);
    this.busy = true; this.message = ''; const generation = this.tierGeneration;
    try {
      const raw = await this.request('/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/tiers/' + key,
        http.RequestMethod.PUT, JSON.stringify(body));
      const result = JSON.parse(raw) as TierSetting;
      if (!this.active || !this.foreground || generation !== this.tierGeneration) { return; }
      this.tiers = this.tiers.filter((t: TierSetting) => t.tier !== key).concat([result]); this.message = '档位已保存';
    } catch (e) { this.message = e instanceof Error ? e.message : '保存失败，请重新加载核对'; }
    finally { this.busy = false; }
  }
  async refresh(): Promise<void> {
    const raw = await this.request('/v1/app/' + this.role + '/dashboard', http.RequestMethod.GET);
    const next = JSON.parse(raw) as Dashboard;
    if (next.application !== this.role || !Array.isArray(next.children) ||
      !Array.isArray(next.classes) || !Array.isArray(next.packs)) { throw new Error('看板数据格式错误'); }
    if (!this.active) { return; }
    const oldId = this.role === 'parent' ? this.data.children[this.selected]?.id : this.data.classes[this.selected]?.id;
    const oldPack = this.data.packs[this.packIndex]?.id;
    this.data = next;
    this.selected = 0;
    if (oldId) {
      if (this.role === 'parent') {
        const i = next.children.findIndex((c: Child) => c.id === oldId);
        if (i >= 0) { this.selected = i; }
      } else {
        const i = next.classes.findIndex((c: Classroom) => c.id === oldId);
        if (i >= 0) { this.selected = i; }
      }
    }
    if (this.role === 'teacher' && this.tierLoadedClass && this.data.classes[this.selected]?.id !== this.tierLoadedClass) {
      this.clearTiers();
    }
    if (this.role === 'teacher' && this.communityDraftClass && this.data.classes[this.selected]?.id !== this.communityDraftClass) {
      this.clearCommunityDraft();
    }
    if (this.role === 'teacher' && this.communityLoadedClass && this.data.classes[this.selected]?.id !== this.communityLoadedClass) {
      this.clearCommunity();
    }
    this.packIndex = 0;
    if (oldPack) {
      const index = next.packs.findIndex((p: Pack) => p.id === oldPack);
      if (index >= 0) { this.packIndex = index; }
    }
    await this.refreshInbox();
  }
  async login(): Promise<void> {
    if (this.busy) { return; }
    if (!validEndpoint(this.address) || !this.username.trim() || !this.password) {
      this.message = '请输入 HTTPS 或本机地址、账号和密码'; return;
    }
    this.busy = true; this.message = ''; this.endpoint = this.address; this.token = '';
    const body = new LoginBody();
    body.auth_subject = this.username.trim(); body.password = this.password;
    try {
      const raw = await this.request('/v1/auth/' + this.role + '/login', http.RequestMethod.POST, JSON.stringify(body));
      const result = JSON.parse(raw) as LoginResult;
      if (!result.token) { throw new Error('登录响应格式错误'); }
      this.token = result.token;
      await this.refresh();
      try { await this.refreshNotifications(); } catch (e) { this.unreadCount = 0; }
      if (this.active) { this.signedIn = true; }
      const saved = new StoredSession(); saved.role = this.role; saved.endpoint = this.endpoint; saved.token = this.token;
      try { await saveSession(saved); } catch (e) { this.message = '本次登录有效，系统安全存储不可用'; }
    } catch (e) { this.token = ''; this.message = e instanceof Error ? e.message : '登录失败'; }
    finally { this.password = ''; this.busy = false; }
  }
  async reload(): Promise<void> {
    if (this.busy) { return; }
    if (this.communityPresentationMode !== 0) { this.communityDisplay = new CommunityDisplay(); }
    const previousEvidence = this.evidence.taskId; const previousRevision = this.evidence.revision;
    const previousAdvice = this.advice.taskId; const adviceRevision = this.advice.revision;
    this.clearEvidence();
    this.busy = true; this.message = '';
    try {
      await this.refresh(); await this.refreshNotifications();
      if (this.role === 'teacher' && this.tab === 8) {
        await this.loadCommunity();
        if (this.communityPresentationMode !== 0) { await this.loadCommunityPresentation(this.communityPresentationMode); }
      }
    }
    catch (e) { this.clearDiscussionCache(); this.clearCommunity(); this.clearCommunityPresentation(); this.message = e instanceof Error ? e.message : '刷新失败'; }
    finally { this.busy = false; }
    if (previousEvidence && this.foreground && this.signedIn) {
      const task = this.data.classes[this.selected]?.tasks.find((t: Task) => t.id === previousEvidence && t.revision === previousRevision);
      if (task && this.detailId === this.taskKey(task)) { await this.loadEvidence(task); }
    }
    if (previousAdvice && this.foreground && this.signedIn) {
      const task = this.data.classes[this.selected]?.tasks.find((t: Task) => t.id === previousAdvice && t.revision === adviceRevision);
      if (task && this.detailId === this.taskKey(task)) { await this.loadAdvice(task); }
    }
  }

  clearDiscussionCache(): void {
    this.clearInbox();
    this.threads = []; this.messages = []; this.threadId = ''; this.discussionText = '';
    this.messageKey = ''; this.messageBody = ''; this.moreMessages = false; this.unreadCount = 0;
  }

  clearCommunity(): void {
    this.communityGeneration++; this.communityItems = []; this.communityLoadedClass = ''; this.communityError = '';
  }

  clearCommunityDraft(): void {
    this.clearCommunityPresentation(); this.communityDraftGeneration++; this.communityDraftOpen = false; this.communityDraftDirty = false;
    this.communityDraftBusy = false; this.communityDraftRevision = 0; this.communityIntroduction = '';
    this.communityDraftItems = []; this.communityDraftMessage = ''; this.communityDraftClass = '';
  }

  clearCommunityPresentation(): void {
    this.communityPresentationGeneration++; this.communityPresentationMode = 0;
    this.communityDisplay = new CommunityDisplay(); this.communityPresentationBusy = false; this.communityPresentationError = '';
  }

  async loadCommunityPresentation(mode: number): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || !this.active || !this.foreground || (mode === 1 && (!this.communityDraftOpen || this.communityDraftDirty))) { return; }
    this.clearCommunityPresentation(); this.communityPresentationMode = mode; this.communityPresentationBusy = true;
    const generation = this.communityPresentationGeneration;
    try {
      const base = '/v1/teacher/classes/' + encodeURIComponent(classroom.id);
      let display = new CommunityDisplay();
      if (mode === 1) {
        const draft = JSON.parse(await this.request(base + '/community-draft', http.RequestMethod.GET)) as CommunityDraft;
        if (!validCommunityDraft(draft) || draft.revision !== this.communityDraftRevision) { throw new Error('草稿版本已变化'); }
        display.version = draft.revision; display.introduction = draft.introduction;
        display.items = draft.items.map((entry) => {
          const item = new CommunityDisplayItem(); item.material = entry.material;
          item.guidance = entry.material ? entry.guidance : ''; return item;
        });
      } else {
        display = JSON.parse(await this.request(base + '/community-publication', http.RequestMethod.GET)) as CommunityDisplay;
      }
      if (!validCommunityDisplay(display)) { throw new Error('展示格式错误'); }
      if (!this.active || !this.foreground || generation !== this.communityPresentationGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id || this.tab !== 8) { return; }
      this.communityDisplay = display;
    } catch (e) {
      if (generation === this.communityPresentationGeneration) {
        this.communityPresentationError = e instanceof Error ? e.message : '展示不可用，请刷新';
      }
    } finally { if (generation === this.communityPresentationGeneration) { this.communityPresentationBusy = false; } }
  }

  async publishCommunityDraft(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || this.communityPresentationMode !== 1 || this.communityPresentationBusy || this.communityDraftDirty ||
      this.communityDisplay.version !== this.communityDraftRevision || this.communityDisplay.items.length === 0 ||
      this.communityDisplay.items.some((item: CommunityDisplayItem) => !item.material)) { return; }
    const generation = this.communityPresentationGeneration; this.communityPresentationBusy = true;
    const body = new CommunityPublishBody(); body.expected_revision = this.communityDraftRevision;
    try {
      const path = '/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/community-publication';
      const result = JSON.parse(await this.request(path, http.RequestMethod.POST, JSON.stringify(body))) as CommunityPublishResult;
      if (!result.id || !Number.isInteger(result.version) || result.version < 1) { throw new Error('发布响应错误'); }
      if (!this.active || !this.foreground || generation !== this.communityPresentationGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      this.communityDraftMessage = '编排已发布'; await this.loadCommunityPresentation(2);
    } catch (e) {
      if (generation === this.communityPresentationGeneration) {
        this.communityDisplay = new CommunityDisplay();
        this.communityPresentationError = e instanceof Error ? e.message : '发布失败，请重新预览';
      }
    } finally { if (generation === this.communityPresentationGeneration) { this.communityPresentationBusy = false; } }
  }

  async openCommunityDraft(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || !this.active || !this.foreground || this.communityDraftBusy || this.communityDraftDirty) { return; }
    this.clearCommunityDraft(); this.communityDraftBusy = true;
    const generation = this.communityDraftGeneration;
    try {
      const path = '/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/community-draft';
      const draft = JSON.parse(await this.request(path, http.RequestMethod.GET)) as CommunityDraft;
      if (!validCommunityDraft(draft)) { throw new Error('草稿格式错误'); }
      if (!this.active || !this.foreground || generation !== this.communityDraftGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      this.communityDraftClass = classroom.id; this.communityDraftRevision = draft.revision; this.communityIntroduction = draft.introduction;
      this.communityDraftItems = draft.items.map((item) => {
        const entry = new CommunityDraftInput(); entry.id = item.id; entry.guidance = item.guidance; return entry;
      });
      this.communityDraftOpen = true;
    } catch (e) {
      if (generation === this.communityDraftGeneration) { this.communityDraftMessage = '草稿加载失败，请重试'; }
    } finally { if (generation === this.communityDraftGeneration) { this.communityDraftBusy = false; } }
  }

  changeCommunityDraft(items: CommunityDraftInput[]): void {
    this.communityDraftItems = items; this.communityDraftDirty = true; this.communityDraftMessage = '';
  }

  addCommunityDraft(item: CommunityMaterial): void {
    if (!this.communityDraftOpen || this.communityDraftBusy || this.communityDraftItems.length >= 30 ||
      this.communityDraftItems.some((entry: CommunityDraftInput) => entry.id === item.id)) { return; }
    const entry = new CommunityDraftInput(); entry.id = item.id;
    this.changeCommunityDraft(this.communityDraftItems.concat([entry]));
  }

  moveCommunityDraft(index: number, offset: number): void {
    const target = index + offset;
    if (this.communityDraftBusy || target < 0 || target >= this.communityDraftItems.length) { return; }
    this.changeCommunityDraft(moveCommunityDraft(this.communityDraftItems, index, offset));
  }

  editCommunityGuidance(index: number, value: string): void {
    if (this.communityDraftBusy || value.length > 500) { return; }
    this.changeCommunityDraft(editCommunityDraft(this.communityDraftItems, index, value));
  }

  async saveCommunityDraft(): Promise<void> {
    const classroom = this.data.classes[this.selected];
    if (!classroom || !this.communityDraftOpen || this.communityDraftBusy) { return; }
    const generation = this.communityDraftGeneration; this.communityDraftBusy = true; this.communityDraftMessage = '';
    const body = new CommunityDraftBody(); body.expected_revision = this.communityDraftRevision;
    body.introduction = this.communityIntroduction; body.items = this.communityDraftItems;
    try {
      const path = '/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/community-draft';
      const result = JSON.parse(await this.request(path, http.RequestMethod.PUT, JSON.stringify(body))) as CommunityDraftResult;
      if (!Number.isInteger(result.revision) || result.revision <= body.expected_revision) { throw new Error('草稿版本错误'); }
      if (!this.active || !this.foreground || generation !== this.communityDraftGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      this.communityDraftRevision = result.revision; this.communityDraftDirty = false; this.communityDraftMessage = '草稿已保存';
    } catch (e) {
      if (generation === this.communityDraftGeneration) {
        this.communityDraftMessage = e instanceof Error ? e.message : '保存失败，请重试';
      }
    } finally { if (generation === this.communityDraftGeneration) { this.communityDraftBusy = false; } }
  }

  async loadCommunity(): Promise<void> {
    this.clearCommunity();
    const classroom = this.data.classes[this.selected];
    if (!classroom || !this.active || !this.foreground || this.role !== 'teacher') { return; }
    const generation = this.communityGeneration;
    try {
      const path = '/v1/teacher/classes/' + encodeURIComponent(classroom.id) + '/community-materials';
      const page = JSON.parse(await this.request(path, http.RequestMethod.GET)) as CommunityPage;
      if (!validCommunityPage(page)) { throw new Error('素材格式错误'); }
      if (!this.active || !this.foreground || this.tab !== 8 || generation !== this.communityGeneration ||
        this.data.classes[this.selected]?.id !== classroom.id) { return; }
      this.communityItems = page.materials; this.communityLoadedClass = classroom.id;
      if (this.communitySegment && !communitySegments(page.materials).some((item: CommunityMaterial) =>
        communitySegmentKey(item) === this.communitySegment)) { this.communitySegment = ''; }
    } catch (e) {
      if (generation === this.communityGeneration && this.active && this.foreground) {
        if (e instanceof Error && e.message === '当前账号没有操作权限') { this.clearCommunityDraft(); }
        this.communityError = '素材已不可用，请刷新后重试';
      }
    }
  }

  async refreshNotifications(): Promise<void> {
    this.threads = [];
    try {
      const raw = await this.request('/v1/app/teacher/discussions', http.RequestMethod.GET);
      const page = JSON.parse(raw) as DiscussionPage;
      if (!Array.isArray(page.items)) { throw new Error('通知格式错误'); }
      if (!this.active || !this.foreground) { this.clearDiscussionCache(); return; }
      if (this.active) { this.threads = page.items; }
      this.unreadCount = page.items.reduce((sum: number, t: DiscussionItem) => sum + t.unread, 0);
      if (this.threadId && !this.threads.some((t: DiscussionItem) => t.id === this.threadId)) {
        this.threadId = ''; this.messages = []; this.discussionText = '';
      }
    } catch (e) {
      this.clearDiscussionCache();
      throw new Error('讨论已不可用，请重新刷新');
    }
  }

  async loadDiscussionNotifications(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; this.threadId = ''; this.messages = [];
    this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
    try { await this.refreshNotifications(); }
    catch (e) { this.message = e instanceof Error ? e.message : '加载通知失败'; }
    finally { this.busy = false; }
  }

  @Builder
  DiscussionNotifications() {
    Column({ space: 10 }) {
      this.Title('家校留言通知')
      Button('刷新通知').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadDiscussionNotifications(); })
      if (this.threadId) {
        Button('返回通知').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadDiscussionNotifications(); })
        ForEach(this.messages, (m: DiscussionMessage) => {
          Text((m.mine ? '我' : '家长') + ' · ' + m.body).fontColor(INK).width('100%')
            .padding(10).backgroundColor(m.mine ? TINT : Color.White).borderRadius(12)
        }, (m: DiscussionMessage) => m.sequence.toString())
        if (this.moreMessages) {
          Button('加载后续消息').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(async () => {
              this.busy = true;
              try { await this.fetchMessages(true); }
              catch (e) { this.threadId = ''; this.messages = []; this.message = '讨论已不可用'; }
              finally { this.busy = false; }
            })
        }
        TextInput({ text: this.discussionText, placeholder: '输入回复' }).enabled(!this.busy)
          .onChange((v: string) => { this.discussionText = v; })
        Button('发送回复').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.sendDiscussion(); })
      } else {
        if (this.threads.length === 0) { Text('暂无获准查看的讨论').fontColor(MUTED) }
        ForEach(this.threads, (t: DiscussionItem) => {
          Button(t.nickname + ' · ' + t.class_name + ' · ' + (t.kind === 'task' ? '任务' : '问题') +
            ' · 未读 ' + t.unread).backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.selectDiscussion(t.id); })
        }, (t: DiscussionItem) => t.id + ':' + t.unread.toString())
      }
    }.width('100%')
  }
  async loadQuestions(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; this.questionItems = []; this.draftId = '';
    try {
      const raw = await this.request('/v1/app/teacher/questions', http.RequestMethod.GET);
      const page = JSON.parse(raw) as QuestionPage;
      if (!Array.isArray(page.items)) { throw new Error('工单格式错误'); }
      if (this.active) { this.questionItems = page.items; }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载工单失败'; }
    finally { this.busy = false; }
  }

  async fetchMessages(append: boolean): Promise<void> {
    const id = this.threadId;
    if (!id) { return; }
    const after = append && this.messages.length ? this.messages[this.messages.length - 1].sequence : 0;
    const path = '/v1/app/teacher/discussions/' + encodeURIComponent(id);
    const raw = await this.request(path + '/messages?after=' + after.toString(), http.RequestMethod.GET);
    const page = JSON.parse(raw) as MessagePage;
    if (!Array.isArray(page.items) || !this.active || !this.foreground || id !== this.threadId) { return; }
    this.messages = append ? this.messages.concat(page.items) : page.items;
    this.moreMessages = page.hasMore;
    if (this.messages.length) {
      const read = new ReadPositionBody(); read.sequence = this.messages[this.messages.length - 1].sequence;
      await this.request(path + '/read', http.RequestMethod.POST, JSON.stringify(read));
    }
  }

  async selectDiscussion(id: string): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; this.threadId = id; this.messages = [];
    this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
    try { await this.fetchMessages(false); }
    catch (e) { this.threadId = ''; this.messages = []; this.message = e instanceof Error ? e.message : '讨论已不可用'; }
    finally { this.busy = false; }
  }

  async sendDiscussion(): Promise<void> {
    const bodyText = this.discussionText.trim();
    if (this.busy || !this.threadId || !bodyText || bodyText.length > 2000) { return; }
    if (!this.messageKey || this.messageBody !== bodyText) {
      this.messageKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
      this.messageBody = bodyText;
    }
    const body = new SendMessageBody(); body.clientId = this.messageKey; body.body = bodyText;
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/app/teacher/discussions/' + encodeURIComponent(this.threadId) + '/messages',
        http.RequestMethod.POST, JSON.stringify(body));
      this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
      await this.fetchMessages(false);
    } catch (e) { this.message = e instanceof Error ? e.message : '发送失败，可重试'; }
    finally { this.busy = false; }
  }

  async sendDraft(item: QuestionItem): Promise<void> {
    if (this.busy) { return; }
    if (!this.draftAnswer.trim() || this.draftAnswer.length > 1000 ||
      !this.draftQuote.trim() || !item.sourceText.includes(this.draftQuote)) {
      this.message = '请填写补答，并选择书页中的原文作为依据'; return;
    }
    const body = new AnswerDraft();
    body.expectedRevision = item.revision; body.answer = this.draftAnswer.trim(); body.quote = this.draftQuote;
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/app/teacher/questions/' + encodeURIComponent(item.id) + '/drafts',
        http.RequestMethod.POST, JSON.stringify(body));
      this.draftId = ''; this.draftAnswer = ''; this.draftQuote = '';
      this.questionItems = [];
      const raw = await this.request('/v1/app/teacher/questions', http.RequestMethod.GET);
      this.questionItems = (JSON.parse(raw) as QuestionPage).items;
      this.message = '补答已提交审核，审核前不会播放';
    } catch (e) { this.message = e instanceof Error ? e.message : '提交失败'; }
    finally { this.busy = false; }
  }

  @Builder
  CommunityDraftEditor() {
    Column({ space: 8 }) {
      this.Title('共读编排草稿')
      TextInput({ text: this.communityIntroduction, placeholder: '输入开场引导语' }).maxLength(500)
        .enabled(!this.communityDraftBusy).onChange((value: string) => {
          this.communityIntroduction = value; this.communityDraftDirty = true; this.communityDraftMessage = '';
        })
      ForEach(this.communityDraftItems, (entry: CommunityDraftInput, index: number) => {
        Column({ space: 6 }) {
          Text((index + 1).toString() + ' · ' + (this.communityItems.find((item: CommunityMaterial) => item.id === entry.id)?.text || '素材暂不可用，请刷新或移除'))
            .fontColor(INK)
          TextInput({ text: entry.guidance, placeholder: '输入本段引导语' }).maxLength(500)
            .enabled(!this.communityDraftBusy).onChange((value: string) => { this.editCommunityGuidance(index, value); })
          Row({ space: 8 }) {
            Button('上移').enabled(!this.communityDraftBusy && index > 0).onClick(() => { this.moveCommunityDraft(index, -1); })
            Button('下移').enabled(!this.communityDraftBusy && index + 1 < this.communityDraftItems.length)
              .onClick(() => { this.moveCommunityDraft(index, 1); })
            Button('移除').enabled(!this.communityDraftBusy).onClick(() => {
              this.changeCommunityDraft(this.communityDraftItems.filter((item: CommunityDraftInput) => item.id !== entry.id));
            })
          }
        }.width('100%').padding(10).backgroundColor(Color.White).borderRadius(14)
      }, (entry: CommunityDraftInput, index: number) => entry.id + ':' + index.toString())
      Button('预览已保存草稿').enabled(!this.communityDraftDirty && !this.communityDraftBusy && this.communityDraftRevision > 0)
        .onClick(() => { this.loadCommunityPresentation(1); })
      Button('保存草稿').enabled(this.communityDraftDirty && !this.communityDraftBusy)
        .onClick(() => { this.saveCommunityDraft(); })
      Button(this.communityDraftDirty ? '放弃修改并关闭' : '关闭草稿').enabled(!this.communityDraftBusy)
        .onClick(() => { this.clearCommunityDraft(); })
    }.width('100%')
  }

  @Builder
  CommunityPresentation() {
    Column({ space: 8 }) {
      this.Title(this.communityPresentationMode === 1 ? '全班展示预览' : '已发布的全班展示')
      if (this.communityPresentationError) { Text(this.communityPresentationError).fontColor(MUTED) }
      if (this.communityDisplay.introduction) { Text(this.communityDisplay.introduction).fontColor(INK) }
      if (this.communityDisplay.version === 0 && !this.communityPresentationBusy) { Text('暂无可展示的编排').fontColor(MUTED) }
      ForEach(this.communityDisplay.items, (item: CommunityDisplayItem, index: number) => {
        Column({ space: 6 }) {
          if (item.material) {
            Text(item.material.text).fontColor(INK).fontSize(18)
            if (item.guidance) { Text(item.guidance).fontColor(ACCENT) }
          } else { Text('素材已失效，请返回草稿替换').fontColor(MUTED) }
        }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(16)
      }, (item: CommunityDisplayItem, index: number) => index.toString() + ':' + (item.material?.id || ''))
      if (this.communityPresentationMode === 1) {
        Button('确认发布').enabled(!this.communityPresentationBusy && this.communityDisplay.version > 0 &&
          this.communityDisplay.items.length > 0 && this.communityDisplay.items.every((item: CommunityDisplayItem) => !!item.material))
          .onClick(() => { this.publishCommunityDraft(); })
      }
      Button('返回素材与草稿').enabled(!this.communityPresentationBusy).onClick(() => { this.clearCommunityPresentation(); })
    }.width('100%')
  }

  @Builder
  CommunityBoard() {
    Column({ space: 10 }) {
      if (this.communityPresentationMode === 0) {
        this.Title('班级匿名共读素材')
        Text('仅展示已审核且当前获准的内容。').fontSize(14).fontColor(MUTED)
        Button('刷新素材').backgroundColor(TINT).fontColor(ACCENT).enabled(!!this.data.classes[this.selected])
          .onClick(() => { this.loadCommunity(); })
      }
      if (this.communityDraftMessage) { Text(this.communityDraftMessage).fontColor(ACCENT) }
      if (this.communityPresentationMode !== 0) { this.CommunityPresentation() }
      else if (this.communityDraftOpen) { this.CommunityDraftEditor() }
      else {
        Button('打开编排草稿').enabled(!this.communityDraftBusy && !!this.data.classes[this.selected])
          .onClick(() => { this.openCommunityDraft(); })
      }
      if (this.communityPresentationMode === 0) {
        Button('全班展示').enabled(!!this.data.classes[this.selected] && !this.communityDraftDirty && !this.communityDraftBusy)
          .onClick(() => { this.loadCommunityPresentation(2); })
      }
      if (this.communityPresentationMode === 0) {
      if (this.communityError) { Text(this.communityError).fontColor(MUTED) }
      else if (this.communityLoadedClass && this.communityItems.length === 0) {
        Text('暂无获准展示的素材').fontColor(MUTED)
      }
      if (this.communityLoadedClass) {
        Text('按主题筛选').fontSize(14).fontColor(MUTED)
        Button('全部主题').backgroundColor(!this.communityTopic ? TINT : '#F3F6FA').fontColor(ACCENT)
          .onClick(() => { this.communityTopic = ''; })
        ForEach(communityTopics(), (topic: string) => {
          Button(topic).backgroundColor(this.communityTopic === topic ? TINT : '#F3F6FA').fontColor(ACCENT)
            .onClick(() => { this.communityTopic = topic; })
        }, (topic: string) => topic)
        Text('按书段筛选').fontSize(14).fontColor(MUTED)
        Button('全部片段').backgroundColor(!this.communitySegment ? TINT : '#F3F6FA').fontColor(ACCENT)
          .onClick(() => { this.communitySegment = ''; })
        ForEach(communitySegments(this.communityItems), (item: CommunityMaterial) => {
          Button(this.packTitle(item.packId) + ' · ' + item.segmentId)
            .backgroundColor(this.communitySegment === communitySegmentKey(item) ? TINT : '#F3F6FA').fontColor(ACCENT)
            .onClick(() => { this.communitySegment = communitySegmentKey(item); })
        }, (item: CommunityMaterial) => communitySegmentKey(item))
        if (filterCommunity(this.communityItems, this.communitySegment, this.communityTopic).length === 0 && this.communityItems.length > 0) {
          Text('没有匹配的素材').fontColor(MUTED)
        }
      }
      ForEach(filterCommunity(this.communityItems, this.communitySegment, this.communityTopic), (item: CommunityMaterial) => {
        Column({ space: 8 }) {
          Text((item.kind === 'question' ? '匿名问题' : item.kind === 'suggestion' ? '匿名建议' : '匿名想法') + ' · ' + item.topic).fontSize(14).fontColor(ACCENT)
          Text(item.text).fontSize(17).fontColor(INK)
          Text(this.packTitle(item.packId) + ' · 片段 ' + item.segmentId).fontSize(13).fontColor(MUTED)
          if (this.communityDraftOpen && this.communityPresentationMode === 0) {
            Button('加入编排').enabled(!this.communityDraftBusy && this.communityDraftItems.length < 30 &&
              !this.communityDraftItems.some((entry: CommunityDraftInput) => entry.id === item.id))
              .onClick(() => { this.addCommunityDraft(item); })
          }
        }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(16)
      }, (item: CommunityMaterial) => item.id)
      }
    }.width('100%')
  }

  @Builder
  QuestionInbox() {
    Column({ space: 10 }) {
      this.Title('获准查看的待答问题')
      Button('刷新工单').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadQuestions(); })
      if (this.questionItems.length === 0) { Text('暂无获准查看的工单').fontColor(MUTED) }
      ForEach(this.questionItems, (item: QuestionItem) => {
        Column({ space: 8 }) {
          Text(item.nickname + ' · ' + item.title + ' 第 ' + item.page + ' 页').fontColor(INK)
          Text(item.question).fontSize(17).fontColor(ACCENT)
          Text('书页原文：' + item.sourceText).fontSize(14).fontColor(MUTED)
          Text('草稿版本 ' + item.revision + ' · 提交后需审核')
          Text(item.status === 'approved' ? '已通过审核' : item.status === 'rejected' ? '已退回' :
            item.status === 'pending' ? '等待审核' : '尚未补答').fontColor(ACCENT)
          if (item.reviewReason) { Text('审核意见：' + item.reviewReason).fontColor(MUTED) }
          if (this.draftId === item.id) {
            TextInput({ text: this.draftQuote, placeholder: '输入原文中的依据' })
              .onChange((v: string) => { this.draftQuote = v; })
            TextInput({ text: this.draftAnswer, placeholder: '填写补答' })
              .onChange((v: string) => { this.draftAnswer = v; })
            Button('提交审核').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
              .onClick(() => { this.sendDraft(item); })
            Button('取消').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.draftId = ''; })
          } else {
            Button('填写补答').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.draftId = item.id; this.draftAnswer = ''; this.draftQuote = ''; })
          }
        }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(16)
      }, (item: QuestionItem) => item.id + ':' + item.revision.toString() + ':' + item.status + ':' + (this.draftId === item.id).toString())
    }.width('100%')
  }
  async logout(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true;
    try { await this.request('/v1/auth/' + this.role + '/logout', http.RequestMethod.POST); this.message = '已退出'; }
    catch (e) { this.message = '本机已退出，服务端注销未确认'; }
    finally {
      this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = '';
      try { await clearSession(this.role); } catch (e) { this.message = '本机安全存储清理失败，请检查系统存储'; }
      this.clearDiscussionCache(); this.clearTiers(); this.clearNarration(); this.clearEvidence(); this.clearGrouping(); this.clearCommunity(); this.clearCommunityDraft(); this.questionItems = []; this.draftId = '';
      this.token = ''; this.password = ''; this.signedIn = false; this.data = new Dashboard();
      this.selected = 0; this.tab = 0; this.confirm = false; this.requestKey = ''; this.busy = false;
      this.className = ''; this.classRequestKey = ''; this.inviteCode = ''; this.inviteClassId = ''; this.editTaskId = ''; this.editRevision = 0;
    }
  }
  prepare(): void {
    if (!this.data.packs[this.packIndex]) { this.message = '请选择已发布的绘本'; return; }
    if (this.role === 'parent' && !this.data.children[this.selected]) { return; }
    if (this.role === 'teacher' && !this.data.classes[this.selected]) { return; }
    if (this.role === 'teacher' && this.data.packs[this.packIndex].classId &&
      this.data.packs[this.packIndex].classId !== this.data.classes[this.selected].id) {
      this.message = '此绘本仅供所属班级使用'; return;
    }
    this.requestKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    if (this.role === 'teacher') {
      const classroom = this.data.classes[this.selected];
      this.taskTier = ''; this.loadTiers();
      this.taskChildren = classroom.enrollments.filter((e: Enrollment) => e.status === 'active')
        .map((e: Enrollment) => e.childId);
      if (this.taskChildren.length === 0) { this.message = '班级暂无已授权孩子'; return; }
      this.taskSegments = this.data.packs[this.packIndex].segmentIds.slice();
      this.taskActivityMode = 'reading';
      const now = new Date();
      this.taskDue = now.getFullYear().toString().padStart(4, '0') + '-' +
        (now.getMonth() + 1).toString().padStart(2, '0') + '-' + now.getDate().toString().padStart(2, '0');
    }
    this.confirm = true;
  }
  beginTaskEdit(task: Task): void {
    if (this.busy || task.cancelled || task.revision !== task.currentRevision) { return; }
    const index = this.data.packs.findIndex((p: Pack) => p.id === task.packId);
    if (index < 0) { this.message = '绘本已不可用'; return; }
    this.editTaskId = task.id; this.editRevision = task.revision; this.packIndex = index;
    this.taskSegments = task.segmentIds.slice();
    this.taskActivityMode = task.activityMode || 'reading';
    const related = this.data.classes[this.selected].tasks.filter((t: Task) => t.id === task.id && !t.cancelled);
    const students: StudentProgress[] = [];
    related.forEach((t: Task) => { t.students.forEach((s: StudentProgress) => {
      if (!students.some((v: StudentProgress) => v.childId === s.childId)) { students.push(s); }
    }); });
    this.taskChildren = students.map((s: StudentProgress) => s.childId);
    this.editStarted = students.filter((s: StudentProgress) => s.status !== 'pending').map((s: StudentProgress) => s.childId);
    this.taskDue = task.dueDate; this.confirm = true; this.tab = 1;
    this.message = '修改任务 · 已开始或完成的学生保留原版本，人工分组保留原页段和档位';
  }
  async cancelTask(id: string): Promise<void> {
    if (this.busy || this.cancelId !== id) { return; }
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/teacher/tasks/' + encodeURIComponent(id) + '/cancel', http.RequestMethod.POST);
      this.cancelId = ''; this.message = '任务已撤销';
      try { await this.refresh(); } catch (e) { this.message = '任务已撤销，请稍后刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '撤销失败，请重试'; }
    finally { this.busy = false; }
  }
  async submit(): Promise<void> {
    if (this.busy || !this.confirm) { return; }
    this.busy = true; this.message = '';
    const pack = this.data.packs[this.packIndex];
    try {
      if (this.role === 'teacher') {
        if (!this.taskSegments.length || !this.taskChildren.length || !/^\d{4}-\d{2}-\d{2}$/.test(this.taskDue)) {
          this.message = '请选择孩子、页段和截止日期'; return;
        }
        if (this.editTaskId) {
          const body = new ReviseBody(); body.expectedRevision = this.editRevision; body.packId = pack.id;
          body.segmentIds = this.taskSegments.slice(); body.childIds = this.taskChildren.slice(); body.dueDate = this.taskDue;
          body.activityMode = this.taskActivityMode;
          await this.request('/v1/teacher/tasks/' + encodeURIComponent(this.editTaskId), http.RequestMethod.PATCH, JSON.stringify(body));
        } else {
          if (this.taskTier) {
            const setting = this.tiers.find((t: TierSetting) => t.tier === this.taskTier);
            if (!setting || this.tierLoadedClass !== this.data.classes[this.selected].id) {
              this.message = '请重新加载班级档位'; return;
            }
            const body = new TierPublishBody();
            body.classId = this.data.classes[this.selected].id; body.packId = pack.id; body.requestKey = this.requestKey;
            body.segmentIds = this.taskSegments.slice(); body.childIds = this.taskChildren.slice(); body.dueDate = this.taskDue;
            body.activityMode = this.taskActivityMode;
            body.tier = setting.tier; body.tierRevision = setting.revision;
            await this.request('/v1/teacher/tasks', http.RequestMethod.POST, JSON.stringify(body));
          } else {
            const body = new PublishBody();
            body.classId = this.data.classes[this.selected].id; body.packId = pack.id; body.requestKey = this.requestKey;
            body.segmentIds = this.taskSegments.slice(); body.childIds = this.taskChildren.slice(); body.dueDate = this.taskDue;
            body.activityMode = this.taskActivityMode;
            await this.request('/v1/teacher/tasks', http.RequestMethod.POST, JSON.stringify(body));
          }
        }
      } else {
        const body = new PlanBody();
        body.pack_id = pack.id; body.segment_ids = pack.segmentIds;
        body.start_date = new Date().toISOString().slice(0, 10); body.end_date = body.start_date;
        await this.request('/v1/children/' + this.data.children[this.selected].id + '/family-plans',
          http.RequestMethod.POST, JSON.stringify(body), this.requestKey);
      }
      const revised = this.editTaskId.length > 0;
      this.confirm = false; this.requestKey = ''; this.editTaskId = ''; this.editRevision = 0;
      this.tab = 0;
      const success = this.role === 'teacher' ? (revised ? '任务已修订' : '任务已发布') : '今日家庭计划已创建';
      try { await this.refresh(); this.message = success; }
      catch (e) { this.message = success + '，看板刷新失败，请稍后刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '操作失败，可重试同一请求'; }
    finally { this.busy = false; }
  }
  @Builder
  Title(text: string) {
    Row({ space: 9 }) {
      Image(text === '已发布绘本' || text === '最近阅读' ? $r('app.media.page_content') :
        text.includes('登录') ? $r('app.media.page_settings') : $r('app.media.page_focus'))
        .width(32).height(32).objectFit(ImageFit.Contain)
      Text(text).fontSize(18).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
    }.width('100%')
  }
  @Builder
  Banner() {
    Stack() {
      Image(this.signedIn && this.tab === 1 ? $r('app.media.page_library') : $r('app.media.page_sky'))
        .width('100%').height(146).objectFit(ImageFit.Cover)
      Row({ space: 4 }) {
        Column({ space: 6 }) {
          Text(this.role === 'parent' ? '家庭阅读空间' : '班级阅读工作台').fontSize(20).fontWeight(FontWeight.Bolder).fontColor('#142744')
          Text(this.signedIn ? '已登录 · 授权数据' : '登录以查看阅读数据').fontSize(13).fontColor(MUTED)
        }.alignItems(HorizontalAlign.Start).padding(10).backgroundColor('#EDFFFFFF').borderRadius(16).layoutWeight(1)
        if (this.signedIn && this.tab === 1) {
          Blank().width('40%')
        } else {
          ReadingCharacter()
        }
      }.width('100%').padding(12)
    }.width('100%').height(146).borderRadius(22).clip(true)
  }
  @Builder
  Login() {
    Column({ space: 12 }) {
      this.Title(this.role === 'parent' ? '家长账号登录' : '教师账号登录')
      Text('连接正式服务后查看授权数据。密码和令牌仅在本次运行期间使用。')
        .fontSize(14).fontColor(MUTED)
      Text('服务地址').fontSize(13).fontColor(MUTED).width('100%')
      TextInput({ text: this.address, placeholder: '服务地址' }).backgroundColor(PAPER).borderRadius(12).onChange((v: string) => { this.address = v.trim(); })
      Text('账号').fontSize(13).fontColor(MUTED).width('100%')
      TextInput({ text: this.username, placeholder: '账号' }).backgroundColor(PAPER).borderRadius(12).onChange((v: string) => { this.username = v; })
      Text('密码').fontSize(13).fontColor(MUTED).width('100%')
      TextInput({ text: this.password, placeholder: '密码' }).type(InputType.Password).backgroundColor(PAPER).borderRadius(12)
        .onChange((v: string) => { this.password = v; })
      Button('登录').borderRadius(22).backgroundColor(ACCENT).fontColor(Color.White).width('100%').enabled(!this.busy).onClick(() => { this.login(); })
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  @Builder
  ClassManagement() {
    Column({ space: 10 }) {
      this.Title('班级管理')
      Text('我的教师账号编号 · ' + this.data.accountId).fontSize(13).fontColor(MUTED)
      TextInput({ text: this.className, placeholder: '班级名称' }).enabled(!this.busy)
        .onChange((v: string) => { if (v !== this.className) { this.className = v; this.classRequestKey = ''; } })
      Button('创建班级').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
        .onClick(() => { this.createClassroom(); })
      ForEach(this.data.teacherInvitations || [], (invite: TeacherInvitation) => {
        Text('任课邀请 · ' + invite.className)
        Button('接受邀请').enabled(!this.busy).onClick(() => { this.teachingAction('accept', invite.id); })
      }, (invite: TeacherInvitation) => invite.id)
      if (this.data.classes[this.selected]) {
        Text('当前班级 · ' + this.data.classes[this.selected].name).fontSize(15)
        Button('生成 24 小时班码').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.createInvite(); })
        if (this.inviteCode && this.inviteClassId === this.data.classes[this.selected].id) {
          Text('班码 ' + this.inviteCode).fontSize(22).fontWeight(FontWeight.Bold)
        }
        if (this.data.classes[this.selected].isLead) {
          this.Title('任课教师')
          TextInput({ text: this.teacherAccount, placeholder: '教师账号编号' })
            .onChange((v: string) => { this.teacherAccount = v; })
          Button('邀请任课教师').enabled(!this.busy).onClick(() => { this.teachingAction('invite'); })
          ForEach(this.data.classes[this.selected].teachers, (t: Teaching) => {
            Text(t.accountId + (t.role === 'lead' ? ' · 班主任' : ' · 任课教师'))
            if (t.role === 'teacher') {
              if (this.endTeachingId === t.id) {
                Button('确认结束任教').enabled(!this.busy).onClick(() => { this.teachingAction('end', t.id); })
                Button('取消').onClick(() => { this.endTeachingId = ''; })
              } else {
                Button('结束任教').enabled(!this.busy).onClick(() => { this.endTeachingId = t.id; })
              }
            }
          }, (t: Teaching) => t.id + ':' + this.endTeachingId)
        }
        this.Title('入班申请与名册')
        ForEach(this.data.classes[this.selected].enrollments, (e: Enrollment) => {
          Column({ space: 6 }) {
            Text(e.nickname + (e.status === 'active' ? ' · 已入班' : ' · 等待审批'))
            if (e.status === 'pending') {
              Button('批准').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                .onClick(() => { this.decideEnrollment(e.id, true); })
              Button('拒绝').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy
              ).onClick(() => { this.decideEnrollment(e.id, false); })
            }
          }.width('100%').padding(8).backgroundColor(TINT).borderRadius(10)
        }, (e: Enrollment) => e.id + ':' + e.status)
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  Selector() {
    Column({ space: 8 }) {
      this.Title(this.role === 'parent' ? '选择孩子' : '选择班级')
      if (this.role === 'parent') {
        ForEach(this.data.children, (c: Child, i: number) => {
          Button(c.nickname).width('100%').backgroundColor(i === this.selected ? TINT : '#F3F6FA').fontColor(i === this.selected ? ACCENT : MUTED).border({ width: 1, color: i === this.selected ? '#76DA84' : '#F3F6FA' })
            .enabled(!this.busy).onClick(() => { this.selected = i; this.confirm = false; this.detailId = ''; })
        }, (c: Child, i: number) => c.id + ':' + (i === this.selected).toString())
        if (this.data.children.length === 0) { Text('暂无授权孩子') }
      } else {
        ForEach(this.data.classes, (c: Classroom, i: number) => {
          Button(c.name).width('100%').backgroundColor(i === this.selected ? TINT : '#F3F6FA').fontColor(i === this.selected ? ACCENT : MUTED).border({ width: 1, color: i === this.selected ? '#76DA84' : '#F3F6FA' })
            .enabled(!this.busy && !this.communityDraftDirty && !this.communityDraftBusy).onClick(() => {
              this.selected = i; this.confirm = false; this.editTaskId = ''; this.editRevision = 0;
              this.clearStorySelection(); this.storyApplicationId = ''; this.storyStatus = '';
              if (this.data.packs[this.packIndex]?.classId && this.data.packs[this.packIndex].classId !== c.id) {
                this.packIndex = this.data.packs.findIndex((p: Pack) => !p.classId || p.classId === c.id);
              }
              this.detailId = ''; this.inviteCode = ''; this.clearTiers(); this.clearEvidence(); this.clearGrouping();
              this.clearNarration(); this.clearCommunity(); this.clearCommunityDraft(); this.communitySegment = ''; this.communityTopic = '';
              if (this.tab === 5) { this.loadTiers(); }
              if (this.tab === 7) { this.loadNarration(); }
              if (this.tab === 8) { this.loadCommunity(); }
            })
        }, (c: Classroom, i: number) => c.id + ':' + (i === this.selected).toString())
        if (this.data.classes.length === 0) { Text('暂无任教班级') }
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  @Builder
  Catalog() {
    Column({ space: 10 }) {
      this.Title('已发布绘本')
      if (this.data.classes[this.selected]) {
        Text('向「' + this.data.classes[this.selected].name + '」提交教学绘本').fontSize(16).fontColor(INK)
        Text('选择范围为 class_teaching 的 StoryPack ZIP，审核通过后仅本班可分配。').fontSize(13).fontColor(MUTED)
        Button('选择教学书包').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.pickStory(); })
        if (this.storySelected) {
          Button('确认使用权并提交审核').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
            .onClick(() => { this.submitStory(); })
          Button('取消提交').enabled(!this.busy).onClick(() => { this.clearStorySelection(); })
        }
        if (this.storyApplicationId) {
          Text(this.storyStatus).fontColor(MUTED)
          Button('查询审核状态').enabled(!this.busy).onClick(() => { this.refreshStoryStatus(); })
        }
      }
      if (this.data.packs.length === 0) { Text('暂无可用的公开绘本') }
      ForEach(this.data.packs, (p: Pack, i: number) => {
        if (!p.classId || p.classId === this.data.classes[this.selected]?.id) {
        Button((i === this.packIndex ? '✓ ' : '') + p.title).width('100%')
          .backgroundColor(i === this.packIndex ? TINT : '#F3F6FA').fontColor(i === this.packIndex ? ACCENT : MUTED).border({ width: 1, color: i === this.packIndex ? '#76DA84' : '#F3F6FA' })
          .enabled(!this.busy).onClick(() => {
            this.packIndex = i;
            if (this.editTaskId) { this.taskSegments = p.segmentIds.slice(); } else { this.confirm = false; }
          })
        }
      }, (p: Pack, i: number) => p.id + ':' + (i === this.packIndex).toString())
      if (this.data.packs.length > 0) {
        if (!this.confirm) {
          Button(this.role === 'parent' ? '创建今日家庭计划' : '发布班级任务').backgroundColor(ACCENT).width('100%')
            .enabled(this.role === 'parent' ? this.data.children.length > 0 : this.data.classes.length > 0)
            .onClick(() => { this.prepare(); })
        } else {
          Text(this.editTaskId ? '确认修订任务？未开始的分配将更新，已开始和完成的记录保留原版本。' :
            this.role === 'parent' ? '为所选孩子创建今日全书计划？' : '确认向所选学生发布任务？')
          if (this.role === 'teacher' && this.data.classes[this.selected]) {
            if (this.editTaskId) {
              Text('当前版本 ' + this.editRevision + ' · 已开始或完成 ' + this.editStarted.length +
                ' 人保留原版，未开始的分配将按新名单调整。').fontSize(13).fontColor(MUTED)
            }
            Text('选择学生 · 已选 ' + this.taskChildren.length + ' 人').fontWeight(FontWeight.Bold)
            ForEach(this.data.classes[this.selected].enrollments.filter((e: Enrollment) => e.status === 'active'), (e: Enrollment) => {
              Button((this.taskChildren.indexOf(e.childId) >= 0 ? '✓ ' : '') + e.nickname)
                .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => {
                  this.taskChildren = this.taskChildren.indexOf(e.childId) >= 0 ?
                    this.taskChildren.filter((id: string) => id !== e.childId) : this.taskChildren.concat([e.childId]);
                })
            }, (e: Enrollment) => e.id + ':' + (this.taskChildren.indexOf(e.childId) >= 0).toString())
            Text('任务类型').fontWeight(FontWeight.Bold)
            Row({ space: 8 }) {
              ForEach(['reading', 'recitation'], (mode: string) => {
                Button((this.taskActivityMode === mode ? '✓ ' : '') + (mode === 'reading' ? '朗读' : '背诵'))
                  .layoutWeight(1).enabled(!this.busy)
                  .backgroundColor(this.taskActivityMode === mode ? ACCENT : TINT)
                  .fontColor(this.taskActivityMode === mode ? Color.White : ACCENT)
                  .onClick(() => { this.taskActivityMode = mode; })
              }, (mode: string) => mode + ':' + (this.taskActivityMode === mode).toString())
            }
            Text('选择阅读页段 · 已选 ' + this.taskSegments.length + ' 段').fontWeight(FontWeight.Bold)
            ForEach(this.data.packs[this.packIndex].segments, (s: Segment) => {
              Button((this.taskSegments.indexOf(s.id) >= 0 ? '✓ ' : '') + '第 ' + s.page + ' 页 · ' + s.text)
                .width('100%').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => {
                  this.taskSegments = this.taskSegments.indexOf(s.id) >= 0 ?
                    this.taskSegments.filter((id: string) => id !== s.id) : this.taskSegments.concat([s.id]);
                })
            }, (s: Segment) => s.id + ':' + (this.taskSegments.indexOf(s.id) >= 0).toString())
            Text('截止日期（年-月-日）').fontSize(13)
            TextInput({ text: this.taskDue, placeholder: 'YYYY-MM-DD' }).enabled(!this.busy)
              .onChange((v: string) => { this.taskDue = v.trim(); })
            if (!this.editTaskId) {
              Text('任务档位（可选）').fontSize(13)
              Button('不使用档位').enabled(!this.busy).backgroundColor(!this.taskTier ? ACCENT : TINT)
                .onClick(() => { this.taskTier = ''; })
              ForEach(this.tiers, (t: TierSetting) => {
                Button((this.taskTier === t.tier ? '✓ ' : '') +
                  (t.tier === 'basic' ? '基础' : t.tier === 'advanced' ? '进阶' : '高阶') +
                  ' · ' + t.targetMinutes + ' 分钟 · ' + t.questionCount + ' 次互动')
                  .enabled(!this.busy).backgroundColor(TINT).fontColor(ACCENT)
                  .onClick(() => { this.taskTier = t.tier; })
              }, (t: TierSetting) => t.tier + ':' + (this.taskTier === t.tier).toString())
            }
            Text('完成条件 · 所选页段全部读完').fontSize(13).fontColor(MUTED)
          }
          Button('确认提交').borderRadius(22).backgroundColor(ACCENT).fontColor(Color.White).width('100%').enabled(!this.busy).onClick(() => { this.submit(); })
          Button('取消').backgroundColor(TINT).fontColor(ACCENT).width('100%').enabled(!this.busy).onClick(() => { this.confirm = false; this.editTaskId = ''; this.editRevision = 0; })
        }
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  @Builder
  ParentReport() {
    if (this.data.children[this.selected]) {
      Column({ space: 10 }) {
        this.Title('本周阅读报告')
        Text('周起始 ' + this.data.weekStart).fontSize(13).fontColor(MUTED)
        Row() {
          ForEach(this.data.children[this.selected].daysMs, (ms: number, i: number) => {
            Column({ space: 4 }) {
              Text(Math.floor(ms / 60000) + '分').fontSize(10)
              Text(['一','二','三','四','五','六','日'][i]).fontSize(12)
            }.layoutWeight(1)
          }, (ms: number, i: number) => i.toString())
        }
        Text('提问 ' + this.data.children[this.selected].questions + ' 次')
        this.Title('家庭计划')
        ForEach(this.data.children[this.selected].plans, (p: Plan) => {
          Text(p.packId + ' · ' + p.startDate + ' 至 ' + p.endDate).fontSize(14)
        }, (p: Plan) => p.id)
        this.Title('最近阅读')
        ForEach(this.data.children[this.selected].recent, (r: Recent) => {
          Text(r.bookId + ' · ' + Math.floor(r.effectiveMs / 1000) + ' 秒 · ' +
            (r.finished ? '已完成' : '未完成')).fontSize(14)
        }, (r: Recent) => r.id + ':' + r.finished.toString() + ':' + r.effectiveMs.toString())
      }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
    }
  }
  @Builder
  NarrationSettings() {
    Column({ space: 10 }) {
      this.Title('绘本听法与解锁')
      Text('听法规则独立于学生档位。选择同一本书的三种已发布资源。').fontColor(MUTED)
      Button('加载听法规则').enabled(!this.busy && !!this.data.classes[this.selected])
        .onClick(() => { this.loadNarration(); })
      if (this.narrationClass === this.data.classes[this.selected]?.id) {
        ForEach(this.data.packs, (p: Pack, i: number) => {
          Column({ space: 4 }) {
            Text(p.title + ' · ' + p.id).fontColor(INK).fontSize(13)
            Row({ space: 4 }) {
              Button('基础').backgroundColor(this.narrationBasic === i ? ACCENT : TINT).fontColor(this.narrationBasic === i ? Color.White : ACCENT)
                .enabled(!this.busy).onClick(() => { this.selectNarrationBasic(i); })
              Button('细节').backgroundColor(this.narrationDetail === i ? ACCENT : TINT).fontColor(this.narrationDetail === i ? Color.White : ACCENT)
                .enabled(!this.busy).onClick(() => { this.narrationDetail = i; })
              Button('思考').backgroundColor(this.narrationThinking === i ? ACCENT : TINT).fontColor(this.narrationThinking === i ? Color.White : ACCENT)
                .enabled(!this.busy).onClick(() => { this.narrationThinking = i; })
            }
          }.width('100%').alignItems(HorizontalAlign.Start)
        }, (p: Pack, i: number) => p.id + ':' + (this.narrationBasic === i) + ':' + (this.narrationDetail === i) + ':' + (this.narrationThinking === i))
        Text('细节拓展开放条件').fontColor(INK)
        Row({ space: 6 }) {
          Button('直接开放').backgroundColor(this.narrationDetailRequires === null ? ACCENT : TINT)
            .onClick(() => { this.narrationDetailRequires = null; })
          Button('完成基础').backgroundColor(this.narrationDetailRequires === 'basic' ? ACCENT : TINT)
            .onClick(() => { this.narrationDetailRequires = 'basic'; })
        }
        Text('思考提问开放条件').fontColor(INK)
        Row({ space: 6 }) {
          Button('直接开放').backgroundColor(this.narrationThinkingRequires === null ? ACCENT : TINT)
            .onClick(() => { this.narrationThinkingRequires = null; })
          Button('完成基础').backgroundColor(this.narrationThinkingRequires === 'basic' ? ACCENT : TINT)
            .onClick(() => { this.narrationThinkingRequires = 'basic'; })
          Button('完成细节').backgroundColor(this.narrationThinkingRequires === 'detail' ? ACCENT : TINT)
            .onClick(() => { this.narrationThinkingRequires = 'detail'; })
        }
        Button(this.narrationEnabled ? '规则已启用，点击停用' : '规则已停用，点击启用').enabled(!this.busy)
          .onClick(() => { this.narrationEnabled = !this.narrationEnabled; })
        Button('保存听法规则').backgroundColor(ACCENT).enabled(!this.busy && this.narrationBasic >= 0 &&
          this.narrationDetail >= 0 && this.narrationThinking >= 0 && this.narrationBasic !== this.narrationDetail &&
          this.narrationBasic !== this.narrationThinking && this.narrationDetail !== this.narrationThinking)
          .onClick(() => { this.saveNarration(); })
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  TierSettings() {
    Column({ space: 10 }) {
      this.Title('分层任务配置')
      if (!this.data.classes[this.selected]) { Text('请选择任教班级').fontColor(MUTED) }
      else if (this.tierLoadedClass !== this.data.classes[this.selected].id) {
        Button('加载档位').enabled(!this.busy).onClick(() => { this.loadTiers(); })
      } else {
        Row({ space: 6 }) {
          ForEach(['基础', '进阶', '高阶'], (label: string, index: number) => {
            Button(label).layoutWeight(1).backgroundColor(index === this.tierIndex ? ACCENT : MUTED)
              .enabled(!this.busy).onClick(() => { this.selectTier(index); })
          }, (label: string, index: number) => label + ':' + (index === this.tierIndex).toString())
        }
        Text('难度（1 至 5）').fontColor(MUTED)
        TextInput({ text: this.tierDifficulty }).type(InputType.Number).enabled(!this.busy)
          .onChange((v: string) => { this.tierDifficulty = v.trim(); })
        Text('目标篇幅（分钟，1 至 120）').fontColor(MUTED)
        TextInput({ text: this.tierMinutes }).type(InputType.Number).enabled(!this.busy)
          .onChange((v: string) => { this.tierMinutes = v.trim(); })
        Text('互动提问次数（0 至 20）').fontColor(MUTED)
        TextInput({ text: this.tierQuestions }).type(InputType.Number).enabled(!this.busy)
          .onChange((v: string) => { this.tierQuestions = v.trim(); })
        Button('保存当前档位').backgroundColor(ACCENT).enabled(!this.busy && this.validTier())
          .onClick(() => { this.saveTier(); })
        Button('重新加载').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadTiers(); })
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  TeacherBoard() {
    if (this.data.classes[this.selected]) {
      Column({ space: 10 }) {
        this.Title('班级任务看板')
        Row({ space: 6 }) {
          ForEach(['全部', '进行中', '已完成'], (label: string, i: number) => {
            Button(label).layoutWeight(1).backgroundColor(i === this.taskFilter ? ACCENT : MUTED)
              .onClick(() => { this.taskFilter = i; this.detailId = ''; this.clearEvidence(); this.clearGrouping(); })
          }, (label: string, i: number) => label + ':' + (i === this.taskFilter).toString())
        }.width('100%')
        ForEach(this.data.classes[this.selected].tasks, (t: Task) => {
          if (this.taskFilter === 0 || (this.taskFilter === 1 && t.completed < t.total) ||
            (this.taskFilter === 2 && t.total > 0 && t.completed === t.total)) {
          Column({ space: 5 }) {
            Text(this.packTitle(t.packId)).fontSize(16).fontWeight(FontWeight.Bold)
            Text('已完成 ' + t.completed + ' / ' + t.total + ' · 阅读中 ' + t.reading)
            Progress({ value: t.completed, total: Math.max(1, t.total) }).color('#43D52B').backgroundColor('#E5F4D8')
            Button(this.detailId === this.taskKey(t) ? '收起详情' : '查看任务详情').width('100%')
              .backgroundColor(TINT).fontColor(ACCENT)
              .onClick(() => { this.detailId = this.detailId === this.taskKey(t) ? '' : this.taskKey(t); this.clearEvidence(); this.clearGrouping(); })
            if (this.detailId === this.taskKey(t)) {
              Text('绘本 · ' + this.packTitle(t.packId)).fontSize(14)
              Text('任务类型 · ' + (t.activityMode === 'recitation' ? '背诵' : '朗读')).fontSize(13).fontColor(MUTED)
              Text('任务版本 · ' + t.revision + '　待阅读 ' + Math.max(0, t.total - t.completed - t.reading) + ' 人')
                .fontSize(13).fontColor(MUTED)
              Text('完成条件 · ' + t.segmentIds.length + ' 段全部读完' + (t.dueDate ? '　截止 ' + t.dueDate : ''))
                .fontSize(13).fontColor(MUTED)
              Text('任务编号 ' + t.id).fontSize(12).fontColor(MUTED)
              if (!t.cancelled) {
                Button('选择未读提醒对象').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                  .onClick(() => { this.loadReminders(t); })
                if (this.reminderTask === this.taskKey(t)) {
                  Text('仅显示设备近期同步且已准备的未读学生').fontSize(13).fontColor(MUTED)
                  ForEach(this.reminderItems, (item: ReminderCandidate) => {
                    Button((this.reminderSelected.indexOf(item.assignmentId) >= 0 ? '✓ ' : '') + item.nickname)
                      .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.reminderPreview).onClick(() => {
                        this.reminderSelected = this.reminderSelected.indexOf(item.assignmentId) >= 0 ?
                          this.reminderSelected.filter((id: string) => id !== item.assignmentId) :
                          this.reminderSelected.concat([item.assignmentId]);
                      })
                  }, (item: ReminderCandidate) => item.assignmentId + ':' + (this.reminderSelected.indexOf(item.assignmentId) >= 0).toString())
                  if (this.reminderPreview) {
                    Text('确认向 ' + this.reminderSelected.length + ' 位学生发送提醒？发送前会重新核对状态。').fontColor(INK)
                    Button('确认发送提醒').enabled(!this.busy).onClick(() => { this.sendReminders(t); })
                    Button('返回选择').enabled(!this.busy).onClick(() => { this.reminderPreview = false; this.reminderRequest = ''; })
                  } else {
                    Button('预览提醒名单').enabled(!this.busy && this.reminderSelected.length > 0).onClick(() => {
                      this.reminderRequest = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
                      this.reminderPreview = true;
                    })
                  }
                  Button('取消提醒').enabled(!this.busy).onClick(() => { this.clearReminders(); })
                }
              }
              if (this.cycleTask === this.taskKey(t)) {
                Text('所选页段时长 · ' + (this.cycleResource === null ? '未知' : Math.ceil(this.cycleResource / 60000).toString() + ' 分钟'))
                  .fontColor(MUTED)
                TextInput({ text: this.cycleStart, placeholder: '开始日期 YYYY-MM-DD' }).enabled(!this.busy)
                  .onChange((v: string) => { this.cycleStart = v.trim(); })
                TextInput({ text: this.cycleEnd, placeholder: '结束日期 YYYY-MM-DD' }).enabled(!this.busy)
                  .onChange((v: string) => { this.cycleEnd = v.trim(); })
                TextInput({ text: this.cycleMinutes, placeholder: '每日目标分钟数' }).type(InputType.Number).enabled(!this.busy)
                  .onChange((v: string) => { this.cycleMinutes = v.trim(); })
                Button('保存阅读周期').enabled(!this.busy).onClick(() => { this.saveCycle(t); })
                Button('取消周期调整').enabled(!this.busy).onClick(() => { this.clearGrouping(); })
              } else if (!t.cancelled) {
                Button('设置阅读周期').enabled(!this.busy && !this.groupActive).onClick(() => { this.openCycle(t); })
              }
              Button('查看分层依据').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.loadEvidence(t); })
              Button('查看下一档建议').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.loadAdvice(t); })
              if (this.advice.taskId === t.id && this.advice.revision === t.revision) {
                Text('建议 ' + this.tierName(this.advice.suggestedTier) + ' · 样本 ' + this.advice.sampleCount +
                  ' · 完成 ' + this.advice.completedCount + ' · ' + this.advice.reason)
                  .fontSize(13).fontColor(INK)
              }
              if (this.evidence.taskId === t.id && this.evidence.revision === t.revision) {
                Text('依据 · 有效时长 ' + Math.floor(this.evidence.effectiveMs / 60000) + ' 分钟 · 完成 ' +
                  this.evidence.completed + '/' + this.evidence.total + ' · 提问 ' + this.evidence.questions + ' 次')
                  .fontSize(13).fontColor(INK)
                Text('类别 ' + this.evidence.category + ' · 难度 ' + (this.evidence.difficulty?.toString() || '未设置'))
                  .fontSize(12).fontColor(MUTED)
                ForEach(this.evidence.assignments, (a: EvidenceAssignment) => {
                  Text('分配 ' + a.assignmentId + ' · ' + Math.floor(a.effectiveMs / 1000) + ' 秒 · 提问 ' + a.questions + ' 次')
                    .fontSize(12).fontColor(MUTED)
                }, (a: EvidenceAssignment) => a.assignmentId)
              }
              if (this.groupTask === t.id && this.groupRevision === t.revision) {
                Text('手动分组 · 仅调整尚未开始的分配').fontSize(14).fontColor(INK)
                ForEach(this.evidence.assignments.filter((a: EvidenceAssignment) => a.status === 'pending'), (a: EvidenceAssignment) => {
                  Button((this.groupAssignments.indexOf(a.assignmentId) >= 0 ? '✓ ' : '') +
                    (t.students.find((s: StudentProgress) => s.childId === a.childId)?.nickname || a.childId))
                    .enabled(!this.busy).backgroundColor(TINT).fontColor(ACCENT).onClick(() => {
                      this.groupAssignments = this.groupAssignments.indexOf(a.assignmentId) >= 0 ?
                        this.groupAssignments.filter((id: string) => id !== a.assignmentId) : this.groupAssignments.concat([a.assignmentId]);
                      this.changeGroup();
                    })
                }, (a: EvidenceAssignment) => a.assignmentId + ':' + (this.groupAssignments.indexOf(a.assignmentId) >= 0).toString())
                Text('目标档位').fontSize(13)
                ForEach(this.tiers, (tier: TierSetting) => {
                  Button((this.groupTier === tier.tier ? '✓ ' : '') + this.tierName(tier.tier))
                    .enabled(!this.busy).backgroundColor(TINT).fontColor(ACCENT)
                    .onClick(() => { this.groupTier = tier.tier; this.changeGroup(); })
                }, (tier: TierSetting) => tier.tier + ':' + (this.groupTier === tier.tier).toString())
                if (!this.tiers.length) { Text('请先在分层配置中保存目标档位').fontColor(MUTED) }
                Text('选择新分配的页段').fontSize(13)
                ForEach(t.segmentIds, (id: string) => {
                  Button((this.groupSegments.indexOf(id) >= 0 ? '✓ ' : '') + id)
                    .enabled(!this.busy).backgroundColor(TINT).fontColor(ACCENT).onClick(() => {
                      const next = this.groupSegments.indexOf(id) >= 0 ? this.groupSegments.filter((v: string) => v !== id) : this.groupSegments.concat([id]);
                      this.groupSegments = t.segmentIds.filter((v: string) => next.indexOf(v) >= 0); this.changeGroup();
                    })
                }, (id: string) => id + ':' + (this.groupSegments.indexOf(id) >= 0).toString())
                TextInput({ text: this.groupReason, placeholder: '填写调整原因' }).enabled(!this.busy)
                  .onChange((v: string) => { this.groupReason = v.slice(0, 500); this.changeGroup(); })
                if (this.groupPreview) {
                  Text('确认向 ' + this.groupAssignments.length + ' 位学生下发' + this.tierName(this.groupTier) + '档，原因 · ' + this.groupReason)
                    .fontColor(INK)
                  Button('确认分组并下发').enabled(!this.busy).onClick(() => { this.submitGroup(); })
                } else {
                  Button('预览分组').enabled(!this.busy && this.groupAssignments.length > 0 && this.groupSegments.length > 0 &&
                    !!this.groupTier && !!this.groupReason.trim()).onClick(() => { this.groupPreview = true; })
                }
                Button('取消调整').enabled(!this.busy).onClick(() => { this.clearGrouping(); })
              } else if (!t.cancelled) {
                Button('手动调整分组').enabled(!this.busy && !this.groupTask)
                  .onClick(() => { this.beginGrouping(t); })
              }
              Button('查看分组记录').enabled(!this.busy).onClick(() => { this.loadGroupHistory(t); })
              if (this.groupHistoryTask === t.id) {
                if (!this.groupHistory.length) { Text('暂无人工调整记录').fontColor(MUTED) }
                ForEach(this.groupHistory, (h: GroupDecision) => {
                  Text('版本 ' + h.sourceRevision + ' → ' + h.targetRevision + ' · ' + this.tierName(h.beforePolicy?.tier || '') +
                    ' → ' + this.tierName(h.afterPolicy.tier) + ' · ' + h.members + ' 人 · ' + h.reason)
                    .fontSize(12).fontColor(MUTED)
                }, (h: GroupDecision) => h.id)
              }
              Text('个人进度').fontSize(14).fontWeight(FontWeight.Bold)
              ForEach(t.students, (student: StudentProgress) => {
                Column({ space: 3 }) {
                  Text(student.nickname + ' · ' + (student.status === 'completed' ? '已完成' :
                    student.status === 'reading' ? '阅读中' : '待阅读')).fontSize(13).fontColor(MUTED)
                  Text('设备已准备 ' + student.readyCount + ' / ' + student.deliveryCount).fontSize(12).fontColor(MUTED)
                  ForEach(student.devices, (device: DeviceProgress, index: number) => {
                    Text('设备 ' + (index + 1) + ' · ' + (device.status === 'ready' ? '已准备' : '待准备') +
                      ' · 上次同步 ' + (device.lastSyncAt || '尚无回执')).fontSize(12).fontColor(MUTED)
                  }, (device: DeviceProgress, index: number) => index.toString() + ':' + device.status + ':' + device.lastSyncAt)
                }.alignItems(HorizontalAlign.Start)
              }, (student: StudentProgress) => student.childId + ':' + student.status + ':' + student.readyCount +
                ':' + student.deliveryCount + ':' + student.lastSyncAt)

              if (!t.cancelled && t.revision === t.currentRevision) {
                Button('修改任务').enabled(!this.busy).onClick(() => { this.beginTaskEdit(t); })
              }
              if (t.cancelled) { Text('已撤销 · 历史记录保留').fontColor(MUTED) }
              else if (this.cancelId === t.id) {
                Text('撤销后停止设备领取此任务，已读记录保留。').fontSize(13).fontColor(MUTED)
                Button('确认撤销').enabled(!this.busy).onClick(() => { this.cancelTask(t.id); })
                Button('返回').enabled(!this.busy).onClick(() => { this.cancelId = ''; })
              } else {
                Button('撤销任务').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                  .onClick(() => { this.cancelId = t.id; })
              }

            }
          }.width('100%').padding(10).backgroundColor(TINT).borderRadius(10)
          }
        }, (t: Task) => t.id + ':' + t.revision + ':' + t.completed + ':' + t.reading + ':' + t.total +
          ':' + this.taskFilter + ':' + this.detailId + ':' + this.cancelId + ':' + (!!t.cancelled).toString() + ':' + JSON.stringify(t.students) +
          ':' + this.evidence.taskId + ':' + this.evidence.revision + ':' + this.evidence.effectiveMs + ':' + this.evidence.questions +
          ':' + this.advice.taskId + ':' + this.advice.revision + ':' + this.advice.reason + ':' + this.groupTask + ':' + this.groupRevision +
          ':' + JSON.stringify(this.groupAssignments) + ':' + JSON.stringify(this.groupSegments) + ':' + this.groupTier + ':' + this.groupReason +
          ':' + this.groupPreview + ':' + this.groupHistoryTask + ':' + JSON.stringify(this.groupHistory) + ':' + this.cycleTask +
          ':' + this.cycleVersion + ':' + this.cycleStart + ':' + this.cycleEnd + ':' + this.cycleMinutes +
          ':' + this.reminderTask + ':' + JSON.stringify(this.reminderItems) + ':' + JSON.stringify(this.reminderSelected) + ':' + this.reminderPreview)
        if (this.data.classes[this.selected].tasks.length === 0) { Text('暂无已授权的任务统计') }
      }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
    }
  }
  packTitle(id: string): string {
    const pack = this.data.packs.find((p: Pack) => p.id === id);
    return pack ? pack.title : id;
  }
  build() {
    Column() {
      Row() {
        Text(this.role === 'parent' ? 'Beside · 家长端' : 'Beside · 教师端')
          .fontSize(18).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
        Button('返回').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(async () => {
          if (this.role === 'teacher' && this.tab === 8 && this.communityPresentationMode === 2) {
            this.clearCommunityPresentation(); return;
          }
          if (this.signedIn) { await this.logout(); }
          this.onClose();
        })
      }.padding(16).width('100%').backgroundColor(Color.White)
      Scroll() {
        Column({ space: 12 }) {
          this.Banner()
          if (this.message) { Text(this.message).fontSize(14).fontColor('#865017').width('100%') }
          if (!this.signedIn) { this.Login() }
          else if (this.role === 'teacher' && this.tab === 8 && this.communityPresentationMode === 2) {
            this.CommunityPresentation()
          }
          else {
            Row({ space: 8 }) {
              Button('刷新').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(() => { this.reload(); })
              Button('退出登录').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(() => { this.logout(); })
              Button('消息收件箱').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy)
                .onClick(() => { this.tab = 6; this.inboxOpenedId = ''; this.inboxDetail = null; this.refreshInbox(); })
            }
            this.Selector()
            Row({ space: 8 }) {
              Button('阅读看板').backgroundColor(this.tab === 0 ? TINT : '#F3F6FA').fontColor(this.tab === 0 ? ACCENT : MUTED).border({ width: 1, color: this.tab === 0 ? '#76DA84' : '#F3F6FA' })
                .onClick(() => { this.tab = 0; this.clearGrouping(); this.confirm = false; this.editTaskId = ''; this.editRevision = 0; })
              Button(this.role === 'parent' ? '绘本库' : '发布任务')
                .backgroundColor(this.tab === 1 ? TINT : '#F3F6FA').fontColor(this.tab === 1 ? ACCENT : MUTED).border({ width: 1, color: this.tab === 1 ? '#76DA84' : '#F3F6FA' })
                .onClick(() => { this.clearGrouping(); this.tab = 1; })
              if (this.role === 'teacher') {
                Button('班级管理').backgroundColor(this.tab === 2 ? TINT : '#F3F6FA').fontColor(ACCENT)
                  .onClick(() => { this.tab = 2; this.clearGrouping(); this.confirm = false; this.editTaskId = ''; this.editRevision = 0; })
              }
            }
            if (this.role === 'teacher') {
              Row({ space: 8 }) {
                Button('留言通知 ' + this.unreadCount.toString()).backgroundColor(this.tab === 4 ? TINT : '#F3F6FA').fontColor(ACCENT)
                  .onClick(() => { this.clearGrouping(); this.tab = 4; this.loadDiscussionNotifications(); })
                Button('待答').backgroundColor(this.tab === 3 ? TINT : '#F3F6FA').fontColor(ACCENT)
                  .onClick(() => { this.clearGrouping(); this.tab = 3; this.loadQuestions(); })
                Button('分层配置').backgroundColor(this.tab === 5 ? TINT : '#F3F6FA').fontColor(ACCENT)
                  .enabled(!this.busy).onClick(() => { this.clearGrouping(); this.tab = 5; this.loadTiers(); })
              }
            }
            if (this.role === 'teacher') {
              Button('听法配置').backgroundColor(this.tab === 7 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 7; this.loadNarration(); })
              Button('匿名共读').backgroundColor(this.tab === 8 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 8; this.clearCommunityPresentation(); this.loadCommunity(); })
            }
            if (this.tab === 1) { this.Catalog() }
            else if (this.tab === 2 && this.role === 'teacher') { this.ClassManagement() }
            else if (this.tab === 3 && this.role === 'teacher') { this.QuestionInbox() }
            else if (this.tab === 4 && this.role === 'teacher') { this.DiscussionNotifications() }
            else if (this.tab === 5 && this.role === 'teacher') { this.TierSettings() }
            else if (this.tab === 6) { this.NotificationInbox() }
            else if (this.tab === 7 && this.role === 'teacher') { this.NarrationSettings() }
            else if (this.tab === 8 && this.role === 'teacher') { this.CommunityBoard() }
            else if (this.role === 'parent') { this.ParentReport() }
            else { this.TeacherBoard() }
          }
        }.width('100%').padding(14)
      }.layoutWeight(1).align(Alignment.TopStart)
    }.width('100%').height('100%').backgroundColor(PAPER)
  }
}
