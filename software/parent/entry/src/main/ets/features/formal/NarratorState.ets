/** UI guards supplement the server's independent authorization checks. */
export function canConfirmNarrator(isOwner: boolean, status: string): boolean {
  return isOwner && status === 'pending';
}

export function canRecordNarrator(isOwner: boolean, status: string, sampleReady: boolean): boolean {
  return isOwner && status === 'confirmed' && !sampleReady;
}

export function currentNarratorResponse(active: boolean, foreground: boolean, generation: number, responseGeneration: number): boolean {
  return active && foreground && generation === responseGeneration;
}
