/** 保留同一咨询返回列表时的位置和未发送内容。 */
export class AssistantPosition {
  sessionId: string = '';
  sequence: number = 0;
  offset: number = 0;
  pageOffset: number = 0;
  draft: string = '';
  packId: string = '';
}

export function captureAssistantPosition(sessionId: string, sequence: number, offset: number,
  draft: string, packId: string, pageOffset: number): AssistantPosition {
  const position = new AssistantPosition();
  position.sessionId = sessionId; position.sequence = sequence;
  position.offset = Number.isFinite(offset) ? Math.max(0, offset) : 0;
  position.pageOffset = Number.isFinite(pageOffset) ? Math.max(0, pageOffset) : 0;
  position.draft = draft; position.packId = packId;
  return position;
}

export function restoreAssistantPosition(position: AssistantPosition | null, sessionId: string): AssistantPosition | null {
  return position && !!sessionId && position.sessionId === sessionId ? position : null;
}
