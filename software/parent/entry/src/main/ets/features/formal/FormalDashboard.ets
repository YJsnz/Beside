import { ReadingCharacter } from '../design/ReadingCharacter';
import { ACCENT, INK, MUTED, PAPER, TINT, LINE, WARM } from '../design/Design';
import { http } from '@kit.NetworkKit';
import { common } from '@kit.AbilityKit';
import { PracticeAudio } from './PracticeAudio';
import { selectPrivatePack } from './PrivatePackFile';
import { NarratorConsent } from './NarratorConsent';
import { ExternalMessageAccess } from './ExternalMessageAccess';
import { SimulationItem, SimulationResult, validSimulationResult } from './SimulationState';
import { StoredSession, readSession, saveSession, clearSession } from '../../services/SessionStore';
import { InboxItem, InboxPage, InboxOpened, validInboxPage, notificationLabel } from '../../services/NotificationTypes';
import { buildPlanBody, localPlanDate, validPlanRange } from './PlanDates';
import { selectionIndex, sameTimelineChild } from './Selection';
import { shiftWeek, categoryName, trendText, percentText } from './WeekComparison';
import { AssistantPosition, captureAssistantPosition, restoreAssistantPosition } from './AssistantPosition';
import { historyDate, validHistoryRange } from './ReadingHistoryDates';
function validEndpoint(url: string): boolean {
  return /^https:\/\/[a-zA-Z0-9.-]+(:[0-9]+)?$/.test(url) ||
    /^http:\/\/(127\.0\.0\.1|localhost)(:[0-9]+)?$/.test(url);
}

class LoginBody { auth_subject: string = ''; password: string = ''; }
class LoginResult { token: string = ''; }
class FamilyBody { family_label: string = ''; child_nickname: string = ''; }
class ChildBody { child_nickname: string = ''; }
class ChildResult { child_id: string = ''; }
class Enrollment { id: string = ''; className: string = ''; status: string = ''; questionGranted: boolean = false; }
class EnrollmentBody { childId: string = ''; code: string = ''; purposes: string[] = []; }
class SharingItem { purpose: string = ''; grantId: string | null = null; expiresAt: string | null = null; }
class SharingPage { items: SharingItem[] = []; }
class SharingBody { enabled: boolean = false; expectedGrantId: string | null = null; }
class ClaimBody { family_id: string = ''; device_id: string = ''; code: string = ''; }
class PairedDevice {
  challengeId: string = ''; deviceId: string = ''; status: string = ''; bindingId: string = '';
  enabledChildIds: string[] = [];
}
class ProfileBody { enabled: boolean = false; }
class BookTagBody { uid: string = ''; packId: string = ''; }
class BookTagConfirmBody { uid: string = ''; packId: string = ''; expectedRevision: number = 0; }
class BookTagEdition { packId: string = ''; bookId: string = ''; editionId: string = ''; revision: number = 0; title: string = ''; }
class BookTagPreview { previous: BookTagEdition | null = null; target: BookTagEdition = new BookTagEdition(); revision: number = 0; }
class InviteBody { recipientId: string = ''; childIds: string[] = []; }
class InviteResult { code: string = ''; validHours: number = 0; }
class AcceptBody { code: string = ''; }
class Companion { memberId: string = ''; accountId: string = ''; }
class Family { id: string = ''; label: string = ''; devices: PairedDevice[] = []; children: Child[] = []; }
class Recent { id: string = ''; bookId: string = ''; startedAt: string = ''; finished: boolean = false; effectiveMs: number = 0; }
class TimelineEntry {
  id: string = ''; bookId: string = ''; packId: string = ''; startedAt: string = '';
  finished: boolean = false; effectiveMs: number = 0; source: string = ''; taskResult: string = '';
}
class TimelinePage { items: TimelineEntry[] = []; nextBefore: string = ''; }
class DiscussionHistoryEntry {
  id: string = ''; createdAt: string = ''; kind: string = ''; title: string = '';
  className: string = ''; status: string = ''; lastMessageAt: string | null = null;
}
class DiscussionHistoryPage { items: DiscussionHistoryEntry[] = []; nextBefore: string = ''; }
class SafetyHistoryEntry {
  id: string = ''; completedAt: string = ''; topicId: string = ''; revision: number = 0;
  title: string = ''; summary: string = '';
}
class SafetyHistoryPage { items: SafetyHistoryEntry[] = []; nextBefore: string = ''; }
class EncouragementBody {
  kind: string = ''; sourceId: string = ''; phrase: string = ''; requestKey: string = '';
}
class EncouragementCounts { pending: number = 0; played: number = 0; interrupted: number = 0; }
class EncouragementResult { id: string = ''; deliveries: EncouragementCounts = new EncouragementCounts(); }
class CategoryItem {
  category: string = ''; currentMs: number = 0; previousMs: number = 0;
  currentPercent: number | null = null; previousPercent: number | null = null;
  deltaPoints: number | null = null; trend: string = 'unknown';
}
class CategoryReport {
  weekStart: string = ''; previousWeekStart: string = ''; asOf: string = '';
  currentMs: number = 0; previousMs: number = 0; items: CategoryItem[] = [];
}
class WeeklyDay { date: string = ''; effectiveMs: number = 0; questions: number = 0; }
class WeeklyCategory { category: string = ''; effectiveMs: number = 0; }
class WeeklyRecord {
  sessionId: string = ''; packId: string = ''; bookId: string = ''; startedAt: string = '';
  source: string = ''; category: string = ''; effectiveMs: number = 0; questions: number = 0;
}
class FamilyFeedbackCounts { understood: number = 0; rethink: number = 0; unsure: number = 0; }
class FamilyWeeklyRecord { id: string = ''; packId: string = ''; status: string = ''; finishedAt: string = ''; answers: number = 0; }
class FamilyWeeklyReport {
  completed: number = 0; exited: number = 0; answers: number = 0; feedback: FamilyFeedbackCounts = new FamilyFeedbackCounts();
  records: FamilyWeeklyRecord[] = []; updatedAt: string | null = null;
}
class WeeklyReport {
  weekStart: string = ''; asOf: string = ''; updatedAt: string | null = null;
  effectiveMs: number = 0; questions: number = 0; days: WeeklyDay[] = [];
  categories: WeeklyCategory[] = []; records: WeeklyRecord[] = []; nextBefore: string | null = null;
  familyReading: FamilyWeeklyReport | null = null;
}
class AssistantTurn { sequence: number = 0; speaker: string = ''; body: string = ''; }
class AssistantSession { id: string = ''; createdAt: string = ''; }
class AssistantList { items: AssistantSession[] = []; }
class PendingAssistant { requestId: string = ''; body: string = ''; packId: string | null = null; }
class AssistantContext {
  id: string = ''; turns: AssistantTurn[] = []; pending: PendingAssistant | null = null; lastRequestId: string | null = null;
}
class RequestIdBody { requestId: string = ''; }
class AssistantRequest { requestId: string = ''; body: string = ''; packId: string | null = null; }
class AssistantAnswer { answer: AssistantTurn = new AssistantTurn(); }
class FamilyPrompt {
  segmentId: string = ''; page: number = 0; question: string = ''; hint: string = ''; referenceAnswer: string = '';
}
class FamilyReadingItem { id: string = ''; packId: string = ''; status: string = ''; createdAt: string = ''; }
class FamilyReadingList { items: FamilyReadingItem[] = []; }
class FamilyReadingState {
  id: string = ''; packId: string = ''; index: number = 0; total: number = 0; followUp: boolean = false;
  status: string = ''; prompt: FamilyPrompt | null = null; answers: FamilyReadingAnswer[] = [];
}
class FamilyReadingAnswer {
  index: number = 0; followUp: boolean = false; mode: string = ''; answer: string = ''; feedback: string = '';
}
class FamilyReadingCreate { clientId: string = ''; packId: string = ''; segmentIds: string[] = []; }
class FamilyReadingSubmit {
  requestId: string = ''; index: number = 0; followUp: boolean = false; mode: string = 'text';
  answer: string = ''; feedback: string = 'unsure'; askFollowUp: boolean = false;
}
class EvidenceMetric { id: string = ''; value: number = 0; unit: string = ''; }
class ReportEvidence {
  weekStart: string = ''; updatedAt: string | null = null; recordCount: number = 0; metrics: EvidenceMetric[] = [];
}
class ReportSuggestion { metric: string = ''; advice: string = ''; }
class Interpretation { evidence: ReportEvidence = new ReportEvidence(); insufficient: boolean = true; suggestions: ReportSuggestion[] = []; }
class WeekBody { week: string = ''; }
class RecommendationBook { packId: string = ''; title: string = ''; segmentIds: string[] = []; }
class RecommendationCatalog { items: RecommendationBook[] = []; }
class Suggestion {
  id: string = ''; packId: string = ''; segmentIds: string[] = []; reason: string = ''; status: string = '';
  startDate: string = ''; endDate: string = ''; dailyMinutes: number = 0; planId: string | null = null;
}
class SuggestionBatch { batchId: string | null = null; items: Suggestion[] = []; }
class SuggestionBody {
  requestId: string = ''; startDate: string = ''; endDate: string = ''; dailyMinutes: number = 0;
}
class ConfirmSuggestionBody {
  startDate: string = ''; endDate: string = ''; dailyMinutes: number = 0; segmentIds: string[] = [];
}
class PlanResult { planId: string = ''; }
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
class OpenDiscussionBody { kind: string = ''; sourceId: string = ''; teacherId: string = ''; }
class OpenDiscussionResult { id: string = ''; }
class SendMessageBody { clientId: string = ''; body: string = ''; }
class ReadPositionBody { sequence: number = 0; }
class Plan {
  id: string = ''; packId: string = ''; startDate: string = ''; endDate: string = '';
  revision: number = 0; segmentIds: string[] = []; readingStatus: string = 'pending';
}
class CancelBody { expected_revision: number = 0; }
class RevisionBody {
  expected_revision: number = 0; pack_id: string = ''; segment_ids: string[] = [];
  start_date: string = ''; end_date: string = '';
}
class Child {
  id: string = ''; nickname: string = ''; canEncourage: boolean = false; daysMs: number[] = []; questions: number = 0;
  companions: Companion[] = [];
  recent: Recent[] = []; plans: Plan[] = [];
  enrollments: Enrollment[] = [];
  timeline: TimelineEntry[] = []; timelineNext: string = '';
}
class Task { id: string = ''; revision: number = 0; total: number = 0; completed: number = 0; reading: number = 0; }
class Classroom { id: string = ''; name: string = ''; tasks: Task[] = []; }
class Pack { id: string = ''; title: string = ''; segmentIds: string[] = []; familyId: string = ''; }
class SimulationBody { packId: string = ''; segmentId: string = ''; }
class PracticeSegment { id: string = ''; page: number = 0; text: string = ''; }
class TaskPractice {
  assignmentId: string = ''; packId: string = ''; title: string = ''; activityMode: string = 'reading';
  segments: PracticeSegment[] = []; revision: number = 0; selected: string[] = [];
}
class TaskPracticeList { items: TaskPractice[] = []; }
class TaskPracticeBody { expectedRevision: number = 0; segmentIds: string[] = []; }
class TaskPracticeResult { revision: number = 0; selected: string[] = []; }
class PracticeSummary {
  completion: number = 0; charactersPerMinute: number | null = null; coveredKeywords: string[] = [];
  uncertainRanges: number[][] = []; repeatCount: number = 0; pauseCount: number = 0;
}
class PracticeReply { id: string = ''; pending: number = 0; delivered: number = 0; played: number = 0; interrupted: number = 0; }
class PracticeReport {
  sessionId: string = ''; segmentId: string = ''; packId: string = ''; page: number = 0;
  summary: PracticeSummary = new PracticeSummary(); consentId: string | null = null; audioReady: boolean = false;
  replies: PracticeReply[] = [];
}
class PracticeReports { items: PracticeReport[] = []; }
class ClipConsentBody { segmentId: string = ''; }
class ClipConsentResult { id: string = ''; maxSeconds: number = 10; }
class FamilyVoiceGrant { memberId: string = ''; accountId: string = ''; role: string = ''; purpose: string = ''; grantId: string | null = null; }
class FamilyVoiceGrants { items: FamilyVoiceGrant[] = []; }
class FamilyVoiceShare { id: string = ''; sessionId: string = ''; purpose: string = ''; createdAt: string = ''; }
class FamilyVoiceShares { items: FamilyVoiceShare[] = []; }
class FamilyVoicePermission { enabled: boolean = false; }
class VoiceChild { id: string = ''; nickname: string = ''; }
class VoiceChildren { items: VoiceChild[] = []; }
class DailyLimit {
  limitMinutes: number | null = null; timeZone: string = 'Asia/Shanghai'; revision: number = 0;
  day: string = ''; effectiveMs: number = 0;
}
class DailyLimitUpdate { limitMinutes: number | null = null; timeZone: string = ''; expectedRevision: number = 0; }
class UnreadReading {
  thresholdDays: number = 3; revision: number = 0; consecutiveDays: number = 0; reached: boolean = false;
}
class UnreadUpdate { thresholdDays: number = 3; expectedRevision: number = 0; }
class Dashboard {
  application: string = ''; weekStart: string = ''; accountId: string = ''; children: Child[] = [];
  classes: Classroom[] = []; packs: Pack[] = [];
  families: Family[] = [];
}
class PublishBody { classId: string = ''; packId: string = ''; requestKey: string = ''; }

@Component
export struct FormalDashboard {
  @State privateFamily: string = '';
  @State privateSelected: boolean = false;
  private privateBundle: ArrayBuffer | null = null;
  private privatePicking: boolean = false;
  private privateGeneration: number = 0;

  clearPrivatePack(): void {
    this.privateGeneration++; this.privateBundle = null; this.privateFamily = ''; this.privateSelected = false;
  }

