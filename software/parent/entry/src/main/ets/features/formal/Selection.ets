/** Resolve the current selection against the latest authorized list. */
export function selectionIndex(ids: string[], selectedId: string): number {
  const index = selectedId ? ids.indexOf(selectedId) : -1;
  return index >= 0 ? index : 0;
}
