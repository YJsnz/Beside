export class CommunityMaterial {
  id: string = '';
  kind: string = '';
  packId: string = '';
  segmentId: string = '';
  text: string = '';
  topic: string = '';
}

export class CommunityPage {
  materials: CommunityMaterial[] = [];
}

export class CommunityDraftItem {
  id: string = '';
  guidance: string = '';
  material: CommunityMaterial | null = null;
}

export class CommunityDraft {
  revision: number = 0;
  introduction: string = '';
  items: CommunityDraftItem[] = [];
}

export class CommunityDraftInput {
  id: string = '';
  guidance: string = '';
}

export class CommunityDraftBody {
  expected_revision: number = 0;
  introduction: string = '';
  items: CommunityDraftInput[] = [];
}

export class CommunityDraftResult {
  revision: number = 0;
}

export class CommunityDisplayItem {
  material: CommunityMaterial | null = null;
  guidance: string = '';
}

export class CommunityDisplay {
  version: number = 0;
  introduction: string = '';
  items: CommunityDisplayItem[] = [];
}

export class CommunityPublishBody {
  expected_revision: number = 0;
}

export class CommunityPublishResult {
  id: string = '';
  version: number = 0;
}

export function validCommunityDisplay(display: CommunityDisplay): boolean {
  if (!display || !Number.isInteger(display.version) || display.version < 0 || typeof display.introduction !== 'string' ||
    display.introduction.length > 500 || !Array.isArray(display.items) || display.items.length > 30) { return false; }
  if (Object.keys(display).some((key: string) => !['version', 'introduction', 'items'].includes(key))) { return false; }
  return display.items.every((item: CommunityDisplayItem) => {
    if (!item || typeof item.guidance !== 'string' || item.guidance.length > 500) { return false; }
    if (Object.keys(item).some((key: string) => !['material', 'guidance'].includes(key))) { return false; }
    if (item.material === null) { return item.guidance === ''; }
    if (!item.material) { return false; }
    if (Object.keys(item.material).some((key: string) => !['id', 'kind', 'packId', 'segmentId', 'text', 'topic'].includes(key))) { return false; }
    const page = new CommunityPage(); page.materials = [item.material];
    return validCommunityPage(page);
  });
}

export function moveCommunityDraft(items: CommunityDraftInput[], index: number, offset: number): CommunityDraftInput[] {
  const target = index + offset;
  if (index < 0 || index >= items.length || target < 0 || target >= items.length) { return items; }
  const next = items.slice(); const entry = next[index]; next[index] = next[target]; next[target] = entry;
  return next;
}

export function editCommunityDraft(items: CommunityDraftInput[], index: number, guidance: string): CommunityDraftInput[] {
  if (index < 0 || index >= items.length || guidance.length > 500) { return items; }
  const next = items.slice(); const entry = new CommunityDraftInput();
  entry.id = next[index].id; entry.guidance = guidance; next[index] = entry;
  return next;
}

export function validCommunityDraft(draft: CommunityDraft): boolean {
  if (!draft || !Number.isInteger(draft.revision) || draft.revision < 0 || typeof draft.introduction !== 'string' ||
    draft.introduction.length > 500 || !Array.isArray(draft.items) || draft.items.length > 30) { return false; }
  const ids: string[] = [];
  return draft.items.every((item: CommunityDraftItem) => {
    if (!item || typeof item.id !== 'string' || !item.id || ids.includes(item.id) ||
      typeof item.guidance !== 'string' || item.guidance.length > 500) { return false; }
    if (item.material !== null) {
      if (!item.material || item.material.id !== item.id) { return false; }
      const page = new CommunityPage(); page.materials = [item.material];
      if (!validCommunityPage(page)) { return false; }
    }
    ids.push(item.id);
    return true;
  });
}

export function communityTopics(): string[] {
  return ['故事情节', '角色行为', '自然现象', '词语理解', '表达想法'];
}

export function communitySegmentKey(item: CommunityMaterial): string {
  return encodeURIComponent(item.packId) + '/' + encodeURIComponent(item.segmentId);
}

export function communitySegments(items: CommunityMaterial[]): CommunityMaterial[] {
  const keys: string[] = [];
  return items.filter((item: CommunityMaterial) => {
    const key = communitySegmentKey(item);
    if (keys.includes(key)) { return false; }
    keys.push(key);
    return true;
  });
}

export function filterCommunity(items: CommunityMaterial[], segment: string, topic: string): CommunityMaterial[] {
  return items.filter((item: CommunityMaterial) =>
    (!segment || communitySegmentKey(item) === segment) && (!topic || item.topic === topic));
}

export function validCommunityPage(page: CommunityPage): boolean {
  if (!page || !Array.isArray(page.materials) || page.materials.length > 100) { return false; }
  const topics: string[] = communityTopics();
  const ids: string[] = [];
  return page.materials.every((item: CommunityMaterial) => {
    if (!item || typeof item.id !== 'string' || !item.id || ids.includes(item.id) ||
      typeof item.packId !== 'string' || !item.packId || typeof item.segmentId !== 'string' || !item.segmentId ||
      typeof item.text !== 'string' || !item.text.trim() || item.text.length > 500 ||
      (item.kind !== 'question' && item.kind !== 'idea' && item.kind !== 'suggestion') || !topics.includes(item.topic)) { return false; }
    ids.push(item.id);
    return true;
  });
}
