export class SimulationItem {
  bookId: string = ''; editionId: string = ''; version: string = ''; segmentId: string = '';
  question: string = ''; referenceAnswer: string = ''; simulated: boolean = false;
}

export class SimulationResult {
  simulated: boolean = false;
  items: SimulationItem[] = [];
}

export function validSimulationResult(result: SimulationResult, segment: string): boolean {
  if (!result || result.simulated !== true || !Array.isArray(result.items) || result.items.length < 1 ||
    result.items.length > 5 || !segment) { return false; }
  return result.items.every((item: SimulationItem) => !!item && item.simulated === true && item.segmentId === segment &&
    typeof item.question === 'string' && item.question.trim().length > 0 && item.question.length <= 200 &&
    typeof item.referenceAnswer === 'string' && item.referenceAnswer.trim().length > 0 && item.referenceAnswer.length <= 500);
}
