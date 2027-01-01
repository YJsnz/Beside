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

export function validCommunityPage(page: CommunityPage): boolean {
  if (!page || !Array.isArray(page.materials) || page.materials.length > 100) { return false; }
  const topics: string[] = ['故事情节', '角色行为', '自然现象', '词语理解', '表达想法'];
  const ids: string[] = [];
  return page.materials.every((item: CommunityMaterial) => {
    if (!item || typeof item.id !== 'string' || !item.id || ids.includes(item.id) ||
      typeof item.packId !== 'string' || !item.packId || typeof item.segmentId !== 'string' || !item.segmentId ||
      typeof item.text !== 'string' || !item.text.trim() || item.text.length > 500 ||
      (item.kind !== 'question' && item.kind !== 'idea') || !topics.includes(item.topic)) { return false; }
    ids.push(item.id);
    return true;
  });
}
