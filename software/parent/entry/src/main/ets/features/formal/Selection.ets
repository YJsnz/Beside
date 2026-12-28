/** Resolve the current selection against the latest authorized list. */
export function selectionIndex(ids: string[], selectedId: string): number {
  const index = selectedId ? ids.indexOf(selectedId) : -1;
  return index >= 0 ? index : 0;
}

/** Discard a timeline response when its child is no longer selected. */
export function sameTimelineChild(active: boolean, selectedId: string, responseId: string): boolean {
  return active && selectedId.length > 0 && selectedId === responseId;
}