  async pickPrivatePack(family: Family): Promise<void> {
    if (this.busy || !this.foreground || this.role !== 'parent') { return; }
    this.clearPrivatePack();
    const generation = this.privateGeneration;
    this.privatePicking = true; this.busy = true; this.message = '';
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const bundle = await selectPrivatePack(context);
      if (!this.active || !this.foreground || generation !== this.privateGeneration || !bundle) { return; }
      this.privateBundle = bundle; this.privateFamily = family.id; this.privateSelected = true;
      this.message = '已选择书包，请确认使用权后导入家庭私有书库';
    } catch (e) { this.message = '无法读取书包，请选择不超过 16 MB 的 ZIP 文件'; }
    finally { this.privatePicking = false; this.busy = false; }
  }

  async importPrivatePack(): Promise<void> {
    const bundle = this.privateBundle; const family = this.privateFamily;
    if (this.busy || !this.foreground || !bundle || !family || this.role !== 'parent') { return; }
    this.busy = true; this.message = '';
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = { method: http.RequestMethod.POST, connectTimeout: 5000, readTimeout: 30000,
        header: { 'Content-Type': 'application/zip', 'Authorization': 'Bearer ' + this.token, 'X-Private-Use-Confirmed': 'true' },
        extraData: bundle };
      const result = await client.request(this.endpoint + '/v1/families/' + encodeURIComponent(family) + '/private-packs', options);
      if (result.responseCode !== 200) { throw new Error('导入失败'); }
      if (this.active && this.foreground) { await this.refresh(); this.message = '家庭私有绘本已导入'; }
    } catch (e) { this.message = '导入未完成，请核对授权、书包格式和网络后重试'; }
    finally { client.destroy(); this.clearPrivatePack(); this.busy = false; }
  }

  @State tagUid: string = '';
  @State tagPack: string = '';
  @State tagPreview: BookTagPreview | null = null;
  private tagGeneration: number = 0;
  clearTag(): void {
    this.tagGeneration++; this.tagUid = ''; this.tagPack = ''; this.tagPreview = null;
  }
  async previewTag(confirm: boolean = false): Promise<void> {
    const family = this.data.families[this.familyIndex];
    if (this.busy || !family || !this.foreground || !this.tagPack ||
      !/^(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{14}|[0-9a-fA-F]{20})$/.test(this.tagUid)) {
      this.message = '请选择版次并输入完整的十六进制 NFC UID'; return;
    }
    if (confirm && !this.tagPreview) { return; }
    const generation = this.tagGeneration;
    const body = new BookTagConfirmBody();
    body.uid = this.tagUid; body.packId = this.tagPack;
    body.expectedRevision = this.tagPreview ? this.tagPreview.revision : 0;
    this.busy = true; this.message = '';
    try {
      const path = '/v1/families/' + encodeURIComponent(family.id) + '/book-tags/';
      let raw: string;
      if (confirm) {
        raw = await this.request(path + 'bind', http.RequestMethod.POST, JSON.stringify(body));
      } else {
        const previewBody = new BookTagBody(); previewBody.uid = body.uid; previewBody.packId = body.packId;
        raw = await this.request(path + 'preview', http.RequestMethod.POST, JSON.stringify(previewBody));
      }
      const result = JSON.parse(raw) as BookTagPreview;
      if (!this.foreground || generation !== this.tagGeneration || !result.target ||
        result.target.packId !== body.packId) { return; }
      if (confirm) { this.clearTag(); this.message = '书贴绑定已确认'; }
      else { this.tagPreview = result; }
    } catch (e) {
      if (generation === this.tagGeneration) { this.tagPreview = null; this.message = '书贴操作未确认，请重新核对原书'; }
    } finally { this.busy = false; }
  }
  @Builder
  BookTagBinding() {
    Column({ space: 8 }) {
      Text('实体书贴绑定').fontSize(16).fontWeight(FontWeight.Bold)
      Text('输入从设备读取的 UID，选择对应版次。绑定只建立书贴映射，阅读仍需有效授权。')
        .fontSize(13).fontColor(MUTED)
      TextInput({ text: this.tagUid, placeholder: 'NFC UID（十六进制）' }).enabled(!this.busy)
        .onChange((v: string) => { if (v.trim() !== this.tagUid) {
          this.tagGeneration++; this.tagUid = v.trim(); this.tagPreview = null;
        } })
      TextInput({ text: this.tagPack, placeholder: '绘本包编号' }).enabled(!this.busy)
        .onChange((v: string) => { if (v.trim() !== this.tagPack) {
          this.tagGeneration++; this.tagPack = v.trim(); this.tagPreview = null;
        } })
      ForEach(this.data.packs, (p: Pack) => {
        Button((this.tagPack === p.id ? '✓ ' : '') + p.title).fontSize(14)
          .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.tagGeneration++; this.tagPack = p.id; this.tagPreview = null; })
      }, (p: Pack) => p.id + ':' + (p.id === this.tagPack).toString())
      Button('核对书贴').enabled(!this.busy && !!this.tagUid && !!this.tagPack)
        .onClick(() => { this.previewTag(); })
      if (this.tagPreview) {
        Text(this.tagPreview.previous ? '原书：' + this.tagPreview.previous.title + ' · ' +
          this.tagPreview.previous.editionId + ' · 修订 ' + this.tagPreview.previous.revision : '原书：尚未绑定')
          .fontColor(INK)
        Text('目标：' + this.tagPreview.target.title + ' · ' + this.tagPreview.target.editionId +
          ' · 修订 ' + this.tagPreview.target.revision).fontColor(INK)
        Button('确认绑定').enabled(!this.busy).onClick(() => { this.previewTag(true); })
        Button('取消').enabled(!this.busy).onClick(() => { this.tagPreview = null; })
      }
    }.width('100%')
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
        if ((detail.kind !== 'class_task' && detail.kind !== 'unread_reading') || !detail.resourceId) { detail = null; }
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
      else if (detail.kind === 'class_task' || detail.kind === 'unread_reading') {
        this.inboxOpenedId = item.id; this.inboxDetail = detail;
      }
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
        if (this.inboxDetail.kind === 'class_task') {
          Text(this.inboxDetail.dueDate ? '截止日期 ' + this.inboxDetail.dueDate : '未设置截止日期').fontColor(MUTED)
        }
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
  @StorageLink('besideForeground') @Watch('onVisibilityChanged') foreground: boolean = true;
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
  @State @Watch('onTabChanged') tab: number = 0;
  @State confirm: boolean = false;
  @State cancelPlanId: string = '';
  @State planStart: string = '';
  @State planEnd: string = '';
  @State editPlanId: string = '';
  @State editRevision: number = 0;
  @State editPackId: string = '';
  @State editSegments: string[] = [];
  @State editStart: string = '';
  @State editEnd: string = '';
  @State familyLabel: string = '';
  @State childNickname: string = '';
  @State familyIndex: number = 0;
  @State deviceId: string = '';
  @State pairingCode: string = '';
  @State newChildName: string = '';
  @State recipientId: string = '';
  @State inviteChildren: string[] = [];
  @State inviteCode: string = '';
  @State acceptCode: string = '';
  @State inviteConfirm: boolean = false;
  @State revokeCompanionKey: string = '';
  @State joinCode: string = '';
  @State joinQuestion: boolean = false;
  @State joinBoard: boolean = false;
  @State joinMemory: boolean = false;
  @State leaveId: string = '';
  @State revokeQuestionId: string = '';
  @State sharingEnrollment: string = '';
  @State sharingChild: string = '';
  @State sharingItems: SharingItem[] = [];
  @State sharingConfirm: string = '';
  @State timelineExtra: TimelineEntry[] = [];
  @State timelineCursor: string = '';
  @State timelineLoaded: boolean = false;
  @State historyFrom: string = historyDate(new Date(), -6);
  @State historyTo: string = historyDate(new Date());
  @State historySource: string = 'all';
  @State historyItems: TimelineEntry[] = [];
  @State historyCursor: string = '';
  @State historySearched: boolean = false;
  @State historyDetail: string = '';
  @State discussionHistory: DiscussionHistoryEntry[] = [];
  @State discussionHistoryCursor: string = '';
  @State discussionHistorySearched: boolean = false;
  @State safetyHistory: SafetyHistoryEntry[] = [];
  @State safetyHistoryCursor: string = '';
  @State safetyHistorySearched: boolean = false;
  @State safetyHistoryDetail: string = '';
  @State encouragementKind: string = '';
  @State encouragementSource: string = '';
  @State encouragementPhrase: string = 'proud';
  @State encouragementResult: EncouragementResult = new EncouragementResult();
  @State encouragementKey: string = '';
  private encouragementGeneration: number = 0;
  private historyGeneration: number = 0;
  @State questionItems: QuestionItem[] = [];
  @State draftId: string = '';
  @State draftAnswer: string = '';
  @State draftQuote: string = '';
  @State candidates: DiscussionItem[] = [];
  @State threads: DiscussionItem[] = [];
  @State messages: DiscussionMessage[] = [];
  @State threadId: string = '';
  @State candidateKey: string = '';
  @State discussionText: string = '';
  @State moreMessages: boolean = false;
  private messageKey: string = '';
  private messageBody: string = '';
  @State sourceFilter: string = '';
  @State categoryWeek: string = '';
  @State categoryReport: CategoryReport = new CategoryReport();
  @State categoryLoaded: boolean = false;
  @State categoryDetail: string = '';
  private categoryGeneration: number = 0;
  @State weeklyWeek: string = '';
  @State weeklyReport: WeeklyReport = new WeeklyReport();
  @State weeklyLoaded: boolean = false;
  @State weeklyFilter: string = 'all';
  @State weeklyRecordId: string = '';
  @State interpretation: Interpretation = new Interpretation();
  @State interpretationLoaded: boolean = false;
  private weeklyGeneration: number = 0;
  @State assistantSessions: AssistantSession[] = [];
  @State assistantId: string = '';
  @State assistantDetail: number = 0;
  private assistantScroller: Scroller = new Scroller();
  private pageScroller: Scroller = new Scroller();
  private assistantPosition: AssistantPosition | null = null;
  private assistantRestorePending: boolean = false;
  @State assistantTurns: AssistantTurn[] = [];
  @State assistantDraft: string = '';
  @State assistantPack: string = '';
  @State assistantChoosePack: boolean = false;
  @State assistantPending: string = '';
  private assistantPendingBody: string = '';
  private assistantPendingPack: string = '';
  private assistantGeneration: number = 0;
  @State simulationPack: string = '';
  @State simulationSegment: string = '';
  @State simulationItems: SimulationItem[] = [];
  private simulationGeneration: number = 0;
  @State familyReadingList: FamilyReadingItem[] = [];
  @State familyReading: FamilyReadingState = new FamilyReadingState();
  @State familyPack: string = '';
  @State familyStart: string = '1';
  @State familyEnd: string = '1';
  @State familyAnswer: string = '';
  @State familyMode: string = 'text';
  @State familyFeedback: string = 'unsure';
  @State familyAskFollow: boolean = false;
  @State familyReveal: boolean = false;
  @State familySendingPending: boolean = false;
  @State familyExitConfirm: boolean = false;
  private familyGeneration: number = 0;
  private familyCreateKey: string = '';
  private familyCreateSignature: string = '';
  private familyPending: FamilyReadingSubmit | null = null;
  @State practices: TaskPractice[] = [];
  @State practiceId: string = '';
  @State practiceSegments: string[] = [];
  private practiceGeneration: number = 0;
  @State practiceReports: PracticeReport[] = [];
  @State voiceTarget: string = '';
  @State voiceRecording: boolean = false;
  @State voiceReady: boolean = false;
  private voiceDraft: ArrayBuffer | null = null;
  private voiceRequest: string = '';
  private voiceGeneration: number = 0;
  private practiceAudio: PracticeAudio = new PracticeAudio();
  @State familyVoiceGrants: FamilyVoiceGrant[] = [];
  @State familyVoiceShares: FamilyVoiceShare[] = [];
  @State familyVoiceManage: boolean = false;
  @State familyVoiceChildren: VoiceChild[] = [];
  @State familyVoiceChild: string = '';
  private familyVoiceGeneration: number = 0;
  private familyVoicePlaying: boolean = false;
  @State dailyLimit: DailyLimit = new DailyLimit();
  @State dailyMinutes: string = '';
  @State dailyZone: string = 'Asia/Shanghai';
  @State dailyEditing: boolean = false;
  private dailyGeneration: number = 0;
  @State unreadReading: UnreadReading = new UnreadReading();
  @State unreadThreshold: string = '3';
  @State unreadEditing: boolean = false;
  @State recommendationBooks: RecommendationBook[] = [];
  @State suggestions: Suggestion[] = [];
  @State recommendationStart: string = '';
  @State recommendationEnd: string = '';
  @State recommendationDaily: string = '15';
  @State suggestionEdit: string = '';
  @State suggestionSegments: string[] = [];
  @State suggestionConfirm: boolean = false;
  @State suggestionDiscard: string = '';
  private suggestionRequest: string = '';
  private recommendationGeneration: number = 0;
  private token: string = '';
  private endpoint: string = '';
  private requestKey: string = '';
  private familyRequestKey: string = '';
  private childRequestKey: string = '';
  private active: boolean = true;
  private timer: number = -1;

  onVisibilityChanged(): void {
    if (!this.foreground) {
      if (!this.privatePicking) { this.clearPrivatePack(); }
      this.clearSharing();
      this.clearTag();
      this.clearHistory();
      this.clearDiscussionCache(); this.clearInvitation(); this.clearCategory(); this.clearWeekly(); this.clearAssistant(); this.clearPractice();
      this.clearRecommendations();
    }
    else if (this.signedIn && !this.busy) { this.reload(); }
  }

  onTabChanged(): void {
    if (this.tab !== 1) { this.clearPrivatePack(); }
    if (this.tab !== 12 && this.voiceTarget) { this.discardVoice(); }
  }

  aboutToAppear(): void {
    this.active = true;
    this.timer = setInterval(() => {
      if (this.foreground && this.signedIn && !this.busy && !this.confirm && !this.cancelPlanId && !this.editPlanId && !this.weeklyRecordId && !this.practiceId && !this.voiceTarget) {
        if (this.tab === 11) { this.loadPractice(); }
        else if (this.tab === 12) { this.loadPracticeReports(); }
        else if (this.tab === 13) { if (!this.familyVoicePlaying) { this.loadFamilyVoice(); } }
        else if (this.tab === 14) { if (!this.dailyEditing && !this.unreadEditing) { this.loadDailyLimit(); } }
        else { this.reload(); }
      }
    }, 15000);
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
      if (this.active) { this.signedIn = true; this.message = '已恢复登录'; }
    } catch (e) {
      this.token = ''; this.message = '无法恢复登录，请检查网络后重试';
    } finally { this.busy = false; }
  }
  aboutToDisappear(): void {
    this.active = false; clearInterval(this.timer); this.token = ''; this.password = '';
    this.clearPrivatePack();
    this.clearHistory();
    this.clearInvitation(); this.clearAssistant(); this.clearPractice(); this.clearCategory(); this.clearWeekly(); this.clearRecommendations();
    this.clearDiscussionCache(); this.questionItems = [];
  }

  async request(path: string, method: http.RequestMethod, body: string = '', key: string = ''): Promise<string> {
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = {
        method: method, connectTimeout: 5000,
        readTimeout: path.endsWith('/turns') || path.endsWith('/simulated-questions') || path.endsWith('/report-interpretation') ||
          path.endsWith('/recommendations/drafts') ? 25000 : 10000,
        header: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + this.token, 'Idempotency-Key': key },
        extraData: method === http.RequestMethod.POST && !body ? '{}' : body
      };
      const result = await client.request(this.endpoint + path, options);
      if (result.responseCode !== 200 && result.responseCode !== 201) {
        if (result.responseCode === 401) {
          this.token = ''; this.signedIn = false; this.data = new Dashboard(); this.clearDiscussionCache();
          this.clearHistory();
          this.clearAssistant(); this.clearPractice(); this.clearCategory(); this.clearWeekly(); this.clearInvitation();
          this.clearRecommendations();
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
  async refresh(): Promise<void> {
    const raw = await this.request('/v1/app/' + this.role + '/dashboard', http.RequestMethod.GET);
    const next = JSON.parse(raw) as Dashboard;
    if (next.application !== this.role || !Array.isArray(next.children) ||
      !Array.isArray(next.classes) || !Array.isArray(next.packs)) { throw new Error('看板数据格式错误'); }
    if (!this.active) { return; }
    const oldId = this.role === 'parent' ? this.data.children[this.selected]?.id : this.data.classes[this.selected]?.id;
    const oldPack = this.data.packs[this.packIndex]?.id;
    const oldFamily = this.data.families?.[this.familyIndex]?.id;
    this.data = next;
    this.familyIndex = oldFamily ? Math.max(0, next.families.findIndex((f: Family) => f.id === oldFamily)) : 0;
    const ids = this.role === 'parent' ? next.children.map((c: Child) => c.id) :
      next.classes.map((c: Classroom) => c.id);
    this.selected = selectionIndex(ids, oldId || '');
    if (this.role === 'parent') {
      if (this.simulationPack) {
        const simulationPack = next.packs.find((p: Pack) => p.id === this.simulationPack);
        if (!simulationPack || (this.simulationSegment && simulationPack.segmentIds.indexOf(this.simulationSegment) < 0)) {
          this.clearSimulation();
        }
      }
      const child = next.children[this.selected];
      if ((child ? child.id : '') !== (oldId || '')) {
        this.clearSharing();
        this.clearHistory();
        this.clearAssistant(); this.clearPractice(); this.clearCategory(); this.clearWeekly(); this.clearRecommendations();
      }
      else if (child && this.discussionHistorySearched) {
        await this.revalidateDiscussionHistory(child.id);
      }
      if (child && this.safetyHistorySearched) { await this.revalidateSafetyHistory(child.id); }
      if (child && this.encouragementResult.id) { await this.refreshEncouragement(child.id); }
      if (!sameTimelineChild(this.active, child ? child.id : '', oldId || '')) {
        this.timelineExtra = []; this.timelineLoaded = false;
      }
      if (!this.timelineLoaded) { this.timelineCursor = child ? (child.timelineNext || '') : ''; }
    }
    this.packIndex = 0;
    if (oldPack) {
      const index = next.packs.findIndex((p: Pack) => p.id === oldPack);
      if (index >= 0) { this.packIndex = index; }
    }
    await this.refreshInbox();
  }
  timelineItems(): TimelineEntry[] {
    const child = this.data.children[this.selected];
    if (!child) { return []; }
    const result: TimelineEntry[] = (child.timeline || []).slice();
    this.timelineExtra.forEach((item: TimelineEntry) => {
      if (!result.some((entry: TimelineEntry) => entry.id === item.id)) { result.push(item); }
    });
    return result;
  }
  async loadTimeline(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.timelineCursor) { return; }
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) +
        '/timeline?before=' + encodeURIComponent(this.timelineCursor), http.RequestMethod.GET);
      const page = JSON.parse(raw) as TimelinePage;
      if (!Array.isArray(page.items)) { throw new Error('时间线格式错误'); }
      if (!sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.timelineExtra = this.timelineExtra.concat(page.items);
      this.timelineCursor = page.nextBefore || ''; this.timelineLoaded = true;
    } catch (e) { this.message = e instanceof Error ? e.message : '加载失败'; }
    finally { this.busy = false; }
  }

  clearHistory(): void {
    this.historyGeneration++;
    this.clearEncouragement();
    this.historyItems = []; this.historyCursor = ''; this.historySearched = false; this.historyDetail = '';
    this.discussionHistory = []; this.discussionHistoryCursor = ''; this.discussionHistorySearched = false;
    this.safetyHistory = []; this.safetyHistoryCursor = ''; this.safetyHistorySearched = false;
    this.safetyHistoryDetail = '';
  }

  clearEncouragement(): void {
    this.encouragementGeneration++; this.encouragementKind = ''; this.encouragementSource = '';
    this.encouragementPhrase = 'proud'; this.encouragementKey = ''; this.encouragementResult = new EncouragementResult();
  }

  chooseEncouragement(kind: string, source: string): void {
    this.clearEncouragement(); this.encouragementKind = kind; this.encouragementSource = source;
  }

  encouragementPath(childId: string): string {
    return '/v1/children/' + encodeURIComponent(childId) + '/history-encouragements';
  }

  async refreshEncouragement(childId: string): Promise<void> {
    const id = this.encouragementResult.id; const generation = this.encouragementGeneration;
    if (!id) { return; }
    try {
      const result = JSON.parse(await this.request(this.encouragementPath(childId) + '/' + encodeURIComponent(id),
        http.RequestMethod.GET)) as EncouragementResult;
      if (generation === this.encouragementGeneration && this.active && this.foreground && result.id === id) {
        this.encouragementResult = result;
      }
    } catch (e) {
      if (generation === this.encouragementGeneration) { this.clearEncouragement(); }
    }
  }

  async sendEncouragement(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.encouragementSource || this.encouragementResult.id) { return; }
    if (!this.encouragementKey) {
      this.encouragementKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    }
    const body = new EncouragementBody(); body.kind = this.encouragementKind; body.sourceId = this.encouragementSource;
    body.phrase = this.encouragementPhrase; body.requestKey = this.encouragementKey;
    const generation = this.encouragementGeneration;
    this.busy = true; this.message = '';
    try {
      const result = JSON.parse(await this.request(this.encouragementPath(child.id), http.RequestMethod.POST,
        JSON.stringify(body))) as EncouragementResult;
      if (!result.id) { throw new Error('鼓励响应格式错误'); }
      if (generation === this.encouragementGeneration && this.active && this.foreground &&
        sameTimelineChild(true, this.data.children[this.selected]?.id || '', child.id)) {
        this.encouragementResult = result; this.message = '鼓励已提交，等待设备回执';
      }
    } catch (e) {
      if (generation === this.encouragementGeneration) { this.message = '发送尚未确认，可重试同一请求'; }
    } finally { this.busy = false; }
  }

  safetyHistoryPath(childId: string, cursor: string = ''): string {
    return '/v1/children/' + encodeURIComponent(childId) + '/safety-history?from=' +
      encodeURIComponent(this.historyFrom) + '&to=' + encodeURIComponent(this.historyTo) +
      (cursor ? '&before=' + encodeURIComponent(cursor) : '');
  }

  async revalidateSafetyHistory(childId: string): Promise<void> {
    const generation = this.historyGeneration;
    try {
      const page = JSON.parse(await this.request(this.safetyHistoryPath(childId), http.RequestMethod.GET)) as SafetyHistoryPage;
      if (!Array.isArray(page.items)) { throw new Error('安全主题历史格式错误'); }
      if (generation !== this.historyGeneration ||
        !sameTimelineChild(this.active && this.foreground, this.data.children[this.selected]?.id || '', childId)) { return; }
      this.safetyHistory = page.items; this.safetyHistoryCursor = page.nextBefore || '';
    } catch (e) {
      if (generation === this.historyGeneration) {
        this.safetyHistory = []; this.safetyHistoryCursor = ''; this.safetyHistorySearched = false;
        this.safetyHistoryDetail = '';
      }
    }
  }

  async loadSafetyHistory(append: boolean = false): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || (append && !this.safetyHistoryCursor)) { return; }
    if (!validHistoryRange(this.historyFrom, this.historyTo)) {
      this.message = '请输入有效的 UTC 起止日期（年-月-日）'; return;
    }
    const generation = this.historyGeneration;
    const path = this.safetyHistoryPath(child.id, append ? this.safetyHistoryCursor : '');
    this.busy = true; this.message = '';
    if (!append) {
      this.safetyHistory = []; this.safetyHistoryCursor = ''; this.safetyHistorySearched = false; this.safetyHistoryDetail = '';
    }
    try {
      const page = JSON.parse(await this.request(path, http.RequestMethod.GET)) as SafetyHistoryPage;
      if (!Array.isArray(page.items)) { throw new Error('安全主题历史格式错误'); }
      if (generation !== this.historyGeneration ||
        !sameTimelineChild(this.active && this.foreground, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.safetyHistory = append ? this.safetyHistory.concat(page.items) : page.items;
      this.safetyHistoryCursor = page.nextBefore || ''; this.safetyHistorySearched = true;
    } catch (e) {
      if (generation === this.historyGeneration) { this.message = e instanceof Error ? e.message : '安全主题历史加载失败'; }
    } finally { this.busy = false; }
  }

  discussionHistoryPath(childId: string, cursor: string = ''): string {
    return '/v1/children/' + encodeURIComponent(childId) + '/discussion-history?from=' +
      encodeURIComponent(this.historyFrom) + '&to=' + encodeURIComponent(this.historyTo) +
      (cursor ? '&before=' + encodeURIComponent(cursor) : '');
  }

  async revalidateDiscussionHistory(childId: string): Promise<void> {
    const generation = this.historyGeneration;
    try {
      const page = JSON.parse(await this.request(this.discussionHistoryPath(childId), http.RequestMethod.GET)) as DiscussionHistoryPage;
      if (!Array.isArray(page.items)) { throw new Error('留言历史格式错误'); }
      if (generation !== this.historyGeneration ||
        !sameTimelineChild(this.active && this.foreground, this.data.children[this.selected]?.id || '', childId)) { return; }
      this.discussionHistory = page.items; this.discussionHistoryCursor = page.nextBefore || '';
    } catch (e) {
      if (generation === this.historyGeneration) {
        this.discussionHistory = []; this.discussionHistoryCursor = ''; this.discussionHistorySearched = false;
      }
    }
  }

  async loadDiscussionHistory(append: boolean = false): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || (append && !this.discussionHistoryCursor)) { return; }
    if (!validHistoryRange(this.historyFrom, this.historyTo)) {
      this.message = '请输入有效的 UTC 起止日期（年-月-日）'; return;
    }
    const generation = this.historyGeneration;
    const path = this.discussionHistoryPath(child.id, append ? this.discussionHistoryCursor : '');
    this.busy = true; this.message = '';
    if (!append) { this.discussionHistory = []; this.discussionHistoryCursor = ''; this.discussionHistorySearched = false; }
    try {
      const page = JSON.parse(await this.request(path, http.RequestMethod.GET)) as DiscussionHistoryPage;
      if (!Array.isArray(page.items)) { throw new Error('留言历史格式错误'); }
      if (generation !== this.historyGeneration ||
        !sameTimelineChild(this.active && this.foreground, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.discussionHistory = append ? this.discussionHistory.concat(page.items) : page.items;
      this.discussionHistoryCursor = page.nextBefore || ''; this.discussionHistorySearched = true;
    } catch (e) {
      if (generation === this.historyGeneration) { this.message = e instanceof Error ? e.message : '留言历史加载失败'; }
    } finally { this.busy = false; }
  }

  async loadHistory(append: boolean = false): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || (append && !this.historyCursor)) { return; }
    if (!validHistoryRange(this.historyFrom, this.historyTo)) {
      this.message = '请输入有效的 UTC 起止日期（年-月-日）'; return;
    }
    if (!append) { this.clearHistory(); }
    const generation = this.historyGeneration;
    const cursor = append ? this.historyCursor : '';
    const path = '/v1/children/' + encodeURIComponent(child.id) + '/reading-history?from=' +
      encodeURIComponent(this.historyFrom) + '&to=' + encodeURIComponent(this.historyTo) +
      '&source=' + encodeURIComponent(this.historySource) + (cursor ? '&before=' + encodeURIComponent(cursor) : '');
    this.busy = true; this.message = '';
    try {
      const page = JSON.parse(await this.request(path, http.RequestMethod.GET)) as TimelinePage;
      if (!Array.isArray(page.items)) { throw new Error('历史记录格式错误'); }
      if (generation !== this.historyGeneration ||
        !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.historyItems = append ? this.historyItems.concat(page.items) : page.items;
      this.historyCursor = page.nextBefore || ''; this.historySearched = true;
    } catch (e) {
      if (generation === this.historyGeneration) { this.message = e instanceof Error ? e.message : '历史记录加载失败'; }
    } finally { this.busy = false; }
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
      if (this.active) { this.signedIn = true; }
      const saved = new StoredSession(); saved.role = this.role; saved.endpoint = this.endpoint; saved.token = this.token;
      try { await saveSession(saved); } catch (e) { this.message = '本次登录有效，系统安全存储不可用'; }
    } catch (e) { this.token = ''; this.message = e instanceof Error ? e.message : '登录失败'; }
    finally { this.password = ''; this.busy = false; }
  }
  async reload(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = '';
    try {
      await this.refresh();
      if (this.tab === 4) { await this.refreshDiscussionAccess(); }
      if (this.tab === 5 && this.role === 'parent') { await this.fetchCategory(this.categoryWeek || this.data.weekStart); }
      if (this.tab === 6 && this.role === 'parent') { await this.fetchWeekly(this.weeklyWeek || this.data.weekStart); }
    }
    catch (e) { this.clearDiscussionCache(); this.message = e instanceof Error ? e.message : '刷新失败'; }
    finally { this.busy = false; }
    if (this.tab === 7 && this.role === 'parent' && this.foreground && this.signedIn) { await this.assistantList(); }
    if (this.tab === 8 && this.role === 'parent' && this.foreground && this.signedIn && !this.suggestionEdit) {
      await this.loadRecommendations();
    }
    if (this.tab === 11 && this.role === 'parent' && this.foreground && this.signedIn && !this.practiceId) {
      await this.loadPractice();
    }
    if (this.tab === 12 && this.role === 'parent' && this.foreground && this.signedIn && !this.voiceTarget) {
      await this.loadPracticeReports();
    }
  }

  clearCategory(): void {
    this.categoryGeneration++;
    this.categoryReport = new CategoryReport(); this.categoryLoaded = false; this.categoryDetail = '';
  }

  async fetchCategory(week: string): Promise<void> {
    const child = this.data.children[this.selected];
    this.clearCategory();
    if (!child || !shiftWeek(week, 0)) { return; }
    this.categoryWeek = week;
    const generation = this.categoryGeneration;
    const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) +
      '/category-comparison?week=' + encodeURIComponent(week), http.RequestMethod.GET);
    const report = JSON.parse(raw) as CategoryReport;
    if (!Array.isArray(report.items) || report.weekStart !== week) { throw new Error('分类报告格式错误'); }
    if (!this.foreground || generation !== this.categoryGeneration ||
      !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
    this.categoryReport = report; this.categoryLoaded = true;
  }

  async loadCategory(week: string): Promise<void> {
    if (this.busy || !week) { return; }
    this.busy = true; this.message = '';
    try { await this.fetchCategory(week); }
    catch (e) { this.message = e instanceof Error ? e.message : '分类报告加载失败'; }
    finally { this.busy = false; }
  }

  clearWeekly(): void {
    this.weeklyGeneration++;
    this.weeklyReport = new WeeklyReport(); this.weeklyLoaded = false; this.weeklyRecordId = '';
    this.interpretation = new Interpretation(); this.interpretationLoaded = false;
  }

  async fetchWeekly(week: string, append: boolean = false): Promise<void> {
    const child = this.data.children[this.selected];
    const cursor = append ? this.weeklyReport.nextBefore : null;
    const existing = append ? this.weeklyReport.records.slice() : [];
    const oldInterpretation = this.interpretation;
    const hadInterpretation = this.interpretationLoaded;
    this.clearWeekly();
    if (!child || !shiftWeek(week, 0) || (append && !cursor)) { return; }
    this.weeklyWeek = week;
    const generation = this.weeklyGeneration;
    const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) +
      '/weekly-report?week=' + encodeURIComponent(week) + (cursor ? '&before=' + encodeURIComponent(cursor) : ''),
      http.RequestMethod.GET);
    const report = JSON.parse(raw) as WeeklyReport;
    if (report.weekStart !== week || !Array.isArray(report.records) || !Array.isArray(report.days)) {
      throw new Error('周报数据格式错误');
    }
    if (!this.foreground || generation !== this.weeklyGeneration ||
      !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
    report.records = existing.concat(report.records.filter((r: WeeklyRecord) =>
      !existing.some((old: WeeklyRecord) => old.sessionId === r.sessionId)));
    this.weeklyReport = report; this.weeklyLoaded = true;
    if (hadInterpretation && oldInterpretation.evidence.weekStart === week &&
      oldInterpretation.evidence.updatedAt === report.updatedAt) {
      this.interpretation = oldInterpretation; this.interpretationLoaded = true;
    }
  }

  async loadWeekly(week: string, append: boolean = false): Promise<void> {
    if (this.busy || !week) { return; }
    this.busy = true; this.message = '';
    try { await this.fetchWeekly(week, append); }
    catch (e) { this.message = e instanceof Error ? e.message : '周报加载失败'; }
    finally { this.busy = false; }
  }

  async interpretWeekly(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.weeklyLoaded) { return; }
    this.busy = true; this.message = ''; this.interpretationLoaded = false;
    const generation = this.weeklyGeneration;
    try {
      const body = new WeekBody(); body.week = this.weeklyWeek;
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) +
        '/assistant/report-interpretation', http.RequestMethod.POST, JSON.stringify(body));
      const result = JSON.parse(raw) as Interpretation;
      if (!Array.isArray(result.suggestions) || result.evidence.weekStart !== this.weeklyWeek) {
        throw new Error('解读格式错误');
      }
      if (this.foreground && generation === this.weeklyGeneration &&
        sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) {
        this.interpretation = result; this.interpretationLoaded = true;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '周报解读失败'; }
    finally { this.busy = false; }
  }

  metricLabel(id: string): string {
    if (id === 'time') { return '有效阅读时长'; }
    if (id === 'questions') { return '真实提问'; }
    return id.startsWith('category:') ? categoryName(id.slice(9)) : '统计依据';
  }

  metricValue(id: string): string {
    const metric = this.interpretation.evidence.metrics.find((m: EvidenceMetric) => m.id === id);
    if (!metric) { return ''; }
    return metric.unit === 'ms' ? Math.round(metric.value / 60000) + ' 分钟' : metric.value + ' 次';
  }

  clearRecommendations(): void {
    this.recommendationGeneration++; this.recommendationBooks = []; this.suggestions = [];
    this.recommendationStart = ''; this.recommendationEnd = ''; this.recommendationDaily = '15';
    this.suggestionEdit = ''; this.suggestionSegments = []; this.suggestionConfirm = false;
    this.suggestionDiscard = ''; this.suggestionRequest = '';
  }

  async loadRecommendations(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child) { return; }
    this.busy = true; this.message = '';
    const generation = this.recommendationGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/recommendations';
      const catalog = JSON.parse(await this.request(path + '/catalog', http.RequestMethod.GET)) as RecommendationCatalog;
      const batch = JSON.parse(await this.request(path + '/drafts', http.RequestMethod.GET)) as SuggestionBatch;
      if (!Array.isArray(catalog.items) || !Array.isArray(batch.items)) { throw new Error('推荐格式错误'); }
      if (!this.foreground || generation !== this.recommendationGeneration ||
        !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.recommendationBooks = catalog.items; this.suggestions = batch.items;
      if (!this.recommendationStart) {
        this.recommendationStart = new Date().toISOString().slice(0, 10);
        this.recommendationEnd = this.recommendationStart;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载推荐失败'; }
    finally { this.busy = false; }
  }

  validRecommendation(): boolean {
    const minutes = Number(this.recommendationDaily);
    const days = (new Date(this.recommendationEnd + 'T00:00:00Z').getTime() -
      new Date(this.recommendationStart + 'T00:00:00Z').getTime()) / 86400000;
    return validPlanRange(this.recommendationStart, this.recommendationEnd) &&
      this.recommendationStart >= new Date().toISOString().slice(0, 10) && days < 30 &&
      /^\d+$/.test(this.recommendationDaily) && minutes >= 1 && minutes <= 120;
  }

  async generateRecommendations(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.validRecommendation()) { return; }
    if (!this.suggestionRequest) {
      this.suggestionRequest = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    }
    const body = new SuggestionBody(); body.requestId = this.suggestionRequest;
    body.startDate = this.recommendationStart; body.endDate = this.recommendationEnd;
    body.dailyMinutes = Number(this.recommendationDaily);
    this.busy = true; this.message = '';
    const generation = this.recommendationGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/recommendations/drafts';
      const batch = JSON.parse(await this.request(path, http.RequestMethod.POST, JSON.stringify(body))) as SuggestionBatch;
      if (!Array.isArray(batch.items)) { throw new Error('推荐格式错误'); }
      if (!this.foreground || generation !== this.recommendationGeneration) { return; }
      this.suggestions = batch.items; this.suggestionRequest = '';
      this.message = batch.items.length ? '推荐草稿已生成，请检查后确认' : '当前没有符合时长的绘本';
    } catch (e) { this.message = '生成尚未确认，可重试同一请求'; }
    finally { this.busy = false; }
  }

  editSuggestion(s: Suggestion): void {
    this.suggestionEdit = s.id; this.suggestionSegments = s.segmentIds.slice();
    this.recommendationStart = s.startDate; this.recommendationEnd = s.endDate;
    this.recommendationDaily = s.dailyMinutes.toString(); this.suggestionConfirm = false; this.suggestionDiscard = '';
  }

  async confirmSuggestion(s: Suggestion): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.validRecommendation() || !this.suggestionSegments.length) { return; }
    const body = new ConfirmSuggestionBody(); body.startDate = this.recommendationStart;
    body.endDate = this.recommendationEnd; body.dailyMinutes = Number(this.recommendationDaily);
    body.segmentIds = this.suggestionSegments.slice(); this.busy = true; this.message = '';
    const generation = this.recommendationGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/recommendations/' + encodeURIComponent(s.id) + '/confirm';
      const result = JSON.parse(await this.request(path, http.RequestMethod.POST, JSON.stringify(body))) as PlanResult;
      if (!result.planId) { throw new Error('计划响应格式错误'); }
      if (!this.foreground || generation !== this.recommendationGeneration) { return; }
      s.status = 'confirmed'; s.planId = result.planId; this.suggestions = this.suggestions.slice();
      this.suggestionEdit = ''; this.suggestionConfirm = false; this.message = '家庭计划已建立';
    } catch (e) { this.message = e instanceof Error ? e.message : '确认失败，可重试'; }
    finally { this.busy = false; }
  }

  async discardSuggestion(s: Suggestion): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child) { return; }
    this.busy = true; this.message = '';
    const generation = this.recommendationGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/recommendations/' + encodeURIComponent(s.id) + '/discard';
      await this.request(path, http.RequestMethod.POST);
      if (!this.foreground || generation !== this.recommendationGeneration) { return; }
      s.status = 'discarded'; this.suggestions = this.suggestions.slice(); this.suggestionDiscard = '';
      this.message = '草稿已放弃';
    } catch (e) { this.message = e instanceof Error ? e.message : '放弃失败'; }
    finally { this.busy = false; }
  }

  recommendationTitle(id: string): string {
    return this.recommendationBooks.find((b: RecommendationBook) => b.packId === id)?.title || id;
  }

  toggleSuggestionSegment(s: Suggestion, id: string): void {
    const selected = this.suggestionSegments.slice();
    const index = selected.indexOf(id);
    if (index >= 0) { selected.splice(index, 1); } else { selected.push(id); }
    this.suggestionSegments = s.segmentIds.filter((segment: string) => selected.indexOf(segment) >= 0);
    this.suggestionConfirm = false;
  }

  clearAssistant(): void {
    this.clearSimulation();
    this.clearFamilyReading();
    this.assistantGeneration++;
    this.assistantSessions = []; this.assistantId = ''; this.assistantTurns = [];
    this.assistantDraft = ''; this.assistantPack = ''; this.assistantPending = ''; this.assistantChoosePack = false;
    this.assistantPendingBody = ''; this.assistantPendingPack = '';
    this.assistantDetail = 0; this.assistantPosition = null; this.assistantRestorePending = false;
  }

  clearSimulation(): void {
    this.simulationGeneration++; this.simulationPack = ''; this.simulationSegment = ''; this.simulationItems = [];
  }

  async generateSimulation(): Promise<void> {
    const child = this.data.children[this.selected];
    const pack = this.data.packs.find((p: Pack) => p.id === this.simulationPack);
    if (this.busy || !child || !pack || pack.segmentIds.indexOf(this.simulationSegment) < 0) { return; }
    const generation = this.simulationGeneration;
    const body = new SimulationBody(); body.packId = pack.id; body.segmentId = this.simulationSegment;
    this.busy = true; this.message = ''; this.simulationItems = [];
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/simulated-questions',
        http.RequestMethod.POST, JSON.stringify(body));
      const result = JSON.parse(raw) as SimulationResult;
      if (!this.foreground || generation !== this.simulationGeneration || this.data.children[this.selected]?.id !== child.id) { return; }
      if (!validSimulationResult(result, body.segmentId)) { throw new Error('模拟结果格式错误'); }
      this.simulationItems = result.items;
    } catch (e) {
      if (generation === this.simulationGeneration) { this.message = '模拟问法生成失败，请重试'; }
    } finally { this.busy = false; }
  }

  clearFamilyReading(): void {
    this.familyGeneration++; this.familyReadingList = []; this.familyReading = new FamilyReadingState();
    this.familyPack = ''; this.familyStart = '1'; this.familyEnd = '1'; this.familyAnswer = '';
    this.familyMode = 'text'; this.familyFeedback = 'unsure'; this.familyAskFollow = false;
    this.familyReveal = false;
    this.familyCreateKey = ''; this.familyCreateSignature = ''; this.familyPending = null;
    this.familySendingPending = false; this.familyExitConfirm = false;
  }

  clearPractice(): void {
    this.practiceGeneration++; this.practices = []; this.practiceId = ''; this.practiceSegments = [];
    this.clearPracticeReports();
    this.clearFamilyVoice();
    this.clearDailyLimit();
  }

  clearDailyLimit(): void {
    this.dailyGeneration++; this.dailyLimit = new DailyLimit(); this.dailyMinutes = '';
    this.dailyZone = 'Asia/Shanghai'; this.dailyEditing = false;
    this.unreadReading = new UnreadReading(); this.unreadThreshold = '3'; this.unreadEditing = false;
  }

  async loadDailyLimit(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.dailyGeneration;
    this.busy = true;
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/daily-reading-limit',
        http.RequestMethod.GET);
      if (!this.foreground || generation !== this.dailyGeneration) { return; }
      const result = JSON.parse(raw) as DailyLimit;
      this.dailyLimit = result; this.dailyMinutes = result.limitMinutes === null ? '' : result.limitMinutes.toString();
      this.dailyZone = result.timeZone; this.dailyEditing = false;
    } catch (e) {
      if (generation === this.dailyGeneration) { this.message = '每日上限加载失败或权限已变更'; }
    } finally { this.busy = false; }
    if (generation === this.dailyGeneration && this.foreground) { await this.loadUnreadReading(); }
  }

  async saveDailyLimit(disable: boolean): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const value = Number(this.dailyMinutes);
    if (!disable && (!/^\d+$/.test(this.dailyMinutes) || value < 1 || value > 1440)) {
      this.message = '请输入 1 至 1440 分钟'; return;
    }
    const body = new DailyLimitUpdate(); body.limitMinutes = disable ? null : value;
    body.timeZone = this.dailyZone.trim(); body.expectedRevision = this.dailyLimit.revision;
    const generation = this.dailyGeneration;
    this.busy = true;
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/daily-reading-limit',
        http.RequestMethod.PUT, JSON.stringify(body));
      if (!this.foreground || generation !== this.dailyGeneration) { return; }
      this.dailyLimit = JSON.parse(raw) as DailyLimit;
      this.dailyMinutes = this.dailyLimit.limitMinutes === null ? '' : this.dailyLimit.limitMinutes.toString();
      this.dailyZone = this.dailyLimit.timeZone; this.dailyEditing = false;
      this.message = disable ? '每日提醒已关闭' : '每日上限已保存';
    } catch (e) {
      if (generation === this.dailyGeneration) { this.message = '保存失败，请重新加载并核对版本或时区'; }
    } finally { this.busy = false; }
  }

  async loadUnreadReading(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.dailyGeneration;
    this.busy = true;
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/unread-reading', http.RequestMethod.GET);
      if (!this.foreground || generation !== this.dailyGeneration) { return; }
      this.unreadReading = JSON.parse(raw) as UnreadReading;
      this.unreadThreshold = this.unreadReading.thresholdDays.toString(); this.unreadEditing = false;
    } catch (e) {
      if (generation === this.dailyGeneration) { this.message = '未读统计加载失败或权限已变更'; }
    } finally { this.busy = false; }
  }

  async saveUnreadReading(): Promise<void> {
    const child = this.data.children[this.selected];
    const days = Number(this.unreadThreshold);
    if (!child || this.busy) { return; }
    if (!/^\d+$/.test(this.unreadThreshold) || days < 1 || days > 30) {
      this.message = '请输入 1 至 30 天'; return;
    }
    const generation = this.dailyGeneration;
    const body = new UnreadUpdate(); body.thresholdDays = days; body.expectedRevision = this.unreadReading.revision;
    this.busy = true;
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/unread-reading',
        http.RequestMethod.PUT, JSON.stringify(body));
      if (!this.foreground || generation !== this.dailyGeneration) { return; }
      this.unreadReading = JSON.parse(raw) as UnreadReading;
      this.unreadThreshold = this.unreadReading.thresholdDays.toString(); this.unreadEditing = false;
      this.message = '未读提醒阈值已保存';
    } catch (e) {
      if (generation === this.dailyGeneration) { this.message = '保存失败，请重新加载设置'; }
    } finally { this.busy = false; }
  }

  clearFamilyVoice(): void {
    this.familyVoiceGeneration++;
    if (this.familyVoicePlaying) { this.practiceAudio.cancel(); }
    this.familyVoicePlaying = false; this.familyVoiceGrants = []; this.familyVoiceShares = []; this.familyVoiceManage = false;
    this.familyVoiceChildren = []; this.familyVoiceChild = '';
  }

  familyVoicePath(child: string): string {
    return '/v1/children/' + encodeURIComponent(child) + '/family-voice';
  }

  async loadFamilyVoice(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || this.familyVoicePlaying) { return; }
    const generation = this.familyVoiceGeneration;
    this.busy = true; this.message = '';
    try {
      const childrenRaw = await this.request('/v1/app/parent/family-voice/children', http.RequestMethod.GET);
      const children = (JSON.parse(childrenRaw) as VoiceChildren).items;
      if (!this.foreground || generation !== this.familyVoiceGeneration) { return; }
      this.familyVoiceChildren = children;
      if (!this.familyVoiceChild || (this.familyVoiceChild !== child?.id &&
        !children.some((c: VoiceChild) => c.id === this.familyVoiceChild))) {
        this.familyVoiceChild = child ? child.id : (children.length ? children[0].id : '');
      }
      if (!this.familyVoiceChild) {
        this.familyVoiceShares = []; this.familyVoiceGrants = []; this.familyVoiceManage = false; return;
      }
      const base = this.familyVoicePath(this.familyVoiceChild);
      const raw = await this.request(base + '/shares', http.RequestMethod.GET);
      const shares = JSON.parse(raw) as FamilyVoiceShares;
      let grants = new FamilyVoiceGrants();
      let manage = false;
      try {
        grants = JSON.parse(await this.request(base + '/grants', http.RequestMethod.GET)) as FamilyVoiceGrants;
        manage = true;
      } catch (e) { /* 接收成员可以收听自己的消息，只有监护人可管理许可。 */ }
      if (!this.foreground || generation !== this.familyVoiceGeneration) { return; }
      this.familyVoiceShares = shares.items; this.familyVoiceGrants = grants.items; this.familyVoiceManage = manage;
    } catch (e) {
      if (generation === this.familyVoiceGeneration) { this.familyVoiceShares = []; this.familyVoiceGrants = [];
        this.familyVoiceManage = false; this.message = '家庭语音加载失败或授权已变更'; }
    } finally { this.busy = false; }
  }

  async setFamilyVoiceGrant(item: FamilyVoiceGrant): Promise<void> {
    const child = this.familyVoiceChild;
    if (!child || this.busy || !this.familyVoiceManage) { return; }
    const body = new FamilyVoicePermission(); body.enabled = !item.grantId;
    this.busy = true; this.message = '';
    try {
      await this.request(this.familyVoicePath(child) + '/grants/' + encodeURIComponent(item.memberId) +
        '/' + encodeURIComponent(item.purpose), http.RequestMethod.PUT, JSON.stringify(body));
      this.message = body.enabled ? '已单独授权' : '已撤回并清除对应语音';
    } catch (e) { this.message = '授权更新失败'; }
    finally { this.busy = false; }
    await this.loadFamilyVoice();
  }

  async playFamilyVoice(item: FamilyVoiceShare): Promise<void> {
    const child = this.familyVoiceChild;
    if (!child || this.busy || this.familyVoicePlaying) { return; }
    const generation = this.familyVoiceGeneration;
    this.busy = true; this.familyVoicePlaying = true;
    try {
      const data = await this.practiceBinary(this.familyVoicePath(child) + '/shares/' +
        encodeURIComponent(item.id) + '/audio', http.RequestMethod.GET);
      if (data && this.foreground && generation === this.familyVoiceGeneration && this.tab === 13) {
        await this.practiceAudio.play(data);
      }
    } catch (e) {
      if (generation === this.familyVoiceGeneration) { this.message = '语音不可播放或授权已撤回'; }
    } finally { this.busy = false; this.familyVoicePlaying = false; }
  }

  selectVoiceChild(id: string): void {
    if (this.busy || this.familyVoiceChild === id) { return; }
    this.clearFamilyVoice(); this.familyVoiceChild = id; this.loadFamilyVoice();
  }

  clearPracticeReports(): void {
    this.voiceGeneration++; this.practiceAudio.cancel();
    this.practiceReports = []; this.voiceTarget = ''; this.voiceRecording = false; this.voiceReady = false;
    this.voiceDraft = null; this.voiceRequest = '';
  }

  practiceReportKey(item: PracticeReport): string { return item.sessionId + ':' + item.segmentId; }

  practiceMediaPath(child: string): string {
    return '/v1/children/' + encodeURIComponent(child) + '/reading-practice';
  }

  async loadPracticeReports(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.voiceGeneration;
    this.busy = true; this.message = '';
    try {
      const raw = await this.request(this.practiceMediaPath(child.id) + '/reports', http.RequestMethod.GET);
      const result = JSON.parse(raw) as PracticeReports;
      if (!this.foreground || generation !== this.voiceGeneration) { return; }
      if (JSON.stringify(this.practiceReports) !== JSON.stringify(result.items)) { this.practiceReports = result.items; }
    } catch (e) {
      if (generation === this.voiceGeneration) { this.practiceReports = []; this.message = '朗读摘要加载失败'; }
    } finally { this.busy = false; }
  }

  async practiceBinary(path: string, method: http.RequestMethod, data?: ArrayBuffer): Promise<ArrayBuffer | null> {
    const client = http.createHttp();
    try {
      const options: http.HttpRequestOptions = {
        method: method, connectTimeout: 5000, readTimeout: 10000,
        header: { 'Content-Type': 'audio/wav', 'Authorization': 'Bearer ' + this.token },
        expectDataType: method === http.RequestMethod.GET ? http.HttpDataType.ARRAY_BUFFER : http.HttpDataType.STRING,
        extraData: data
      };
      const result = await client.request(this.endpoint + path, options);
      if (result.responseCode !== 200) { throw new Error('音频请求失败'); }
      return method === http.RequestMethod.GET ? result.result as ArrayBuffer : null;
    } finally { client.destroy(); }
  }

  async clipConsent(item: PracticeReport, revoke: boolean): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    this.busy = true; this.message = '';
    try {
      const base = this.practiceMediaPath(child.id);
      if (revoke && item.consentId) {
        await this.request(base + '/consents/' + encodeURIComponent(item.consentId), http.RequestMethod.DELETE);
      } else if (!revoke) {
        const body = new ClipConsentBody(); body.segmentId = item.segmentId;
        await this.request(base + '/' + encodeURIComponent(item.sessionId) + '/consents',
          http.RequestMethod.POST, JSON.stringify(body));
      }
    } catch (e) { this.message = '授权操作失败'; return; }
    finally { this.busy = false; }
    await this.loadPracticeReports();
  }

  async playChildClip(item: PracticeReport): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || !item.consentId || !item.audioReady || this.busy) { return; }
    const generation = this.voiceGeneration;
    this.busy = true; this.message = '';
    try {
      const data = await this.practiceBinary(this.practiceMediaPath(child.id) + '/consents/' +
        encodeURIComponent(item.consentId) + '/audio', http.RequestMethod.GET);
      if (data && this.foreground && generation === this.voiceGeneration) { await this.practiceAudio.play(data); }
    } catch (e) { if (generation === this.voiceGeneration) { this.message = '片段不可播放或授权已撤回'; } }
    finally { this.busy = false; }
  }

  async recordVoice(item: PracticeReport): Promise<void> {
    if (this.busy || this.voiceRecording) { return; }
    const generation = this.voiceGeneration;
    this.voiceTarget = this.practiceReportKey(item); this.voiceRecording = true; this.voiceReady = false;
    this.voiceDraft = null; this.voiceRequest = '';
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const data = await this.practiceAudio.record(context);
      if (generation !== this.voiceGeneration || !this.foreground) { return; }
      this.voiceDraft = data; this.voiceReady = true;
      this.voiceRequest = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    } catch (e) {
      if (generation === this.voiceGeneration) {
        this.voiceTarget = ''; this.voiceReady = false; this.voiceDraft = null;
        this.message = e instanceof Error ? e.message : '录音失败，请检查麦克风权限';
      }
    }
    finally { if (generation === this.voiceGeneration) { this.voiceRecording = false; } }
  }

  async previewVoice(): Promise<void> {
    if (!this.voiceDraft || this.busy) { return; }
    this.busy = true;
    try { await this.practiceAudio.play(this.voiceDraft); }
    catch (e) { this.message = '语音预览失败'; }
    finally { this.busy = false; }
  }

  async sendVoice(item: PracticeReport): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy || !this.voiceDraft || !this.voiceRequest || this.voiceTarget !== this.practiceReportKey(item)) { return; }
    const generation = this.voiceGeneration;
    this.busy = true; this.message = '';
    try {
      await this.practiceBinary(this.practiceMediaPath(child.id) + '/reports/' + encodeURIComponent(item.sessionId) + '/' +
        encodeURIComponent(item.segmentId) + '/replies/' + encodeURIComponent(this.voiceRequest),
        http.RequestMethod.PUT, this.voiceDraft);
      if (generation !== this.voiceGeneration) { return; }
      this.voiceDraft = null; this.voiceTarget = ''; this.voiceReady = false; this.voiceRequest = '';
      this.message = '语音回复已发送';
    } catch (e) { if (generation === this.voiceGeneration) { this.message = '发送失败，可重试同一录音'; } return; }
    finally { this.busy = false; }
    await this.loadPracticeReports();
  }

  discardVoice(): void {
    this.voiceGeneration++; this.practiceAudio.cancel();
    this.voiceTarget = ''; this.voiceRecording = false; this.voiceReady = false;
    this.voiceDraft = null; this.voiceRequest = '';
  }

  async revokeVoice(id: string): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    this.busy = true;
    try {
      await this.request(this.practiceMediaPath(child.id) + '/replies/' + encodeURIComponent(id), http.RequestMethod.DELETE);
    } catch (e) { this.message = '撤回失败'; return; }
    finally { this.busy = false; }
    await this.loadPracticeReports();
  }

  async loadPractice(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.practiceGeneration;
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/task-practice', http.RequestMethod.GET);
      const result = JSON.parse(raw) as TaskPracticeList;
      if (!this.foreground || generation !== this.practiceGeneration) { return; }
      if (JSON.stringify(this.practices) !== JSON.stringify(result.items)) {
        this.practices = result.items; this.practiceId = ''; this.practiceSegments = [];
      }
    } catch (e) {
      if (generation === this.practiceGeneration) { this.practices = []; this.message = '任务页段加载失败'; }
    } finally { this.busy = false; }
  }

  openPractice(item: TaskPractice): void {
    this.practiceId = item.assignmentId; this.practiceSegments = item.selected.slice();
  }

  togglePractice(item: TaskPractice, id: string): void {
    const selected = this.practiceSegments.slice();
    const index = selected.indexOf(id);
    if (index >= 0) { selected.splice(index, 1); }
    else if (selected.length < 50) { selected.push(id); }
    else { this.message = '每次最多选择 50 段'; return; }
    this.practiceSegments = item.segments.filter((s: PracticeSegment) => selected.indexOf(s.id) >= 0)
      .map((s: PracticeSegment) => s.id);
  }

  async savePractice(item: TaskPractice): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy || this.practiceSegments.length === 0) { return; }
    const body = new TaskPracticeBody();
    body.expectedRevision = item.revision; body.segmentIds = this.practiceSegments.slice();
    const generation = this.practiceGeneration;
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/children/' + encodeURIComponent(child.id) + '/task-practice/' +
        encodeURIComponent(item.assignmentId), http.RequestMethod.PUT, JSON.stringify(body));
      const result = JSON.parse(raw) as TaskPracticeResult;
      if (!this.foreground || generation !== this.practiceGeneration) { return; }
      this.practices = this.practices.map((p: TaskPractice) => {
        if (p.assignmentId === item.assignmentId) { p.revision = result.revision; p.selected = result.selected; }
        return p;
      });
      this.practiceId = ''; this.practiceSegments = []; this.message = '练习页段已保存';
    } catch (e) {
      if (generation === this.practiceGeneration) { this.message = '保存失败，请刷新任务后重试'; }
    } finally { this.busy = false; }
  }

  familyPath(child: string): string {
    return '/v1/children/' + encodeURIComponent(child) + '/family-reading/sessions';
  }

  async loadFamilyReading(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.familyGeneration;
    this.busy = true; this.message = '';
    try {
      const result = JSON.parse(await this.request(this.familyPath(child.id), http.RequestMethod.GET)) as FamilyReadingList;
      if (!this.foreground || generation !== this.familyGeneration) { return; }
      this.familyReadingList = result.items;
    } catch (e) { this.message = '亲子共读列表加载失败'; }
    finally { this.busy = false; }
  }

  async openFamilyReading(id: string): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy) { return; }
    const generation = this.familyGeneration;
    this.busy = true; this.message = '';
    try {
      const result = JSON.parse(await this.request(this.familyPath(child.id) + '/' + encodeURIComponent(id),
        http.RequestMethod.GET)) as FamilyReadingState;
      if (!this.foreground || generation !== this.familyGeneration) { return; }
      this.familyReading = result; this.familyPending = null; this.familySendingPending = false;
      this.familyAnswer = ''; this.familyExitConfirm = false; this.familyReveal = false;
    } catch (e) { this.message = '共读记录不可用，请核对书包权限'; }
    finally { this.busy = false; }
  }

  async createFamilyReading(): Promise<void> {
    const child = this.data.children[this.selected];
    const pack = this.data.packs.find((p: Pack) => p.id === this.familyPack);
    const start = Number(this.familyStart); const end = Number(this.familyEnd);
    if (!child || !pack || this.busy || !Number.isInteger(start) || !Number.isInteger(end) ||
      start < 1 || end < start || end > pack.segmentIds.length || end - start >= 50) {
      this.message = '请选择有效的片段范围，每次最多 50 段'; return;
    }
    const body = new FamilyReadingCreate();
    body.packId = pack.id; body.segmentIds = pack.segmentIds.slice(start - 1, end);
    const signature = JSON.stringify([child.id, body.packId, body.segmentIds]);
    if (!this.familyCreateKey || this.familyCreateSignature !== signature) {
      this.familyCreateKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
      this.familyCreateSignature = signature;
    }
    body.clientId = this.familyCreateKey;
    const generation = this.familyGeneration;
    this.busy = true; this.message = '';
    try {
      const result = JSON.parse(await this.request(this.familyPath(child.id), http.RequestMethod.POST,
        JSON.stringify(body))) as FamilyReadingState;
      if (!this.foreground || generation !== this.familyGeneration) { return; }
      this.familyReading = result; this.familyCreateKey = ''; this.familyCreateSignature = '';
      this.familyAnswer = ''; this.familyExitConfirm = false; this.familyReveal = false;
    } catch (e) { this.message = '创建未确认，可按原范围重试'; }
    finally { this.busy = false; }
  }

  async submitFamilyAnswer(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy || !this.familyReading.id || this.familyReading.status !== 'active') { return; }
    if (!this.familyPending) {
      if (!this.familyAnswer.trim()) { return; }
      const body = new FamilyReadingSubmit();
      body.requestId = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
      body.index = this.familyReading.index; body.followUp = this.familyReading.followUp;
      body.mode = this.familyMode; body.answer = this.familyAnswer.trim(); body.feedback = this.familyFeedback;
      body.askFollowUp = !body.followUp && this.familyAskFollow;
      this.familyPending = body; this.familySendingPending = true;
    }
    const generation = this.familyGeneration;
    this.busy = true; this.message = '';
    try {
      const result = JSON.parse(await this.request(this.familyPath(child.id) + '/' +
        encodeURIComponent(this.familyReading.id) + '/answers', http.RequestMethod.POST,
        JSON.stringify(this.familyPending))) as FamilyReadingState;
      if (!this.foreground || generation !== this.familyGeneration) { return; }
      this.familyReading = result; this.familyPending = null; this.familySendingPending = false;
      this.familyAnswer = ''; this.familyFeedback = 'unsure'; this.familyAskFollow = false; this.familyReveal = false;
    } catch (e) { this.message = '本轮保存未确认，请重试或刷新共读记录'; }
    finally { this.busy = false; }
  }

  async exitFamilyReading(): Promise<void> {
    const child = this.data.children[this.selected];
    if (!child || this.busy || !this.familyReading.id) { return; }
    if (!this.familyExitConfirm) { this.familyExitConfirm = true; return; }
    const generation = this.familyGeneration;
    this.busy = true; this.message = '';
    try {
      await this.request(this.familyPath(child.id) + '/' + encodeURIComponent(this.familyReading.id) + '/exit',
        http.RequestMethod.POST, '{}');
      if (!this.foreground || generation !== this.familyGeneration) { return; }
      this.familyReading = new FamilyReadingState(); this.familyPending = null; this.familySendingPending = false;
      this.familyExitConfirm = false; this.familyAnswer = '';
    } catch (e) { this.message = '退出未确认，请重试'; }
    finally { this.busy = false; }
    await this.loadFamilyReading();
  }

  openAssistantDetail(turn: AssistantTurn): void {
    if (!this.assistantId || this.assistantPending || turn.sequence < 1) { return; }
    this.assistantPosition = captureAssistantPosition(this.assistantId, turn.sequence,
      this.assistantScroller.currentOffset().yOffset, this.assistantDraft, this.assistantPack,
      this.pageScroller.currentOffset().yOffset);
    this.assistantDetail = turn.sequence;
  }

  returnAssistantList(): void {
    const position = restoreAssistantPosition(this.assistantPosition, this.assistantId);
    if (position) {
      this.assistantDraft = position.draft; this.assistantPack = position.packId;
      this.assistantRestorePending = true;
    }
    this.assistantDetail = 0;
  }

  restoreAssistantScroll(): void {
    if (!this.assistantRestorePending) { return; }
    const position = restoreAssistantPosition(this.assistantPosition, this.assistantId);
    this.assistantRestorePending = false;
    if (position) {
      setTimeout(() => {
        if (!this.assistantDetail && this.assistantId === position.sessionId) {
          this.assistantScroller.scrollTo({ xOffset: 0, yOffset: position.offset, animation: false });
          this.pageScroller.scrollTo({ xOffset: 0, yOffset: position.pageOffset, animation: false });
        }
      }, 100);
    }
  }

  applyAssistantContext(result: AssistantContext): void {
    if (!result.id || !Array.isArray(result.turns)) { throw new Error('会话格式错误'); }
    this.assistantId = result.id; this.assistantTurns = result.turns;
    if (result.pending) {
      this.assistantPending = result.pending.requestId;
      this.assistantPendingBody = result.pending.body; this.assistantPendingPack = result.pending.packId || '';
      this.assistantDraft = result.pending.body; this.assistantPack = result.pending.packId || '';
    } else if (!this.assistantPending || result.lastRequestId === this.assistantPending) {
      if (this.assistantPending) { this.assistantDraft = ''; }
      this.assistantPending = ''; this.assistantPendingBody = ''; this.assistantPendingPack = '';
    }
  }

  async assistantList(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child) { return; }
    this.busy = true; this.message = '';
    const generation = this.assistantGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/assistant/sessions';
      const raw = await this.request(path, http.RequestMethod.GET);
      const list = JSON.parse(raw) as AssistantList;
      if (!Array.isArray(list.items)) { throw new Error('会话列表格式错误'); }
      if (!this.foreground || generation !== this.assistantGeneration ||
        !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.assistantSessions = list.items;
      const selectedId = this.assistantId || (list.items.length > 0 ? list.items[0].id : '');
      if (selectedId) {
        const context = await this.request(path + '/' + encodeURIComponent(selectedId), http.RequestMethod.GET);
        const result = JSON.parse(context) as AssistantContext;
        if (this.foreground && generation === this.assistantGeneration) {
          this.applyAssistantContext(result);
        }
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载会话失败'; }
    finally { this.busy = false; }
  }

  async assistantOpen(id: string): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || this.assistantPending) { return; }
    this.busy = true; this.message = '';
    const generation = ++this.assistantGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/assistant/sessions';
      const raw = id ? await this.request(path + '/' + encodeURIComponent(id), http.RequestMethod.GET)
        : await this.request(path, http.RequestMethod.POST);
      const result = JSON.parse(raw) as AssistantContext;
      if (!result.id || !Array.isArray(result.turns)) { throw new Error('会话格式错误'); }
      if (!this.foreground || generation !== this.assistantGeneration ||
        !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.assistantDetail = 0; this.assistantPosition = null; this.assistantRestorePending = false;
      this.assistantDraft = ''; this.assistantPack = ''; this.applyAssistantContext(result);
      if (!id) {
        const entry = new AssistantSession(); entry.id = result.id; entry.createdAt = '新会话';
        this.assistantSessions = [entry, ...this.assistantSessions];
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '打开会话失败'; }
    finally { this.busy = false; }
  }

  async assistantSend(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.assistantId || !this.assistantDraft.trim()) { return; }
    if (!this.assistantPending) {
      this.assistantPending = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
      this.assistantPendingBody = this.assistantDraft.trim(); this.assistantPendingPack = this.assistantPack;
    }
    const body = new AssistantRequest(); body.requestId = this.assistantPending;
    body.body = this.assistantPendingBody; body.packId = this.assistantPendingPack || null;
    this.busy = true; this.message = '';
    const generation = this.assistantGeneration;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/assistant/sessions/' + encodeURIComponent(this.assistantId);
      await this.request(path + '/turns', http.RequestMethod.POST, JSON.stringify(body));
      const raw = await this.request(path, http.RequestMethod.GET);
      const result = JSON.parse(raw) as AssistantContext;
      if (!this.foreground || generation !== this.assistantGeneration ||
        !sameTimelineChild(this.active, this.data.children[this.selected]?.id || '', child.id)) { return; }
      this.assistantTurns = result.turns; this.assistantDraft = ''; this.assistantPending = '';
      this.assistantPendingBody = ''; this.assistantPendingPack = '';
    } catch (e) { this.message = '回答暂未确认，可重试同一问题'; }
    finally { this.busy = false; }
  }

  async assistantCancel(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child || !this.assistantId || !this.assistantPending) { return; }
    this.busy = true; this.message = '';
    const generation = this.assistantGeneration;
    const draft = this.assistantPendingBody;
    const pack = this.assistantPendingPack;
    const body = new RequestIdBody(); body.requestId = this.assistantPending;
    try {
      const path = '/v1/children/' + encodeURIComponent(child.id) + '/assistant/sessions/' + encodeURIComponent(this.assistantId);
      await this.request(path + '/cancel', http.RequestMethod.POST, JSON.stringify(body));
      const raw = await this.request(path, http.RequestMethod.GET);
      if (!this.foreground || generation !== this.assistantGeneration) { return; }
      const result = JSON.parse(raw) as AssistantContext;
      this.applyAssistantContext(result);
      this.assistantPending = ''; this.assistantPendingBody = ''; this.assistantPendingPack = '';
      this.assistantDraft = draft; this.assistantPack = pack;
      this.message = '已取消待答问题，草稿可继续编辑';
    } catch (e) { this.message = '取消未确认，网络恢复后可重试或重新打开会话'; }
    finally { this.busy = false; }
  }

  clearDiscussionCache(): void {
    this.clearTag();
    this.clearInbox();
    this.candidates = []; this.threads = []; this.messages = []; this.threadId = '';
    this.candidateKey = ''; this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
    this.moreMessages = false; this.sourceFilter = '';
  }

  async refreshDiscussionAccess(): Promise<void> {
    try {
      const raw = await this.request('/v1/app/parent/discussions', http.RequestMethod.GET);
      const page = JSON.parse(raw) as DiscussionPage;
      if (!Array.isArray(page.items)) { throw new Error('讨论格式错误'); }
      if (!this.active || !this.foreground) { this.clearDiscussionCache(); return; }
      this.threads = page.items;
      if (this.threadId && !page.items.some((t: DiscussionItem) => t.id === this.threadId)) {
        this.threadId = ''; this.messages = []; this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
      }
      this.candidates = [];
      const candidates = await this.request('/v1/app/parent/discussion-candidates', http.RequestMethod.GET);
      if (this.active && this.foreground) { this.candidates = (JSON.parse(candidates) as DiscussionPage).items; }
    } catch (e) { this.clearDiscussionCache(); throw new Error('讨论授权已变化或网络不可用'); }
  }

  async revokeQuestion(id: string): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/parent/enrollments/' + encodeURIComponent(id) + '/revoke-question', http.RequestMethod.POST);
      this.clearDiscussionCache(); this.clearSharing(); this.revokeQuestionId = '';
      try { await this.refresh(); this.message = '已撤回提问授权，任务授权保留'; }
      catch (e) { this.message = '已撤回，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '撤回失败'; }
    finally { this.busy = false; }
  }

  clearSharing(): void {
    this.sharingEnrollment = ''; this.sharingChild = ''; this.sharingItems = []; this.sharingConfirm = '';
  }

  sharingLabel(purpose: string): string {
    if (purpose === 'question_text') { return '向本班教师分享提问文字'; }
    if (purpose === 'class_board') { return '允许匿名共读展示'; }
    if (purpose === 'memory_replay') { return '允许共读内容回放'; }
    return '未知用途';
  }

  async loadSharing(id: string): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child) { return; }
    if (this.sharingEnrollment === id) { this.clearSharing(); return; }
    this.clearSharing(); this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/parent/enrollments/' + encodeURIComponent(id) + '/sharing-permissions', http.RequestMethod.GET);
      const page = JSON.parse(raw) as SharingPage;
      if (!Array.isArray(page.items) || page.items.length !== 3) { throw new Error('许可格式错误'); }
      if (this.active && this.foreground && this.data.children[this.selected]?.id === child.id) {
        this.sharingEnrollment = id; this.sharingChild = child.id; this.sharingItems = page.items;
      }
    } catch (e) { this.clearSharing(); this.message = '加载分享许可失败'; }
    finally { this.busy = false; }
  }

  async updateSharing(item: SharingItem): Promise<void> {
    const id = this.sharingEnrollment; const child = this.data.children[this.selected];
    if (this.busy || !id || !child || child.id !== this.sharingChild) { return; }
    const body = new SharingBody(); body.enabled = !item.grantId; body.expectedGrantId = item.grantId;
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/parent/enrollments/' + encodeURIComponent(id) + '/sharing-permissions/' +
        encodeURIComponent(item.purpose), http.RequestMethod.PUT, JSON.stringify(body));
      const page = JSON.parse(raw) as SharingPage;
      if (!Array.isArray(page.items)) { throw new Error('许可格式错误'); }
      this.clearDiscussionCache(); this.sharingItems = page.items; this.sharingConfirm = '';
      try { await this.refresh(); this.message = body.enabled ? '已单独授权' : '已撤回该用途许可'; }
      catch (e) { this.message = '许可已更新，请刷新'; }
    } catch (e) { this.clearSharing(); this.clearDiscussionCache(); this.message = '许可更新未确认，请重新加载'; }
    finally { this.busy = false; }
  }

  async loadQuestions(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; this.questionItems = []; this.draftId = '';
    try {
      const raw = await this.request('/v1/app/parent/questions', http.RequestMethod.GET);
      const page = JSON.parse(raw) as QuestionPage;
      if (!Array.isArray(page.items)) { throw new Error('工单格式错误'); }
      if (this.active) { this.questionItems = page.items; }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载工单失败'; }
    finally { this.busy = false; }
  }

  async loadDiscussions(source: string = ''): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = ''; this.sourceFilter = source;
    this.candidates = []; this.threads = []; this.messages = [];
    this.threadId = ''; this.candidateKey = ''; this.discussionText = '';
    this.messageKey = ''; this.messageBody = ''; this.moreMessages = false;
    try {
      const candidates = await this.request('/v1/app/parent/discussion-candidates', http.RequestMethod.GET);
      const threads = await this.request('/v1/app/parent/discussions', http.RequestMethod.GET);
      if (this.active && this.foreground) {
        this.candidates = (JSON.parse(candidates) as DiscussionPage).items;
        this.threads = (JSON.parse(threads) as DiscussionPage).items;
      }
    } catch (e) { this.message = e instanceof Error ? e.message : '加载讨论失败'; }
    finally { this.busy = false; }
  }

  async openDiscussion(item: DiscussionItem): Promise<void> {
    if (this.busy) { return; }
    this.busy = true; this.message = '';
    const body = new OpenDiscussionBody();
    body.kind = item.kind; body.sourceId = item.source_id; body.teacherId = item.teacher_id;
    try {
      const raw = await this.request('/v1/app/parent/discussions', http.RequestMethod.POST, JSON.stringify(body));
      if (!this.active || !this.foreground) { return; }
      const id = (JSON.parse(raw) as OpenDiscussionResult).id;
      if (!id) { throw new Error('讨论响应格式错误'); }
      this.threadId = id; this.candidateKey = ''; this.messages = [];
      await this.fetchMessages(false);
    } catch (e) { this.threadId = ''; this.messages = []; this.message = e instanceof Error ? e.message : '打开讨论失败'; }
    finally { this.busy = false; }
  }

  async fetchMessages(append: boolean): Promise<void> {
    const id = this.threadId;
    if (!id) { return; }
    const after = append && this.messages.length ? this.messages[this.messages.length - 1].sequence : 0;
    const path = '/v1/app/parent/discussions/' + encodeURIComponent(id);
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
      await this.request('/v1/app/parent/discussions/' + encodeURIComponent(this.threadId) + '/messages',
        http.RequestMethod.POST, JSON.stringify(body));
      this.discussionText = ''; this.messageKey = ''; this.messageBody = '';
      await this.fetchMessages(false);
    } catch (e) { this.message = e instanceof Error ? e.message : '发送失败，可重试'; }
    finally { this.busy = false; }
  }

  @Builder
  Discussions() {
    Column({ space: 10 }) {
      this.Title('家校文字讨论')
      Button('刷新讨论列表').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadDiscussions(); })
      if (this.threadId) {
        Button('返回讨论列表').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadDiscussions(); })
        ForEach(this.messages, (m: DiscussionMessage) => {
          Text((m.mine ? '我' : '教师') + ' · ' + m.body).fontColor(INK).width('100%')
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
        TextInput({ text: this.discussionText, placeholder: '输入文字留言' }).enabled(!this.busy)
          .onChange((v: string) => { this.discussionText = v; })
        Button('发送留言').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.sendDiscussion(); })
      } else {
        ForEach(this.threads, (t: DiscussionItem) => {
          Button(t.nickname + ' · ' + t.class_name + ' · ' + (t.kind === 'task' ? '任务' : '问题') +
            ' · 未读 ' + t.unread).backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.selectDiscussion(t.id); })
        }, (t: DiscussionItem) => t.id + ':' + t.unread.toString())
        this.Title('从事项联系教师')
        ForEach(this.candidates.filter((c: DiscussionItem) => !this.sourceFilter || c.source_id === this.sourceFilter),
          (c: DiscussionItem) => {
          Column({ space: 6 }) {
            Text(c.nickname + ' · ' + c.class_name + ' · ' + c.title).fontColor(INK)
            Text(c.kind === 'task' ? '个人任务' : '问题：' + c.question).fontColor(MUTED)
            if (this.candidateKey === c.kind + ':' + c.source_id + ':' + c.teacher_id) {
              Text('接收教师账号 ' + c.teacher_id + ' · 孩子 ' + c.nickname).fontColor(ACCENT)
              Button('确认打开讨论').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                .onClick(() => { this.openDiscussion(c); })
              Button('取消').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.candidateKey = ''; })
            } else {
              Button('联系教师').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.candidateKey = c.kind + ':' + c.source_id + ':' + c.teacher_id; })
            }
          }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(16)
        }, (c: DiscussionItem) => c.kind + ':' + c.source_id + ':' + c.teacher_id + ':' +
          (this.candidateKey === c.kind + ':' + c.source_id + ':' + c.teacher_id).toString())
        if (this.sourceFilter) { Text('仅显示当前问题的授权联系人').fontColor(MUTED) }
      }
    }.width('100%')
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
      await this.request('/v1/app/parent/questions/' + encodeURIComponent(item.id) + '/drafts',
        http.RequestMethod.POST, JSON.stringify(body));
      this.draftId = ''; this.draftAnswer = ''; this.draftQuote = '';
      this.questionItems = [];
      const raw = await this.request('/v1/app/parent/questions', http.RequestMethod.GET);
      this.questionItems = (JSON.parse(raw) as QuestionPage).items;
      this.message = '补答已提交审核，审核前不会播放';
    } catch (e) { this.message = e instanceof Error ? e.message : '提交失败'; }
    finally { this.busy = false; }
  }

  @Builder
  QuestionInbox() {
    Column({ space: 10 }) {
      this.Title('孩子的待答问题')
      Button('刷新工单').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadQuestions(); })
      if (this.questionItems.length === 0) { Text('暂无获准查看的工单').fontColor(MUTED) }
      ForEach(this.questionItems, (item: QuestionItem) => {
        Column({ space: 8 }) {
          Text(item.nickname + ' · ' + item.title + ' 第 ' + item.page + ' 页').fontColor(INK)
          Text(item.question).fontSize(17).fontColor(ACCENT)
          Button('就此问题联系教师').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.tab = 4; this.loadDiscussions(item.id); })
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
  async createFamily(): Promise<void> {
    if (this.busy) { return; }
    if (!this.familyLabel.trim() || !this.childNickname.trim() ||
      this.familyLabel.length > 200 || this.childNickname.length > 100) {
      this.message = '请填写家庭名称和孩子昵称'; return;
    }
    if (!this.familyRequestKey) {
      this.familyRequestKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    }
    const body = new FamilyBody();
    body.family_label = this.familyLabel.trim(); body.child_nickname = this.childNickname.trim();
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/families', http.RequestMethod.POST, JSON.stringify(body), this.familyRequestKey);
      this.familyRequestKey = ''; this.familyLabel = ''; this.childNickname = '';
      try { await this.refresh(); this.message = '家庭和孩子档案已创建'; }
      catch (e) { this.message = '家庭已创建，请刷新看板'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '创建失败，可重试'; }
    finally { this.busy = false; }
  }

  async claimDevice(): Promise<void> {
    const family = this.data.families[this.familyIndex];
    if (this.busy || !family) { return; }
    if (!this.deviceId.trim() || !/^\d{8}$/.test(this.pairingCode.trim())) {
      this.message = '请输入设备编号和八位配对码'; return;
    }
    const body = new ClaimBody();
    body.family_id = family.id; body.device_id = this.deviceId.trim(); body.code = this.pairingCode.trim();
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/pairings/claim', http.RequestMethod.POST, JSON.stringify(body));
      this.pairingCode = '';
      try { await this.refresh(); this.message = '已认领，请在设备本机确认'; }
      catch (e) { this.message = '已认领，请在设备确认后刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '认领失败，请刷新核对'; }
    finally { this.busy = false; }
  }

  async setDeviceChild(binding: string, child: string, enabled: boolean): Promise<void> {
    if (this.busy || !binding || !child) { return; }
    const body = new ProfileBody(); body.enabled = enabled;
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/bindings/' + encodeURIComponent(binding) + '/profiles/' +
        encodeURIComponent(child), http.RequestMethod.PUT, JSON.stringify(body));
      try { await this.refresh(); this.message = enabled ? '已启用孩子档案' : '已停用孩子档案'; }
      catch (e) { this.message = '档案已更新，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '更新档案失败'; }
    finally { this.busy = false; }
  }

  clearInvitation(): void {
    this.recipientId = ''; this.inviteChildren = []; this.inviteCode = '';
    this.acceptCode = ''; this.inviteConfirm = false; this.revokeCompanionKey = '';
  }

  async revokeCompanion(child: string, member: string): Promise<void> {
    const family = this.data.families[this.familyIndex];
    if (this.busy || !family || this.revokeCompanionKey !== child + ':' + member) { return; }
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/families/' + encodeURIComponent(family.id) + '/children/' +
        encodeURIComponent(child) + '/companions/' + encodeURIComponent(member), http.RequestMethod.DELETE);
      this.revokeCompanionKey = '';
      try { await this.refresh(); this.message = '已撤销该孩子的陪读权限'; }
      catch (e) { this.message = '权限已撤销，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '撤销失败'; }
    finally { this.busy = false; }
  }

  async sendCompanionInvite(): Promise<void> {
    const family = this.data.families[this.familyIndex];
    if (this.busy || !family || !this.inviteConfirm || !this.inviteChildren.length || !this.recipientId.trim()) { return; }
    const body = new InviteBody(); body.recipientId = this.recipientId.trim(); body.childIds = this.inviteChildren;
    this.busy = true; this.message = ''; this.inviteCode = '';
    try {
      const raw = await this.request('/v1/families/' + encodeURIComponent(family.id) + '/companion-invitations',
        http.RequestMethod.POST, JSON.stringify(body));
      const result = JSON.parse(raw) as InviteResult;
      if (this.active && this.foreground) { this.inviteCode = result.code; }
      this.inviteConfirm = false; this.message = '邀请已生成，24 小时内仅指定账号可使用';
    } catch (e) { this.message = e instanceof Error ? e.message : '邀请失败'; }
    finally { this.busy = false; }
  }

  async acceptCompanionInvite(): Promise<void> {
    if (this.busy || !/^[A-Za-z0-9_-]{24}$/.test(this.acceptCode.trim())) { this.message = '请输入完整邀请代码'; return; }
    const body = new AcceptBody(); body.code = this.acceptCode.trim();
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/families/companion-invitations/accept', http.RequestMethod.POST, JSON.stringify(body));
      this.acceptCode = '';
      try { await this.refresh(); this.message = '已接受邀请'; }
      catch (e) { this.message = '已接受邀请，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '接受邀请失败'; }
    finally { this.busy = false; }
  }

  async createChildProfile(): Promise<void> {
    const family = this.data.families[this.familyIndex];
    if (this.busy || !family) { return; }
    if (!this.newChildName.trim() || this.newChildName.length > 100) {
      this.message = '请输入孩子昵称'; return;
    }
    if (!this.childRequestKey) {
      this.childRequestKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    }
    const body = new ChildBody(); body.child_nickname = this.newChildName.trim();
    this.busy = true; this.message = '';
    try {
      const raw = await this.request('/v1/families/' + encodeURIComponent(family.id) + '/children',
        http.RequestMethod.POST, JSON.stringify(body), this.childRequestKey);
      const child = JSON.parse(raw) as ChildResult;
      this.newChildName = ''; this.childRequestKey = '';
      this.timelineExtra = []; this.timelineCursor = ''; this.timelineLoaded = false;
      this.joinCode = ''; this.joinQuestion = false; this.joinBoard = false; this.joinMemory = false; this.leaveId = '';
      try {
        await this.refresh();
        const index = this.data.children.findIndex((c: Child) => c.id === child.child_id);
        if (index >= 0) { this.selected = index; }
        this.message = '孩子档案已创建';
      } catch (e) { this.message = '档案已创建，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '创建失败，可重试'; }
    finally { this.busy = false; }
  }

  async joinClass(): Promise<void> {
    const child = this.data.children[this.selected];
    if (this.busy || !child) { return; }
    if (!/^[A-Z2-9]{8}$/.test(this.joinCode.trim())) { this.message = '请输入八位班码'; return; }
    const body = new EnrollmentBody();
    body.childId = child.id; body.code = this.joinCode.trim();
    body.purposes = ['task_feedback'];
    if (this.joinQuestion) { body.purposes.push('question_text'); }
    if (this.joinBoard) { body.purposes.push('class_board'); }
    if (this.joinMemory) { body.purposes.push('memory_replay'); }
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/parent/enrollments', http.RequestMethod.POST, JSON.stringify(body));
      this.joinCode = ''; this.joinQuestion = false; this.joinBoard = false; this.joinMemory = false;
      try { await this.refresh(); this.message = '申请已提交，等待班主任审批'; }
      catch (e) { this.message = '申请已提交，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '申请失败'; }
    finally { this.busy = false; }
  }

  async leaveClass(id: string): Promise<void> {
    if (this.busy || !id) { return; }
    this.busy = true; this.message = '';
    try {
      await this.request('/v1/parent/enrollments/' + encodeURIComponent(id) + '/leave', http.RequestMethod.POST);
      this.leaveId = '';
      try { await this.refresh(); this.message = '已退出班级'; }
      catch (e) { this.message = '已退出，请刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '退出失败'; }
    finally { this.busy = false; }
  }

  async logout(): Promise<void> {
    if (this.busy) { return; }
    this.busy = true;
    try { await this.request('/v1/auth/' + this.role + '/logout', http.RequestMethod.POST); this.message = '已退出'; }
    catch (e) { this.message = '本机已退出，服务端注销未确认'; }
    finally {
      try { await clearSession(this.role); } catch (e) { this.message = '本机安全存储清理失败，请检查系统存储'; }
      this.clearDiscussionCache(); this.questionItems = []; this.draftId = ''; this.revokeQuestionId = '';
      this.clearSharing();
      this.clearCategory(); this.categoryWeek = ''; this.clearWeekly(); this.weeklyWeek = ''; this.weeklyFilter = 'all';
      this.clearHistory();
      this.clearAssistant(); this.clearPractice();
      this.clearRecommendations();
      this.token = ''; this.password = ''; this.signedIn = false; this.data = new Dashboard();
      this.selected = 0; this.tab = 0; this.confirm = false; this.requestKey = ''; this.busy = false;
      this.editPlanId = ''; this.cancelPlanId = '';
      this.familyRequestKey = ''; this.familyLabel = ''; this.childNickname = '';
      this.deviceId = ''; this.pairingCode = ''; this.familyIndex = 0;
      this.newChildName = ''; this.childRequestKey = '';
      this.clearInvitation();
    }
  }
  prepare(): void {
    if (!this.data.packs[this.packIndex]) { this.message = '请选择已发布的绘本'; return; }
    if (this.role === 'parent' && !this.data.children[this.selected]) { return; }
    if (this.role === 'teacher' && !this.data.classes[this.selected]) { return; }
    this.requestKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    if (this.role === 'parent') {
      this.planStart = localPlanDate(new Date());
      this.planEnd = this.planStart;
    }
    this.confirm = true;
  }
  async submit(): Promise<void> {
    if (this.busy || !this.confirm) { return; }
    if (this.role === 'parent' && !validPlanRange(this.planStart, this.planEnd)) {
      this.message = '请输入有效日期，结束日期不能早于开始日期'; return;
    }
    if (!this.requestKey) {
      this.requestKey = Date.now().toString() + '-' + Math.floor(Math.random() * 1000000).toString();
    }
    this.busy = true; this.message = '';
    const pack = this.data.packs[this.packIndex];
    try {
      if (this.role === 'teacher') {
        const body = new PublishBody();
        body.classId = this.data.classes[this.selected].id; body.packId = pack.id; body.requestKey = this.requestKey;
        await this.request('/v1/teacher/tasks', http.RequestMethod.POST, JSON.stringify(body));
      } else {
        const body = buildPlanBody(pack.id, pack.segmentIds, this.planStart, this.planEnd);
        await this.request('/v1/children/' + this.data.children[this.selected].id + '/family-plans',
          http.RequestMethod.POST, JSON.stringify(body), this.requestKey);
      }
      this.confirm = false; this.requestKey = '';
      this.tab = 0;
      const success = this.role === 'teacher' ? '任务已发布' : '家庭计划已创建';
      try { await this.refresh(); this.message = success; }
      catch (e) { this.message = success + '，看板刷新失败，请稍后刷新'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '操作失败，可重试同一请求'; }
    finally { this.busy = false; }
  }
  packTitle(id: string): string {
    const pack = this.data.packs.find((p: Pack) => p.id === id);
    return pack ? pack.title : id;
  }
  narratorBookIds(): string[] { return this.data.packs.map((p: Pack) => p.id); }
  narratorBookTitles(): string[] { return this.data.packs.map((p: Pack) => p.title); }

  planStatus(status: string): string {
    if (status === 'completed') { return '已完成'; }
    if (status === 'reading') { return '阅读中'; }
    return '未开始';
  }

  editPlan(plan: Plan): void {
    this.cancelPlanId = ''; this.editPlanId = plan.id; this.editRevision = plan.revision;
    this.editPackId = plan.packId; this.editSegments = plan.segmentIds.slice();
    this.editStart = plan.startDate; this.editEnd = plan.endDate;
  }

  async savePlan(): Promise<void> {
    if (this.busy || !this.editPlanId) { return; }
    if (!validPlanRange(this.editStart, this.editEnd)) {
      this.message = '请输入有效日期，结束日期不能早于开始日期'; return;
    }
    this.busy = true; this.message = '';
    const body = new RevisionBody();
    body.expected_revision = this.editRevision; body.pack_id = this.editPackId;
    body.segment_ids = this.editSegments.slice(); body.start_date = this.editStart; body.end_date = this.editEnd;
    try {
      await this.request('/v1/family-plans/' + this.editPlanId, http.RequestMethod.PATCH, JSON.stringify(body));
      this.editPlanId = '';
      try { await this.refresh(); this.message = '家庭计划已更新'; }
      catch (e) { this.message = '计划已更新，请刷新看板'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '更新失败，请刷新后重试'; }
    finally { this.busy = false; }
  }
  async cancelPlan(plan: Plan): Promise<void> {
    if (this.busy || this.cancelPlanId !== plan.id) { return; }
    this.busy = true; this.message = '';
    const body = new CancelBody();
    body.expected_revision = plan.revision;
    try {
      await this.request('/v1/family-plans/' + plan.id, http.RequestMethod.DELETE, JSON.stringify(body));
      this.cancelPlanId = '';
      try { await this.refresh(); this.message = '家庭计划已取消'; }
      catch (e) { this.message = '计划已取消，请手动刷新看板'; }
    } catch (e) { this.message = e instanceof Error ? e.message : '取消失败，请刷新后重试'; }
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
  DevicePairing() {
    Column({ space: 10 }) {
      this.Title('家庭设备')
      Text('我的账号编号').fontSize(13).fontColor(MUTED)
      Text(this.data.accountId).fontSize(14).fontColor(INK).copyOption(CopyOptions.LocalDevice)
      TextInput({ text: this.acceptCode, placeholder: '输入陪读邀请代码' }).enabled(!this.busy)
        .onChange((v: string) => { this.acceptCode = v.trim(); })
      Button('接受陪读邀请').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.acceptCompanionInvite(); })
      if (this.data.families.length === 0) { Text('请先创建家庭，或使用家庭管理员账号') }
      ForEach(this.data.families, (f: Family, i: number) => {
        Button((i === this.familyIndex ? '✓ ' : '') + f.label).width('100%')
          .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => {
            if (this.familyIndex !== i) { this.newChildName = ''; this.childRequestKey = ''; }
            if (this.familyIndex !== i) { this.clearInvitation(); this.clearTag(); }
            this.familyIndex = i; this.pairingCode = '';
          })
      }, (f: Family, i: number) => f.id + ':' + (i === this.familyIndex).toString())
      if (this.data.families[this.familyIndex]) {
        this.BookTagBinding()
        Text('邀请陪读成员').fontSize(16).fontWeight(FontWeight.Bold)
        Text('仅授权所选孩子，代码限指定账号使用一次。').fontSize(13).fontColor(MUTED)
        TextInput({ text: this.recipientId, placeholder: '对方家长账号编号' }).enabled(!this.busy)
          .onChange((v: string) => { this.recipientId = v.trim(); this.inviteConfirm = false; this.inviteCode = ''; })
        ForEach(this.data.families[this.familyIndex].children, (c: Child) => {
          Button((this.inviteChildren.indexOf(c.id) >= 0 ? '✓ ' : '○ ') + c.nickname).width('100%')
            .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => {
              this.inviteChildren = this.inviteChildren.indexOf(c.id) >= 0
                ? this.inviteChildren.filter((id: string) => id !== c.id) : [...this.inviteChildren, c.id];
              this.inviteConfirm = false; this.inviteCode = '';
            })
        }, (c: Child) => c.id + ':' + (this.inviteChildren.indexOf(c.id) >= 0).toString())
        if (!this.inviteConfirm) {
          Button('核对邀请').enabled(!this.busy && !!this.recipientId && this.inviteChildren.length > 0)
            .onClick(() => { this.inviteConfirm = true; })
        } else {
          Text('确认向账号 ' + this.recipientId + ' 授权所选孩子？').fontColor(INK)
          Button('确认生成邀请').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
            .onClick(() => { this.sendCompanionInvite(); })
          Button('取消').enabled(!this.busy).onClick(() => { this.inviteConfirm = false; })
        }
        if (this.inviteCode) {
          Text('邀请代码，可长按复制').fontColor(MUTED)
          Text(this.inviteCode).fontColor(ACCENT).copyOption(CopyOptions.LocalDevice)
        }
        ForEach(this.data.families[this.familyIndex].children, (c: Child) => {
          ForEach(c.companions || [], (m: Companion) => {
            Text(c.nickname + ' · 陪读账号 ' + m.accountId).fontColor(MUTED).fontSize(13)
            if (this.revokeCompanionKey === c.id + ':' + m.memberId) {
              Button('确认撤销').enabled(!this.busy).onClick(() => { this.revokeCompanion(c.id, m.memberId); })
              Button('取消').onClick(() => { this.revokeCompanionKey = ''; })
            } else {
              Button('撤销陪读权限').enabled(!this.busy)
                .onClick(() => { this.revokeCompanionKey = c.id + ':' + m.memberId; })
            }
          }, (m: Companion) => m.memberId + ':' + this.revokeCompanionKey)
        }, (c: Child) => c.id + ':' + (c.companions || []).length.toString())
        Text('添加孩子').fontSize(16).fontWeight(FontWeight.Bold)
        TextInput({ text: this.newChildName, placeholder: '孩子昵称' }).enabled(!this.busy)
          .onChange((v: string) => { if (v !== this.newChildName) { this.newChildName = v; this.childRequestKey = ''; } })
        Button('创建孩子档案').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.createChildProfile(); })
        ForEach(this.data.families[this.familyIndex].devices, (d: PairedDevice) => {
          Column({ space: 6 }) {
            Text(d.deviceId + (d.status === 'bound' ? ' · 已绑定' : ' · 等待设备本机按键确认'))
            if (d.status === 'bound') {
              ForEach(this.data.families[this.familyIndex].children, (c: Child) => {
                Button((d.enabledChildIds.indexOf(c.id) >= 0 ? '停用 ' : '启用 ') + c.nickname)
                  .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                  .onClick(() => { this.setDeviceChild(d.bindingId, c.id, d.enabledChildIds.indexOf(c.id) < 0); })
              }, (c: Child) => c.id + ':' + (d.enabledChildIds.indexOf(c.id) >= 0).toString())
            }
          }.width('100%').padding(8).backgroundColor(TINT).borderRadius(10)
        }, (d: PairedDevice) => d.challengeId + ':' + d.status + ':' + d.enabledChildIds.join(','))
        TextInput({ text: this.deviceId, placeholder: '设备编号' }).enabled(!this.busy)
          .onChange((v: string) => { this.deviceId = v.trim(); })
        TextInput({ text: this.pairingCode, placeholder: '八位配对码' }).enabled(!this.busy)
          .onChange((v: string) => { this.pairingCode = v.trim(); })
        Button('认领设备').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.claimDevice(); })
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
            .enabled(!this.busy).onClick(() => {
              this.selected = i; this.confirm = false; this.cancelPlanId = ''; this.editPlanId = '';
              this.clearSharing();
              this.clearHistory();
              this.timelineExtra = []; this.timelineLoaded = false; this.timelineCursor = c.timelineNext || '';
              this.joinCode = ''; this.joinQuestion = false; this.joinBoard = false; this.joinMemory = false; this.leaveId = '';
              this.clearCategory();
              if (this.tab === 5) { this.loadCategory(this.categoryWeek || this.data.weekStart); }
              this.clearWeekly(); this.weeklyFilter = 'all';
              if (this.tab === 6) { this.loadWeekly(this.weeklyWeek || this.data.weekStart); }
              this.clearAssistant(); this.clearPractice();
              if (this.tab === 12) { this.loadPracticeReports(); }
              if (this.tab === 13) { this.loadFamilyVoice(); }
              if (this.tab === 14) { this.loadDailyLimit(); }
              if (this.tab === 7) { this.assistantList(); }
              if (this.tab === 9) { this.loadFamilyReading(); }
              this.clearRecommendations();
              if (this.tab === 8) { this.loadRecommendations(); }
            })
        }, (c: Child, i: number) => c.id + ':' + (i === this.selected).toString())
        if (this.data.children.length === 0) {
          Text('创建家庭和首个孩子档案').fontSize(16).fontWeight(FontWeight.Bold)
          TextInput({ text: this.familyLabel, placeholder: '家庭名称' }).enabled(!this.busy)
            .onChange((v: string) => { if (v !== this.familyLabel) { this.familyLabel = v; this.familyRequestKey = ''; } })
          TextInput({ text: this.childNickname, placeholder: '孩子昵称' }).enabled(!this.busy)
            .onChange((v: string) => { if (v !== this.childNickname) { this.childNickname = v; this.familyRequestKey = ''; } })
          Button('创建家庭').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
            .onClick(() => { this.createFamily(); })
        }
      } else {
        ForEach(this.data.classes, (c: Classroom, i: number) => {
          Button(c.name).width('100%').backgroundColor(i === this.selected ? TINT : '#F3F6FA').fontColor(i === this.selected ? ACCENT : MUTED).border({ width: 1, color: i === this.selected ? '#76DA84' : '#F3F6FA' })
            .enabled(!this.busy).onClick(() => { this.selected = i; this.confirm = false; })
        }, (c: Classroom, i: number) => c.id + ':' + (i === this.selected).toString())
        if (this.data.classes.length === 0) { Text('暂无任教班级') }
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  @Builder
  DailyLimitView() {
    Column({ space: 10 }) {
      this.Title('每日阅读提醒')
      Text('仅统计有效阅读时间。达到上限时设备可提示休息，仍可继续阅读。').fontColor(MUTED)
      Text(this.dailyLimit.day ? this.dailyLimit.day + ' · 已阅读 ' +
        Math.floor(this.dailyLimit.effectiveMs / 60000).toString() + ' 分钟' : '暂无时长数据').fontColor(INK)
      Text('每日上限（分钟）').fontColor(INK)
      TextInput({ text: this.dailyMinutes, placeholder: '输入 1 至 1440' }).type(InputType.Number)
        .enabled(!this.busy).onChange((value: string) => { this.dailyMinutes = value; this.dailyEditing = true; })
      Text('时区').fontColor(INK)
      TextInput({ text: this.dailyZone, placeholder: '例如 Asia/Shanghai' }).enabled(!this.busy)
        .onChange((value: string) => { this.dailyZone = value; this.dailyEditing = true; })
      Button('保存每日上限').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
        .onClick(() => { this.saveDailyLimit(false); })
      Button('关闭每日提醒').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.saveDailyLimit(true); })
      Button('重新加载设置').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadDailyLimit(); })
      Text('连续未读提醒').fontSize(18).fontWeight(FontWeight.Bold).fontColor(INK)
      Text('已确认连续未读 ' + this.unreadReading.consecutiveDays.toString() + ' 天，离线未知日期不计入。').fontColor(MUTED)
      Row({ space: 8 }) {
        Button('3 天').enabled(!this.busy).onClick(() => { this.unreadThreshold = '3'; this.unreadEditing = true; })
        Button('7 天').enabled(!this.busy).onClick(() => { this.unreadThreshold = '7'; this.unreadEditing = true; })
        Button('14 天').enabled(!this.busy).onClick(() => { this.unreadThreshold = '14'; this.unreadEditing = true; })
      }
      TextInput({ text: this.unreadThreshold, placeholder: '输入 1 至 30 天' }).type(InputType.Number)
        .enabled(!this.busy).onChange((value: string) => { this.unreadThreshold = value; this.unreadEditing = true; })
      Button('保存未读提醒阈值').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.saveUnreadReading(); })
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  FamilyVoiceView() {
    Column({ space: 10 }) {
      this.Title('家庭语音分享')
      Button('刷新家庭语音').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadFamilyVoice(); })
      if (this.data.children[this.selected]) {
        Button('当前档案 · ' + this.data.children[this.selected].nickname).enabled(!this.busy)
          .backgroundColor(this.familyVoiceChild === this.data.children[this.selected].id ? TINT : '#F3F6FA')
          .fontColor(ACCENT).onClick(() => { this.selectVoiceChild(this.data.children[this.selected].id); })
      }
      ForEach(this.familyVoiceChildren, (child: VoiceChild) => {
        if (child.id !== this.data.children[this.selected]?.id) {
          Button('获准档案 · ' + child.nickname).enabled(!this.busy)
            .backgroundColor(this.familyVoiceChild === child.id ? TINT : '#F3F6FA').fontColor(ACCENT)
            .onClick(() => { this.selectVoiceChild(child.id); });
        }
      }, (child: VoiceChild) => child.id + ':' + (this.familyVoiceChild === child.id).toString())
      Text('仅显示当前账号获准接收的语音。阅读感受与问题分别授权。').fontColor(MUTED)
      if (this.familyVoiceShares.length === 0) { Text('暂无获准的家庭语音').fontColor(MUTED) }
      ForEach(this.familyVoiceShares, (item: FamilyVoiceShare) => {
        Column({ space: 8 }) {
          Text(item.purpose === 'family_voice' ? '阅读感受' : '阅读问题').fontWeight(FontWeight.Bold).fontColor(INK)
          Text(item.createdAt).fontColor(MUTED)
          Button('播放家庭语音').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
            .onClick(() => { this.playFamilyVoice(item); })
        }.width('100%').padding(12).backgroundColor('#F3F6FA').borderRadius(16)
      }, (item: FamilyVoiceShare) => item.id)
      if (this.familyVoiceManage) {
        this.Title('接收许可')
        ForEach(this.familyVoiceGrants, (item: FamilyVoiceGrant) => {
          Column({ space: 8 }) {
            Text((item.role === 'guardian' ? '监护人' : '陪伴成员') + ' · ' +
              item.accountId + ' · ' + (item.purpose === 'family_voice' ? '阅读感受' : '阅读问题'))
              .fontColor(INK)
            Button(item.grantId ? '撤回此项许可' : '单独允许接收').backgroundColor(TINT).fontColor(ACCENT)
              .enabled(!this.busy).onClick(() => { this.setFamilyVoiceGrant(item); })
          }.width('100%').padding(10).backgroundColor('#F3F6FA').borderRadius(12)
        }, (item: FamilyVoiceGrant) => item.memberId + ':' + item.purpose + ':' + (item.grantId || ''))
      }
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  PracticeReportsView() {
    Column({ space: 10 }) {
      this.Title('朗读摘要与语音鼓励')
      Button('刷新朗读摘要').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.voiceTarget)
        .onClick(() => { this.loadPracticeReports(); })
      if (this.practiceReports.length === 0) { Text('暂无获准的朗读摘要').fontColor(MUTED) }
      ForEach(this.practiceReports, (item: PracticeReport) => {
        Column({ space: 8 }) {
          Text(this.packTitle(item.packId) + ' · 第 ' + item.page + ' 页').fontSize(17).fontColor(INK)
            .fontWeight(FontWeight.Bold)
          Text('完成度 ' + Math.round(item.summary.completion * 100) + '% · 重读 ' + item.summary.repeatCount +
            ' 次 · 停顿 ' + item.summary.pauseCount + ' 次').fontColor(MUTED)
          Text('文字速率 ' + (item.summary.charactersPerMinute === null ? '暂无' :
            Math.round(item.summary.charactersPerMinute).toString() + ' 字/分') +
            ' · 关键词 ' + (item.summary.coveredKeywords.join('、') || '暂无')).fontColor(MUTED)
          Text('低置信范围 ' + item.summary.uncertainRanges.length + ' 处').fontColor(MUTED)
          if (!item.consentId) {
            Button('单独允许采集本页段 10 秒录音').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.clipConsent(item, false); })
          } else {
            if (item.audioReady) {
              Button('播放获准片段').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.playChildClip(item); })
            } else { Text('已授权，等待设备采集').fontColor(MUTED) }
            Button('撤回片段授权').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.clipConsent(item, true); })
          }
          if (!this.voiceTarget) {
            Button('录制语音鼓励').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
              .onClick(() => { this.recordVoice(item); })
          } else if (this.voiceTarget === this.practiceReportKey(item)) {
            if (this.voiceRecording) {
              Button('结束录音').backgroundColor(ACCENT).fontColor(Color.White).onClick(() => { this.practiceAudio.stop(); })
            } else if (this.voiceReady) {
              Button('试听录音').enabled(!this.busy).onClick(() => { this.previewVoice(); })
              Button('确认发送语音').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                .onClick(() => { this.sendVoice(item); })
            }
            Button('取消录音').enabled(!this.busy).onClick(() => { this.discardVoice(); })
          }
          ForEach(item.replies, (r: PracticeReply) => {
            Text('待送达 ' + r.pending + ' · 已送达 ' + r.delivered + ' · 已播放 ' + r.played +
              ' · 中断 ' + r.interrupted).fontSize(13).fontColor(MUTED)
            Button('撤回此语音').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.revokeVoice(r.id); })
          }, (r: PracticeReply) => r.id + ':' + r.played + ':' + r.delivered)
        }.width('100%').padding(12).backgroundColor('#F3F6FA').borderRadius(16)
      }, (item: PracticeReport) => this.practiceReportKey(item) + ':' + JSON.stringify(item))
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  TaskPracticeView() {
    Column({ space: 10 }) {
      this.Title('读给爸爸妈妈听')
      Text('从老师为当前孩子指定的页段中选择练习内容。').fontSize(13).fontColor(MUTED)
      Button('刷新任务页段').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.loadPractice(); })
      if (this.practices.length === 0) { Text('暂无可选择的任务页段').fontColor(MUTED) }
      ForEach(this.practices, (item: TaskPractice) => {
        Column({ space: 8 }) {
          Text(item.title + ' · ' + (item.activityMode === 'recitation' ? '背诵' : '朗读'))
            .fontSize(16).fontColor(INK).fontWeight(FontWeight.Bold)
          Text('已保存 ' + item.selected.length + ' 段').fontSize(13).fontColor(MUTED)
          if (this.practiceId !== item.assignmentId) {
            Button('选择练习页段').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.openPractice(item); })
          } else {
            ForEach(item.segments, (s: PracticeSegment) => {
              Button((this.practiceSegments.indexOf(s.id) >= 0 ? '✓ ' : '') + '第 ' + s.page + ' 页 · ' + s.text)
                .width('100%').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.togglePractice(item, s.id); })
            }, (s: PracticeSegment) => s.id + ':' + (this.practiceSegments.indexOf(s.id) >= 0).toString())
            Button('保存所选页段').backgroundColor(ACCENT).fontColor(Color.White)
              .enabled(!this.busy && this.practiceSegments.length > 0).onClick(() => { this.savePractice(item); })
            Button('取消选择').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.practiceId = ''; this.practiceSegments = []; })
          }
        }.width('100%').padding(12).backgroundColor('#F3F6FA').borderRadius(16)
      }, (item: TaskPractice) => item.assignmentId + ':' + item.revision.toString())
    }.width('100%').padding(16).backgroundColor(Color.White).borderRadius(22)
  }
  @Builder
  Catalog() {
    Column({ space: 10 }) {
      this.Title('已发布绘本')
      if (this.data.packs.length === 0) { Text('暂无可用绘本') }
      if (this.role === 'parent') {
        Text('导入家庭私有绘本').fontSize(16).fontWeight(FontWeight.Bold).fontColor(INK)
        Text('选择已校对的 StoryPack ZIP，仅供所选家庭使用。').fontSize(13).fontColor(MUTED)
        ForEach(this.data.families, (f: Family) => {
          Button('为「' + f.label + '」选择书包').width('100%').backgroundColor(TINT).fontColor(ACCENT)
            .enabled(!this.busy).onClick(() => { this.pickPrivatePack(f); })
        }, (f: Family) => f.id)
        if (this.privateSelected) {
          Text('请确认你有权在此家庭使用书稿和配音。').fontSize(13).fontColor(MUTED)
          Button('确认使用权并导入私有书库').width('100%').backgroundColor(ACCENT)
            .enabled(!this.busy).onClick(() => { this.importPrivatePack(); })
          Button('取消导入').width('100%').enabled(!this.busy).onClick(() => { this.clearPrivatePack(); })
        }
      }
      ForEach(this.data.packs, (p: Pack, i: number) => {
        Button((i === this.packIndex ? '✓ ' : '') + p.title + (p.familyId ? ' · 家庭私有' : '')).width('100%')
          .backgroundColor(i === this.packIndex ? TINT : '#F3F6FA').fontColor(i === this.packIndex ? ACCENT : MUTED).border({ width: 1, color: i === this.packIndex ? '#76DA84' : '#F3F6FA' })
          .enabled(!this.busy).onClick(() => { this.packIndex = i; this.confirm = false; })
      }, (p: Pack, i: number) => p.id + ':' + (i === this.packIndex).toString())
      if (this.data.packs.length > 0) {
        if (!this.confirm) {
          Button(this.role === 'parent' ? '创建家庭计划' : '发布班级任务').backgroundColor(ACCENT).width('100%')
            .enabled(this.role === 'parent' ? this.data.children.length > 0 : this.data.classes.length > 0)
            .onClick(() => { this.prepare(); })
        } else {
          Text(this.role === 'parent' ? '为所选孩子安排全书阅读计划' : '向所选班级的有效授权成员发布全书任务？')
          if (this.role === 'parent') {
            Text('开始日期（年-月-日）').fontSize(13).fontColor(MUTED).width('100%')
            TextInput({ text: this.planStart, placeholder: 'YYYY-MM-DD' }).enabled(!this.busy)
              .onChange((v: string) => {
                if (v.trim() !== this.planStart) { this.planStart = v.trim(); this.requestKey = ''; }
              })
            Text('结束日期（年-月-日）').fontSize(13).fontColor(MUTED).width('100%')
            TextInput({ text: this.planEnd, placeholder: 'YYYY-MM-DD' }).enabled(!this.busy)
              .onChange((v: string) => {
                if (v.trim() !== this.planEnd) { this.planEnd = v.trim(); this.requestKey = ''; }
              })
          }
          Button('确认提交').borderRadius(22).backgroundColor(ACCENT).fontColor(Color.White).width('100%').enabled(!this.busy).onClick(() => { this.submit(); })
          Button('取消').backgroundColor(TINT).fontColor(ACCENT).width('100%').enabled(!this.busy).onClick(() => { this.confirm = false; })
        }
      }
    }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
  }
  @Builder
  Recommendations() {
    Column({ space: 10 }) {
      this.Title('智能选书计划')
      Text('按孩子的阅读记录推荐已授权绘本。检查草稿后才会建立家庭计划。')
        .fontSize(13).fontColor(MUTED)
      if (!this.suggestionEdit) {
        Text('开始与结束日期，格式 YYYY-MM-DD，最多 30 天').fontSize(13).fontColor(MUTED)
        TextInput({ text: this.recommendationStart, placeholder: '开始日期' }).enabled(!this.busy)
          .onChange((v: string) => { this.recommendationStart = v.trim(); this.suggestionRequest = ''; })
        TextInput({ text: this.recommendationEnd, placeholder: '结束日期' }).enabled(!this.busy)
          .onChange((v: string) => { this.recommendationEnd = v.trim(); this.suggestionRequest = ''; })
        TextInput({ text: this.recommendationDaily, placeholder: '每日分钟数' }).type(InputType.Number).enabled(!this.busy)
          .onChange((v: string) => { this.recommendationDaily = v.trim(); this.suggestionRequest = ''; })
        Button('生成推荐草稿').backgroundColor(ACCENT).fontColor(Color.White)
          .enabled(!this.busy && this.validRecommendation()).onClick(() => { this.generateRecommendations(); })
        ForEach(this.suggestions, (s: Suggestion) => {
          Column({ space: 6 }) {
            Text(this.recommendationTitle(s.packId)).fontSize(17).fontColor(INK)
            Text(s.reason).fontSize(13).fontColor(MUTED)
            Text(s.startDate + ' 至 ' + s.endDate + ' · 每日 ' + s.dailyMinutes + ' 分钟')
              .fontSize(13).fontColor(MUTED)
            if (s.status === 'draft') {
              Button('调整草稿').enabled(!this.busy).onClick(() => { this.editSuggestion(s); })
              if (this.suggestionDiscard === s.id) {
                Button('确认放弃').enabled(!this.busy).onClick(() => { this.discardSuggestion(s); })
                Button('保留草稿').onClick(() => { this.suggestionDiscard = ''; })
              } else {
                Button('放弃草稿').enabled(!this.busy).onClick(() => { this.suggestionDiscard = s.id; })
              }
            } else {
              Text(s.status === 'confirmed' ? '已建立家庭计划' : '已放弃').fontColor(ACCENT)
            }
          }.padding(12).width('100%').backgroundColor(Color.White).borderRadius(12)
        }, (s: Suggestion) => s.id + ':' + s.status)
      } else {
        ForEach(this.suggestions.filter((s: Suggestion) => s.id === this.suggestionEdit), (s: Suggestion) => {
          Text(this.recommendationTitle(s.packId)).fontSize(17).fontColor(INK)
          TextInput({ text: this.recommendationStart, placeholder: '开始日期' }).enabled(!this.busy)
            .onChange((v: string) => { this.recommendationStart = v.trim(); this.suggestionConfirm = false; })
          TextInput({ text: this.recommendationEnd, placeholder: '结束日期' }).enabled(!this.busy)
            .onChange((v: string) => { this.recommendationEnd = v.trim(); this.suggestionConfirm = false; })
          TextInput({ text: this.recommendationDaily, placeholder: '每日分钟数' }).type(InputType.Number).enabled(!this.busy)
            .onChange((v: string) => { this.recommendationDaily = v.trim(); this.suggestionConfirm = false; })
          ForEach(s.segmentIds, (id: string, index: number) => {
            Button((this.suggestionSegments.indexOf(id) >= 0 ? '✓ ' : '') + '第 ' + (index + 1) + ' 段')
              .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.toggleSuggestionSegment(s, id); })
          }, (id: string) => id + ':' + (this.suggestionSegments.indexOf(id) >= 0).toString())
          if (this.suggestionConfirm) {
            Text('确认后将为当前孩子建立家庭计划。').fontColor(MUTED)
            Button('确认建立计划').enabled(!this.busy).onClick(() => { this.confirmSuggestion(s); })
          } else {
            Button('预览并确认').enabled(!this.busy && this.validRecommendation() && this.suggestionSegments.length > 0)
              .onClick(() => { this.suggestionConfirm = true; })
          }
        }, (s: Suggestion) => s.id)
        Button('返回草稿').enabled(!this.busy).onClick(() => {
          this.suggestionEdit = ''; this.suggestionConfirm = false; this.suggestionRequest = '';
        })
      }
    }.width('100%').padding(12)
  }
  @Builder
  FamilyReadingView() {
    Column({ space: 12 }) {
      this.Title('亲子共读')
      if (this.message) { Text(this.message).fontColor('#865017').width('100%') }
      Text('家长提问，记录口答要点或文字作答。反馈单独保存。').fontSize(13).fontColor(MUTED)
      if (!this.familyReading.id) {
        Text('选择绘本和片段范围').fontWeight(FontWeight.Bold).fontColor(INK)
        ForEach(this.data.packs, (p: Pack) => {
          Button((this.familyPack === p.id ? '✓ ' : '') + p.title).width('100%')
            .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => {
              this.familyPack = p.id; this.familyStart = '1';
              this.familyEnd = Math.min(50, p.segmentIds.length).toString();
            })
        }, (p: Pack) => p.id)
        if (this.familyPack) {
          TextInput({ text: this.familyStart, placeholder: '起始片段序号' }).type(InputType.Number)
            .enabled(!this.busy).onChange((v: string) => { this.familyStart = v; })
          TextInput({ text: this.familyEnd, placeholder: '结束片段序号' }).type(InputType.Number)
            .enabled(!this.busy).onChange((v: string) => { this.familyEnd = v; })
          Button('开始共读').enabled(!this.busy).onClick(() => { this.createFamilyReading(); })
        }
        Button('刷新共读记录').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadFamilyReading(); })
        ForEach(this.familyReadingList, (s: FamilyReadingItem) => {
          Button(this.packTitle(s.packId) + ' · ' +
            (s.status === 'active' ? '继续' : s.status === 'completed' ? '已完成' : '已退出') +
            ' · ' + s.createdAt.slice(0, 10)).width('100%').backgroundColor(TINT).fontColor(ACCENT)
            .enabled(!this.busy).onClick(() => { this.openFamilyReading(s.id); })
        }, (s: FamilyReadingItem) => s.id)
      } else {
        Text(this.packTitle(this.familyReading.packId) + ' · ' +
          (this.familyReading.status === 'active' ? '共读中' : this.familyReading.status === 'completed' ? '已完成' : '已退出'))
          .fontWeight(FontWeight.Bold).fontColor(INK)
        if (this.familyReading.status === 'active') {
          Text('问题 ' + (this.familyReading.index + 1).toString() + ' / ' + this.familyReading.total.toString() +
            (this.familyReading.followUp ? ' · 追问' : '')).fontColor(ACCENT)
          Text('第 ' + (this.familyReading.prompt?.page || 0).toString() + ' 页 · ' +
            (this.familyReading.prompt?.question || '')).fontSize(17).fontColor(INK)
          Button(this.familyReveal ? '收起提示' : '查看提示与参考答案').backgroundColor(TINT).fontColor(ACCENT)
            .onClick(() => { this.familyReveal = !this.familyReveal; })
          if (this.familyReveal) {
            Text('提示 · ' + (this.familyReading.prompt?.hint || '')).fontColor(MUTED)
            Text('参考答案 · ' + (this.familyReading.prompt?.referenceAnswer || '')).fontColor(INK)
          }
          Row({ space: 8 }) {
            Button('文字作答').backgroundColor(this.familyMode === 'text' ? TINT : Color.White)
              .fontColor(ACCENT).enabled(!this.busy && !this.familySendingPending)
              .onClick(() => { this.familyMode = 'text'; })
            Button('口答要点').backgroundColor(this.familyMode === 'oral_summary' ? TINT : Color.White)
              .fontColor(ACCENT).enabled(!this.busy && !this.familySendingPending)
              .onClick(() => { this.familyMode = 'oral_summary'; })
          }
          TextArea({ text: this.familyAnswer, placeholder: this.familyMode === 'text' ? '记录孩子的文字回答' : '记录孩子口答的要点' })
            .height(90).enabled(!this.busy && !this.familySendingPending)
            .onChange((v: string) => { this.familyAnswer = v.slice(0, 1000); })
          Text('本轮反馈').fontColor(MUTED)
          ForEach(['understood', 'rethink', 'unsure'], (f: string) => {
            Button((this.familyFeedback === f ? '✓ ' : '') +
              (f === 'understood' ? '说到重点' : f === 'rethink' ? '继续思考' : '暂不确定'))
              .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.familySendingPending)
              .onClick(() => { this.familyFeedback = f; })
          }, (f: string) => f)
          if (!this.familyReading.followUp) {
            Button(this.familyAskFollow ? '✓ 继续追问' : '本轮后追问').backgroundColor(TINT).fontColor(ACCENT)
              .enabled(!this.busy && !this.familySendingPending).onClick(() => { this.familyAskFollow = !this.familyAskFollow; })
          }
          Button(this.familySendingPending ? '重试保存本轮' : '保存本轮反馈').enabled(!this.busy && !!this.familyAnswer.trim())
            .onClick(() => { this.submitFamilyAnswer(); })
          if (this.familySendingPending) {
            Button('刷新已保存位置').enabled(!this.busy).onClick(() => { this.openFamilyReading(this.familyReading.id); })
          }
          Button(this.familyExitConfirm ? '确认退出共读' : '中途退出').backgroundColor(TINT).fontColor(ACCENT)
            .enabled(!this.busy).onClick(() => { this.exitFamilyReading(); })
          if (this.familyExitConfirm) {
            Button('取消退出').enabled(!this.busy).onClick(() => { this.familyExitConfirm = false; })
          }
        }
        ForEach(this.familyReading.answers, (a: FamilyReadingAnswer) => {
          Text('第 ' + (a.index + 1).toString() + ' 题' + (a.followUp ? '追问' : '') + ' · ' +
            (a.mode === 'oral_summary' ? '口答要点' : '文字') + ' · ' +
            (a.feedback === 'understood' ? '说到重点' : a.feedback === 'rethink' ? '继续思考' : '暂不确定') +
            '\n' + a.answer).width('100%').padding(10).backgroundColor(Color.White).borderRadius(10)
        }, (a: FamilyReadingAnswer) => a.index.toString() + ':' + a.followUp.toString())
        if (this.familyReading.status !== 'active') {
          Button('返回共读记录').backgroundColor(TINT).fontColor(ACCENT).onClick(() => {
            this.familyReading = new FamilyReadingState(); this.loadFamilyReading();
          })
        }
      }
    }.width('100%').padding(12)
  }

  @Builder
  SimulationView() {
    Column({ space: 10 }) {
      this.Title('模拟孩子提问')
      Text('演示区 · 模拟内容不会进入真实问题、周报或教学分层。').fontColor(MUTED).fontSize(14)
      if (!this.data.children[this.selected]) { Text('请先选择孩子档案').fontColor(MUTED) }
      ForEach(this.data.packs, (p: Pack) => {
        Button((this.simulationPack === p.id ? '✓ ' : '') + p.title)
          .width('100%').backgroundColor(this.simulationPack === p.id ? TINT : '#F3F6FA').fontColor(ACCENT)
          .enabled(!this.busy).onClick(() => {
            this.simulationGeneration++; this.simulationPack = p.id; this.simulationSegment = ''; this.simulationItems = [];
          })
      }, (p: Pack) => p.id)
      ForEach(this.data.packs.find((p: Pack) => p.id === this.simulationPack)?.segmentIds || [], (id: string, i: number) => {
        Button((this.simulationSegment === id ? '✓ ' : '') + '段落 ' + (i + 1))
          .backgroundColor(this.simulationSegment === id ? TINT : '#F3F6FA').fontColor(ACCENT)
          .enabled(!this.busy).onClick(() => {
            this.simulationGeneration++; this.simulationSegment = id; this.simulationItems = [];
          })
      }, (id: string) => id)
      Button(this.simulationItems.length ? '重新生成模拟问法' : '生成模拟问法')
        .backgroundColor(ACCENT).fontColor(Color.White)
        .enabled(!this.busy && !!this.data.children[this.selected] && !!this.simulationSegment)
        .onClick(() => { this.generateSimulation(); })
      ForEach(this.simulationItems, (item: SimulationItem, i: number) => {
        Column({ space: 4 }) {
          Text('模拟提问 · ' + (i + 1)).fontColor(ACCENT).fontSize(13)
          Text(item.question).fontWeight(FontWeight.Bold).fontColor(INK)
          Text('参考回答 · ' + item.referenceAnswer).fontColor(MUTED)
        }.alignItems(HorizontalAlign.Start).width('100%').padding(12).backgroundColor(TINT).borderRadius(12)
      }, (item: SimulationItem, i: number) => i.toString() + item.question)
    }.width('100%').alignItems(HorizontalAlign.Start)
  }
  @Builder
  ParentAssistant() {
    Column({ space: 10 }) {
      this.Title('家长阅读助手')
      Text('对话仅供当前监护人使用，不计入孩子的阅读记录。').fontSize(13).fontColor(MUTED)
      Button('新建咨询').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.assistantPending)
        .onClick(() => { this.assistantOpen(''); })
      if (this.assistantSessions.length === 0) {
        Button('加载咨询列表').enabled(!this.busy).onClick(() => { this.assistantList(); })
      }
      ForEach(this.assistantSessions.slice(0, 10), (s: AssistantSession) => {
        Button((this.assistantId === s.id ? '✓ ' : '') + '咨询 · ' + s.createdAt.slice(0, 10))
          .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.assistantPending)
          .onClick(() => { this.assistantOpen(s.id); })
      }, (s: AssistantSession) => s.id + ':' + (this.assistantId === s.id).toString())
      if (this.assistantId) {
        if (this.assistantDetail) {
          Button('返回对话列表').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.returnAssistantList(); })
          ForEach(this.assistantTurns.filter((t: AssistantTurn) => t.sequence === this.assistantDetail), (t: AssistantTurn) => {
            Column({ space: 8 }) {
              Text('第 ' + t.sequence + ' 轮 · ' + (t.speaker === 'user' ? '家长' : '阅读助手')).fontColor(ACCENT)
              Text(t.body).fontSize(16).fontColor(INK).width('100%')
            }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(12)
          }, (t: AssistantTurn) => t.sequence.toString())
        } else {
        Scroll(this.assistantScroller) {
          Column({ space: 8 }) {
            ForEach(this.assistantTurns, (t: AssistantTurn) => {
              Column({ space: 4 }) {
                Text(t.speaker === 'user' ? '家长' : '阅读助手').fontSize(12).fontColor(ACCENT)
                Text(t.body).fontSize(15).fontColor(INK).width('100%')
                Button('查看本轮详情').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.assistantPending)
                  .onClick(() => { this.openAssistantDetail(t); })
              }.width('100%').padding(10).backgroundColor(t.speaker === 'user' ? TINT : Color.White).borderRadius(12)
            }, (t: AssistantTurn) => t.sequence.toString())
          }.width('100%')
        }.height(280).width('100%').scrollBar(BarState.Auto).onAppear(() => { this.restoreAssistantScroll(); })
        Button(this.assistantChoosePack ? '收起绘本' : '选择绘本 · ' +
          (this.assistantPack ? this.packTitle(this.assistantPack) : '沿用上文'))
          .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy && !this.assistantPending)
          .onClick(() => { this.assistantChoosePack = !this.assistantChoosePack; })
        if (this.assistantChoosePack) {
          Button('沿用上文').enabled(!this.busy && !this.assistantPending)
            .onClick(() => { this.assistantPack = ''; this.assistantChoosePack = false; })
          ForEach(this.data.packs, (p: Pack) => {
            Button(p.title).width('100%').backgroundColor(TINT).fontColor(ACCENT)
              .enabled(!this.busy && !this.assistantPending)
              .onClick(() => { this.assistantPack = p.id; this.assistantChoosePack = false; })
          }, (p: Pack) => p.id)
        }
        TextArea({ text: this.assistantDraft, placeholder: '输入阅读咨询或继续追问' })
          .height(90).enabled(!this.busy && !this.assistantPending)
          .onChange((v: string) => { this.assistantDraft = v.slice(0, 4000); })
        Button(this.assistantPending ? '重试同一问题' : '发送咨询').backgroundColor(ACCENT).fontColor(Color.White)
          .enabled(!this.busy && !!this.assistantDraft.trim()).onClick(() => { this.assistantSend(); })
        if (this.assistantPending) {
          Text('问题已保存，回答尚未确认。恢复网络后可重试或取消。').fontSize(13).fontColor(MUTED)
          Button('取消待答问题并编辑草稿').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.assistantCancel(); })
        }
        }
      }
    }.width('100%').padding(12)
  }
  @Builder
  WeeklyReportView() {
    Column({ space: 10 }) {
      this.Title('多维周报')
      Row({ space: 8 }) {
        Button('上一周').enabled(!this.busy && !!this.data.children[this.selected] &&
          (this.weeklyWeek || this.data.weekStart) > shiftWeek(this.data.weekStart, -104))
          .onClick(() => { this.weeklyFilter = 'all'; this.loadWeekly(shiftWeek(this.weeklyWeek || this.data.weekStart, -1)); })
        Button('下一周').enabled(!this.busy && (this.weeklyWeek || this.data.weekStart) < this.data.weekStart)
          .onClick(() => { this.weeklyFilter = 'all'; this.loadWeekly(shiftWeek(this.weeklyWeek || this.data.weekStart, 1)); })
      }
      Text('周起始 ' + (this.weeklyWeek || this.data.weekStart)).fontColor(MUTED)
      if (!this.data.children[this.selected]) { Text('请先选择孩子') }
      else if (!this.weeklyLoaded) {
        Button('加载周报').enabled(!this.busy).onClick(() => { this.loadWeekly(this.weeklyWeek || this.data.weekStart); })
      } else {
        Text(this.weeklyReport.updatedAt ? '最近入库 ' + this.weeklyReport.updatedAt : '暂无统计记录')
          .fontColor(MUTED).fontSize(12)
        Button('有效阅读 ' + Math.round(this.weeklyReport.effectiveMs / 60000) + ' 分钟 · 查看记录')
          .backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.weeklyFilter = 'time'; })
        Button('真实提问 ' + this.weeklyReport.questions + ' 次 · 查看记录')
          .backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.weeklyFilter = 'questions'; })
        ForEach(this.weeklyReport.categories, (c: WeeklyCategory) => {
          Button(categoryName(c.category) + ' · ' + Math.round(c.effectiveMs / 60000) + ' 分钟')
            .backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.weeklyFilter = 'category:' + c.category; })
        }, (c: WeeklyCategory) => c.category)
        ForEach(this.weeklyReport.days, (d: WeeklyDay) => {
          Text(d.date + ' · ' + Math.round(d.effectiveMs / 60000) + ' 分钟 · ' + d.questions + ' 次提问')
            .fontSize(13).fontColor(MUTED)
        }, (d: WeeklyDay) => d.date)
        if (this.weeklyReport.familyReading) {
          this.Title('亲子共读统计')
          Text('已完成 ' + (this.weeklyReport.familyReading?.completed || 0).toString() + ' 次 · 中途退出 ' +
            (this.weeklyReport.familyReading?.exited || 0).toString() + ' 次 · 作答 ' +
            (this.weeklyReport.familyReading?.answers || 0).toString() + ' 轮').fontColor(INK)
          Text('说到重点 ' + (this.weeklyReport.familyReading?.feedback.understood || 0).toString() + ' · 继续思考 ' +
            (this.weeklyReport.familyReading?.feedback.rethink || 0).toString() + ' · 暂不确定 ' +
            (this.weeklyReport.familyReading?.feedback.unsure || 0).toString()).fontColor(MUTED).fontSize(13)
          Text('按共读结束时间统计，独立于阅读时长和真实提问。').fontColor(MUTED).fontSize(12)
          ForEach(this.weeklyReport.familyReading?.records || [], (r: FamilyWeeklyRecord) => {
            Button(this.packTitle(r.packId) + ' · ' + (r.status === 'completed' ? '完成' : '退出') +
              ' · ' + r.finishedAt.slice(0, 10)).backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.tab = 9; this.openFamilyReading(r.id); })
          }, (r: FamilyWeeklyRecord) => r.id)
        }
        Button('解读周报并给出亲子建议').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.interpretWeekly(); })
        if (this.interpretationLoaded) {
          if (this.interpretation.insufficient) {
            Text('本周记录较少，暂不足以生成个性化解读。可以一起回顾喜欢的书页。').fontColor(MUTED)
          } else {
            ForEach(this.interpretation.suggestions, (s: ReportSuggestion, i: number) => {
              Column({ space: 5 }) {
                Text(s.advice).fontColor(INK).fontSize(14)
                Button('查看依据 · ' + this.metricLabel(s.metric) + ' ' + this.metricValue(s.metric))
                  .backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.weeklyFilter = s.metric; })
              }.width('100%').padding(8).backgroundColor(Color.White).borderRadius(12)
            }, (s: ReportSuggestion, i: number) => s.metric + ':' + i.toString())
          }
        }
        this.Title('对应阅读记录')
        Button('显示全部记录').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.weeklyFilter = 'all'; })
        ForEach(this.weeklyReport.records, (r: WeeklyRecord) => {
          if (this.weeklyFilter === 'all' || (this.weeklyFilter === 'time' && r.effectiveMs > 0) ||
            (this.weeklyFilter === 'questions' && r.questions > 0) || this.weeklyFilter === 'category:' + r.category) {
            Column({ space: 6 }) {
              Button(this.packTitle(r.packId) + ' · ' + r.startedAt.slice(0, 10))
                .backgroundColor(TINT).fontColor(ACCENT).onClick(() => {
                  this.weeklyRecordId = this.weeklyRecordId === r.sessionId ? '' : r.sessionId;
                })
              if (this.weeklyRecordId === r.sessionId) {
                Text((r.source === 'class' ? '班级任务' : r.source === 'family' ? '家庭计划' : '自由阅读') +
                  ' · ' + categoryName(r.category) + ' · 本周 ' + Math.round(r.effectiveMs / 1000) +
                  ' 秒 · ' + r.questions + ' 次提问').fontSize(13).fontColor(MUTED)
              }
            }.width('100%').padding(8).backgroundColor(Color.White).borderRadius(12)
          }
        }, (r: WeeklyRecord) => r.sessionId + ':' + this.weeklyFilter + ':' + (this.weeklyRecordId === r.sessionId).toString())
        if (this.weeklyReport.nextBefore) {
          Button('加载更多记录').enabled(!this.busy)
            .onClick(() => { this.loadWeekly(this.weeklyWeek, true); })
        }
        if (!this.weeklyReport.records.length) { Text('本周暂无对应阅读记录').fontColor(MUTED) }
      }
    }.width('100%').padding(12)
  }
  @Builder
  CategoryComparison() {
    Column({ space: 10 }) {
      this.Title('兴趣分类对比')
      Text('按有效阅读时长占比，当前周与上周同期比较。').fontSize(13).fontColor(MUTED)
      Row({ space: 8 }) {
        Button('上一周').enabled(!this.busy && !!this.data.children[this.selected] &&
          (this.categoryWeek || this.data.weekStart) > shiftWeek(this.data.weekStart, -104))
          .onClick(() => { this.loadCategory(shiftWeek(this.categoryWeek || this.data.weekStart, -1)); })
        Button('下一周').enabled(!this.busy && (this.categoryWeek || this.data.weekStart) < this.data.weekStart)
          .onClick(() => { this.loadCategory(shiftWeek(this.categoryWeek || this.data.weekStart, 1)); })
      }
      Text('周起始 ' + (this.categoryWeek || this.data.weekStart)).fontSize(14).fontColor(INK)
      if (!this.data.children[this.selected]) { Text('请先选择孩子') }
      else if (!this.categoryLoaded) {
        Button('加载分类报告').enabled(!this.busy)
          .onClick(() => { this.loadCategory(this.categoryWeek || this.data.weekStart); })
      } else {
        Text('对比周 ' + this.categoryReport.previousWeekStart + ' · 统计截至 ' + this.categoryReport.asOf)
          .fontSize(12).fontColor(MUTED)
        if (this.categoryReport.items.length === 0) { Text('两周均暂无阅读记录').fontColor(MUTED) }
        ForEach(this.categoryReport.items, (item: CategoryItem) => {
          Column({ space: 6 }) {
            Text(categoryName(item.category) + ' · ' + trendText(item.trend, item.deltaPoints))
              .fontSize(15).fontWeight(FontWeight.Bold).fontColor(INK)
            Text('所选周 ' + percentText(item.currentPercent)).fontSize(12)
            Progress({ value: item.currentPercent || 0, total: 100, type: ProgressType.Linear })
              .color(ACCENT).width('100%')
            Text('对比周 ' + percentText(item.previousPercent)).fontSize(12)
            Progress({ value: item.previousPercent || 0, total: 100, type: ProgressType.Linear })
              .color('#91B3DC').width('100%')
            Button(this.categoryDetail === item.category ? '收起解读' : '查看解读')
              .backgroundColor(TINT).fontColor(ACCENT).onClick(() => {
                this.categoryDetail = this.categoryDetail === item.category ? '' : item.category;
              })
            if (this.categoryDetail === item.category) {
              Text('所选周 ' + Math.round(item.currentMs / 1000) + ' 秒，对比周 ' +
                Math.round(item.previousMs / 1000) + ' 秒。' + trendText(item.trend, item.deltaPoints))
                .fontSize(13).fontColor(MUTED)
            }
          }.width('100%').padding(12).backgroundColor(Color.White).borderRadius(14)
        }, (item: CategoryItem) => item.category)
      }
    }.width('100%').padding(12)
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
        this.Title('班级关系')
        ForEach(this.data.children[this.selected].enrollments, (e: Enrollment) => {
          Column({ space: 6 }) {
            Text(e.className + (e.status === 'active' ? ' · 已入班' : ' · 等待审批'))
            Button(this.sharingEnrollment === e.id ? '收起分享许可' : '管理本班分享许可')
              .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => { this.loadSharing(e.id); })
            if (this.sharingEnrollment === e.id && this.sharingChild === this.data.children[this.selected].id) {
              Text('接收范围为该班当前任教教师。各用途单独授权，孩子仍可拒绝分享。').fontSize(12).fontColor(MUTED)
              ForEach(this.sharingItems, (item: SharingItem) => {
                Column({ space: 4 }) {
                  Text(this.sharingLabel(item.purpose) + (item.grantId ? ' · 已允许' : ' · 未允许')).fontSize(14)
                  if (this.sharingConfirm === item.purpose) {
                    Button(item.grantId ? '确认撤回' : '确认允许').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                      .onClick(() => { this.updateSharing(item); })
                    Button('取消').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.sharingConfirm = ''; })
                  } else {
                    Button(item.grantId ? '撤回此用途' : '允许此用途').backgroundColor(TINT).fontColor(ACCENT)
                      .enabled(!this.busy).onClick(() => { this.sharingConfirm = item.purpose; })
                  }
                }
              }, (item: SharingItem) => item.purpose + ':' + (item.grantId || '') + ':' + this.sharingConfirm)
            }
            if (e.questionGranted) {
              if (this.revokeQuestionId === e.id) {
                Button('确认撤回提问及相关讨论授权').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                  .onClick(() => { this.revokeQuestion(e.id); })
                Button('取消').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.revokeQuestionId = ''; })
              } else {
                Button('撤回提问授权').backgroundColor(TINT).fontColor(ACCENT)
                  .onClick(() => { this.revokeQuestionId = e.id; })
              }
            }
            if (this.leaveId === e.id) {
              Button('确认退出并撤销班级授权').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
                .onClick(() => { this.leaveClass(e.id); })
              Button('取消').backgroundColor(TINT).fontColor(ACCENT).onClick(() => { this.leaveId = ''; })
            } else {
              Button('退出班级').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.leaveId = e.id; })
            }
          }.width('100%').padding(8).backgroundColor(TINT).borderRadius(10)
        }, (e: Enrollment) => e.id + ':' + e.status + ':' + e.questionGranted.toString() + ':' +
          (this.leaveId === e.id).toString() + ':' + (this.revokeQuestionId === e.id).toString() + ':' +
          (this.sharingEnrollment === e.id).toString() + ':' + this.sharingConfirm + ':' +
          this.sharingItems.map((s: SharingItem) => s.purpose + (s.grantId || '')).join(','))
        Text('申请入班将授权教师查看该孩子的班级任务进度。其他内容需单独选择。')
          .fontSize(13).fontColor(MUTED)
        TextInput({ text: this.joinCode, placeholder: '八位班码' }).enabled(!this.busy)
          .onChange((v: string) => { this.joinCode = v.trim().toUpperCase(); })
        Button((this.joinQuestion ? '✓ ' : '') + '分享提问文字').backgroundColor(TINT).fontColor(ACCENT)
          .onClick(() => { this.joinQuestion = !this.joinQuestion; })
        Button((this.joinBoard ? '✓ ' : '') + '允许班级展示').backgroundColor(TINT).fontColor(ACCENT)
          .onClick(() => { this.joinBoard = !this.joinBoard; })
        Button((this.joinMemory ? '✓ ' : '') + '允许回放共读内容').backgroundColor(TINT).fontColor(ACCENT)
          .onClick(() => { this.joinMemory = !this.joinMemory; })
        Button('确认授权并申请入班').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.joinClass(); })
        this.Title('家庭计划')
        ForEach(this.data.children[this.selected].plans, (p: Plan) => {
          Column({ space: 6 }) {
            Text(this.packTitle(p.packId)).fontSize(16).fontWeight(FontWeight.Bold)
            Text(p.startDate + ' 至 ' + p.endDate + ' · 第 ' + p.revision + ' 版').fontSize(13)
            Text(this.planStatus(p.readingStatus)).fontSize(13).fontColor(ACCENT)
            if (this.editPlanId === p.id) {
              Text('编辑第 ' + this.editRevision + ' 版计划').fontSize(14)
              ForEach(this.data.packs, (pack: Pack) => {
                Button((pack.id === this.editPackId ? '✓ ' : '') + pack.title).width('100%')
                  .backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => {
                    if (pack.id !== this.editPackId) {
                      this.editPackId = pack.id; this.editSegments = pack.segmentIds.slice();
                    }
                  })
              }, (pack: Pack) => pack.id + ':' + (pack.id === this.editPackId).toString())
              Text('开始日期（年-月-日）').fontSize(13)
              TextInput({ text: this.editStart }).enabled(!this.busy).onChange((v: string) => { this.editStart = v.trim(); })
              Text('结束日期（年-月-日）').fontSize(13)
              TextInput({ text: this.editEnd }).enabled(!this.busy).onChange((v: string) => { this.editEnd = v.trim(); })
              Button('保存修改').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy).onClick(() => { this.savePlan(); })
              Button('放弃修改').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => { this.editPlanId = ''; })
            } else if (this.cancelPlanId === p.id) {
              Text('确认取消这项家庭计划？').fontSize(14)
              Button('确认取消计划').borderRadius(22).backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy).onClick(() => { this.cancelPlan(p); })
              Button('保留计划').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => { this.cancelPlanId = ''; })
            } else {
              Button('修改计划').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.editPlan(p); })
              Button('取消计划').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy).onClick(() => { this.cancelPlanId = p.id; })
            }
          }.width('100%').padding(10).backgroundColor(TINT).borderRadius(10)
        }, (p: Plan) => p.id + ':' + p.revision + ':' + p.readingStatus + ':' + (this.cancelPlanId === p.id).toString())
        if (this.data.children[this.selected].plans.length === 0) { Text('暂无家庭计划') }
        this.Title('最近七天阅读')
        if (this.timelineItems().length === 0) { Text('近七天暂无阅读记录').fontColor(MUTED) }
        ForEach(this.timelineItems(), (r: TimelineEntry) => {
          Column({ space: 3 }) {
            Text((this.data.packs.find((p: Pack) => p.id === r.packId)?.title || r.bookId) + ' · ' + (r.source === 'class' ? '班级任务' :
              r.source === 'family' ? '家庭计划' : '自由阅读')).fontSize(14).fontWeight(FontWeight.Bold)
            Text(r.startedAt + ' · ' + Math.floor(r.effectiveMs / 1000) + ' 秒 · ' +
              (r.finished ? '本次已结束' : '本次未结束')).fontSize(12).fontColor(MUTED)
            if (r.taskResult) {
              Text('任务 · ' + (r.taskResult === 'completed' ? '已完成' :
                r.taskResult === 'reading' ? '阅读中' : r.taskResult === 'cancelled' ? '已取消' : '待阅读'))
                .fontSize(12).fontColor(MUTED)
            }
          }.alignItems(HorizontalAlign.Start)
        }, (r: TimelineEntry) => r.id + ':' + r.finished.toString() + ':' + r.effectiveMs.toString() + ':' + r.taskResult)
        if (this.timelineCursor) {
          Button('加载更早记录').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.loadTimeline(); })
        }
        this.ReadingHistory()
      }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
    }
  }
  historySourceLabel(source: string): string {
    return source === 'free' ? '自由阅读' : source === 'family' ? '家庭计划' :
      source === 'class' ? '班级任务' : '全部来源';
  }
  discussionStatusLabel(status: string): string {
    return status === 'read' ? '已读' : status === 'sent' ? '已发送，等待对方阅读' :
      status === 'unread' ? '有未读回复' : '暂无消息';
  }
  async openHistoryDiscussion(id: string): Promise<void> {
    await this.selectDiscussion(id);
    if (this.active && this.foreground && this.threadId === id) { this.tab = 4; }
  }
  canSendEncouragement(): boolean {
    return this.data.children[this.selected]?.canEncourage === true;
  }
  @Builder
  EncouragementForm() {
    Column({ space: 6 }) {
      Text('选择鼓励短句').fontWeight(FontWeight.Bold)
      if (!this.encouragementResult.id) {
        ForEach(['proud', 'keep_going', 'good_effort'], (phrase: string) => {
          Button(phrase === 'proud' ? '我为你高兴' : phrase === 'keep_going' ? '继续加油' : '认真阅读真棒')
            .backgroundColor(this.encouragementPhrase === phrase ? ACCENT : TINT)
            .fontColor(this.encouragementPhrase === phrase ? Color.White : ACCENT)
            .enabled(!this.busy && !this.encouragementKey)
            .onClick(() => { this.encouragementPhrase = phrase; })
        }, (phrase: string) => phrase)
        if (this.encouragementKey) { Text('发送结果未确认时，请使用同一请求重试。').fontColor(MUTED) }
        Button('确认发送鼓励').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
          .onClick(() => { this.sendEncouragement(); })
      } else {
        Text('待送达 ' + (this.encouragementResult.deliveries.pending || 0) + ' · 已播放 ' +
          (this.encouragementResult.deliveries.played || 0) + ' · 播放中断 ' +
          (this.encouragementResult.deliveries.interrupted || 0)).fontColor(MUTED)
        Button('刷新播放状态').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => {
            const child = this.data.children[this.selected];
            if (child) { this.refreshEncouragement(child.id); }
          })
      }
      Button('关闭鼓励').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
        .onClick(() => { this.clearEncouragement(); })
    }.width('100%').alignItems(HorizontalAlign.Start)
  }
  @Builder
  ReadingHistory() {
    Column({ space: 8 }) {
      this.Title('历史朗读查询')
      Text('按 UTC 日期和阅读来源查询').fontSize(12).fontColor(MUTED)
      TextInput({ text: this.historyFrom, placeholder: '开始日期 YYYY-MM-DD' }).enabled(!this.busy)
        .onChange((v: string) => { this.historyFrom = v.trim(); this.clearHistory(); })
      TextInput({ text: this.historyTo, placeholder: '结束日期 YYYY-MM-DD' }).enabled(!this.busy)
        .onChange((v: string) => { this.historyTo = v.trim(); this.clearHistory(); })
      ForEach(['all', 'free', 'family', 'class'], (source: string) => {
        Button(this.historySourceLabel(source)).width('100%')
          .backgroundColor(this.historySource === source ? ACCENT : TINT)
          .fontColor(this.historySource === source ? Color.White : ACCENT).enabled(!this.busy)
          .onClick(() => { this.historySource = source; this.clearHistory(); })
      }, (source: string) => source)
      Button('查询朗读记录').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
        .onClick(() => { this.loadHistory(); })
      if (this.historySearched && this.historyItems.length === 0) { Text('该日期范围暂无朗读记录').fontColor(MUTED) }
      ForEach(this.historyItems, (r: TimelineEntry) => {
        Column({ space: 4 }) {
          Text((this.data.packs.find((p: Pack) => p.id === r.packId)?.title || r.bookId) +
            ' · ' + this.historySourceLabel(r.source)).fontWeight(FontWeight.Bold)
          Button(this.historyDetail === r.id ? '收起详情' : '查看详情').backgroundColor(TINT).fontColor(ACCENT)
            .onClick(() => { this.historyDetail = this.historyDetail === r.id ? '' : r.id; })
          if (this.historyDetail === r.id) {
            Text('开始时间 · ' + r.startedAt)
            Text('有效阅读 · ' + Math.floor(r.effectiveMs / 1000) + ' 秒')
            Text(r.finished ? '本次已结束' : '本次未结束')
            if (r.taskResult) { Text('任务状态 · ' + r.taskResult) }
            if (this.canSendEncouragement()) {
              Button('送出鼓励').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.chooseEncouragement('reading', r.id); })
              if (this.encouragementKind === 'reading' && this.encouragementSource === r.id) { this.EncouragementForm() }
            }
          }
        }.width('100%').padding(10).alignItems(HorizontalAlign.Start).backgroundColor(TINT).borderRadius(10)
      }, (r: TimelineEntry) => r.id + ':' + (this.historyDetail === r.id).toString())
      if (this.historyCursor) {
        Button('加载下一页').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadHistory(true); })
      }
      Button('查询家校留言').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
        .onClick(() => { this.loadDiscussionHistory(); })
      if (this.discussionHistorySearched && this.discussionHistory.length === 0) {
        Text('该日期范围暂无获准的家校留言').fontColor(MUTED)
      }
      ForEach(this.discussionHistory, (d: DiscussionHistoryEntry) => {
        Column({ space: 4 }) {
          Text((d.title || '绘本') + ' · ' + d.className + ' · ' + (d.kind === 'task' ? '任务讨论' : '问题讨论'))
          Text(d.createdAt + ' · ' + this.discussionStatusLabel(d.status)).fontColor(MUTED).fontSize(12)
          Button('打开留言详情').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
            .onClick(() => { this.openHistoryDiscussion(d.id); })
          if (this.canSendEncouragement()) {
            Button('送出留言鼓励').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
              .onClick(() => { this.chooseEncouragement('discussion', d.id); })
            if (this.encouragementKind === 'discussion' && this.encouragementSource === d.id) { this.EncouragementForm() }
          }
        }.width('100%').padding(10).alignItems(HorizontalAlign.Start).backgroundColor(TINT).borderRadius(10)
      }, (d: DiscussionHistoryEntry) => d.id + ':' + d.status)
      if (this.discussionHistoryCursor) {
        Button('加载更早留言').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadDiscussionHistory(true); })
      }
      Button('查询安全主题').backgroundColor(ACCENT).fontColor(Color.White).enabled(!this.busy)
        .onClick(() => { this.loadSafetyHistory(); })
      if (this.safetyHistorySearched && this.safetyHistory.length === 0) {
        Text('该日期范围暂无安全主题完成记录').fontColor(MUTED)
      }
      ForEach(this.safetyHistory, (s: SafetyHistoryEntry) => {
        Column({ space: 4 }) {
          Text(s.title + ' · 已完成').fontWeight(FontWeight.Bold)
          Button(this.safetyHistoryDetail === s.id ? '收起主题详情' : '查看主题详情')
            .backgroundColor(TINT).fontColor(ACCENT)
            .onClick(() => { this.safetyHistoryDetail = this.safetyHistoryDetail === s.id ? '' : s.id; })
          if (this.safetyHistoryDetail === s.id) {
            Text('完成时间 · ' + s.completedAt)
            Text('主题版本 · ' + s.revision)
            Text(s.summary).fontColor(MUTED)
            if (this.canSendEncouragement()) {
              Button('送出主题鼓励').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
                .onClick(() => { this.chooseEncouragement('safety', s.id); })
              if (this.encouragementKind === 'safety' && this.encouragementSource === s.id) { this.EncouragementForm() }
            }
          }
        }.width('100%').padding(10).alignItems(HorizontalAlign.Start).backgroundColor(TINT).borderRadius(10)
      }, (s: SafetyHistoryEntry) => s.id + ':' + (this.safetyHistoryDetail === s.id).toString())
      if (this.safetyHistoryCursor) {
        Button('加载更早主题').backgroundColor(TINT).fontColor(ACCENT).enabled(!this.busy)
          .onClick(() => { this.loadSafetyHistory(true); })
      }
    }.width('100%').alignItems(HorizontalAlign.Start)
  }
  @Builder
  TeacherBoard() {
    if (this.data.classes[this.selected]) {
      Column({ space: 10 }) {
        this.Title('班级任务看板')
        ForEach(this.data.classes[this.selected].tasks, (t: Task) => {
          Column({ space: 5 }) {
            Text('任务 ' + t.id + ' · 第 ' + t.revision + ' 版').fontSize(12)
            Text('已完成 ' + t.completed + ' / ' + t.total + ' · 阅读中 ' + t.reading)
            Progress({ value: t.completed, total: Math.max(1, t.total) }).color('#43D52B').backgroundColor('#E5F4D8')
          }.width('100%').padding(10).backgroundColor(TINT).borderRadius(10)
        }, (t: Task) => t.id + ':' + t.revision + ':' + t.completed + ':' + t.reading + ':' + t.total)
        if (this.data.classes[this.selected].tasks.length === 0) { Text('暂无已授权的任务统计') }
      }.padding(16).width('100%').backgroundColor(Color.White).borderRadius(22).shadow({ radius: 10, color: '#12649847', offsetY: 4 })
    }
  }
  build() {
    Column() {
      Row() {
        Text(this.role === 'parent' ? 'Beside · 家长端' : 'Beside · 教师端')
          .fontSize(18).fontWeight(FontWeight.Bold).fontColor(INK).layoutWeight(1)
        Button('返回').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(async () => {
          if (this.signedIn) { await this.logout(); }
          this.onClose();
        })
      }.padding(16).width('100%').backgroundColor(Color.White)
      Scroll(this.pageScroller) {
        Column({ space: 12 }) {
          this.Banner()
          if (this.message) { Text(this.message).fontSize(14).fontColor('#865017').width('100%') }
          if (!this.signedIn) { this.Login() }
          else {
            Row({ space: 8 }) {
              Button('刷新').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(() => { this.reload(); })
              Button('退出登录').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy).onClick(() => { this.logout(); })
              Button('消息收件箱').backgroundColor(TINT).fontColor(ACCENT).borderRadius(22).enabled(!this.busy)
                .onClick(() => { this.tab = 10; this.inboxOpenedId = ''; this.inboxDetail = null; this.refreshInbox(); })
            }
            this.Selector()
            Row({ space: 8 }) {
              Button('阅读看板').backgroundColor(this.tab === 0 ? TINT : '#F3F6FA').fontColor(this.tab === 0 ? ACCENT : MUTED).border({ width: 1, color: this.tab === 0 ? '#76DA84' : '#F3F6FA' })
                .onClick(() => { this.tab = 0; this.confirm = false; })
              Button(this.role === 'parent' ? '绘本库' : '发布任务')
                .backgroundColor(this.tab === 1 ? TINT : '#F3F6FA').fontColor(this.tab === 1 ? ACCENT : MUTED).border({ width: 1, color: this.tab === 1 ? '#76DA84' : '#F3F6FA' })
                .onClick(() => { this.tab = 1; })
              if (this.role === 'parent') {
                Button('家庭设备').backgroundColor(this.tab === 2 ? TINT : '#F3F6FA').fontColor(ACCENT)
                  .onClick(() => { this.tab = 2; })
              }
            }
            Button('待答').backgroundColor(this.tab === 3 ? TINT : '#F3F6FA').fontColor(ACCENT)
              .onClick(() => { this.tab = 3; this.loadQuestions(); })
            Button('家校留言').backgroundColor(this.tab === 4 ? TINT : '#F3F6FA').fontColor(ACCENT)
              .onClick(() => { this.tab = 4; this.loadDiscussions(); })
            if (this.role === 'parent') {
              Button('兴趣对比').backgroundColor(this.tab === 5 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 5; this.loadCategory(this.categoryWeek || this.data.weekStart); })
              Button('多维周报').backgroundColor(this.tab === 6 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 6; this.loadWeekly(this.weeklyWeek || this.data.weekStart); })
              Button('阅读助手').backgroundColor(this.tab === 7 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 7; this.assistantList(); })
              Button('智能选书').backgroundColor(this.tab === 8 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 8; this.loadRecommendations(); })
              Button('亲子共读').backgroundColor(this.tab === 9 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 9; this.loadFamilyReading(); })
              Button('读给爸爸妈妈听').backgroundColor(this.tab === 11 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy).onClick(() => { this.tab = 11; this.loadPractice(); })
              Button('朗读摘要与语音鼓励').backgroundColor(this.tab === 12 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 12; this.loadPracticeReports(); })
              Button('家庭语音分享').backgroundColor(this.tab === 13 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 13; this.loadFamilyVoice(); })
              Button('每日阅读提醒').backgroundColor(this.tab === 14 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 14; this.loadDailyLimit(); })
              Button('模拟孩子提问').backgroundColor(this.tab === 15 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 15; this.clearSimulation(); })
              Button('父母专属朗读').backgroundColor(this.tab === 16 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 16; })
              Button('外部消息防护').backgroundColor(this.tab === 17 ? TINT : '#F3F6FA').fontColor(ACCENT)
                .enabled(!this.busy && !this.voiceTarget).onClick(() => { this.tab = 17; })
            }
            if (this.tab === 1) { this.Catalog() }
            else if (this.tab === 2 && this.role === 'parent') { this.DevicePairing() }
            else if (this.tab === 3 && this.role === 'parent') { this.QuestionInbox() }
            else if (this.tab === 4 && this.role === 'parent') { this.Discussions() }
            else if (this.tab === 5 && this.role === 'parent') { this.CategoryComparison() }
            else if (this.tab === 6 && this.role === 'parent') { this.WeeklyReportView() }
            else if (this.tab === 7 && this.role === 'parent') { this.ParentAssistant() }
            else if (this.tab === 8 && this.role === 'parent') { this.Recommendations() }
            else if (this.tab === 9 && this.role === 'parent') { this.FamilyReadingView() }
            else if (this.tab === 10) { this.NotificationInbox() }
            else if (this.tab === 11 && this.role === 'parent') { this.TaskPracticeView() }
            else if (this.tab === 12 && this.role === 'parent') { this.PracticeReportsView() }
            else if (this.tab === 13 && this.role === 'parent') { this.FamilyVoiceView() }
            else if (this.tab === 14 && this.role === 'parent') { this.DailyLimitView() }
            else if (this.tab === 15 && this.role === 'parent') { this.SimulationView() }
            else if (this.tab === 16 && this.role === 'parent' && this.data.children[this.selected]) {
              NarratorConsent({ childId: this.data.children[this.selected].id, foreground: this.foreground,
                endpoint: this.endpoint, token: this.token, bookIds: this.narratorBookIds(), bookTitles: this.narratorBookTitles() })
            }
            else if (this.tab === 17 && this.role === 'parent') { ExternalMessageAccess() }
            else if (this.role === 'parent') { this.ParentReport() }
            else { this.TeacherBoard() }
          }
        }.width('100%').padding(14)
      }.layoutWeight(1).align(Alignment.TopStart)
    }.width('100%').height('100%').backgroundColor(PAPER)
  }
}
