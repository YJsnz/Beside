export class InboxItem {
  id: string = '';
  kind: string = '';
  createdAt: string = '';
  readAt: string | null = null;
}

export class InboxPage {
  items: InboxItem[] = [];
  nextBefore: string | null = null;
}

export class InboxOpened {
  kind: string = '';
  resourceId: string = '';
  title: string = '';
  dueDate: string = '';
}

export function validInboxPage(page: InboxPage): boolean {
  return !!page && Array.isArray(page.items) && page.items.length <= 50 &&
    (page.nextBefore === null || (typeof page.nextBefore === 'string' && !!page.nextBefore)) &&
    page.items.every((item: InboxItem) => !!item && typeof item.id === 'string' && !!item.id &&
      (item.kind === 'class_task' || item.kind === 'discussion' || item.kind === 'unread_reading') &&
      typeof item.createdAt === 'string' && (item.readAt === null || typeof item.readAt === 'string'));
}

export function notificationLabel(kind: string): string {
  return kind === 'class_task' ? '班级阅读任务更新' : kind === 'discussion' ? '家校留言更新' :
    kind === 'unread_reading' ? '连续未读提醒' : '消息更新';
}
