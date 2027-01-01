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
