import { findMeaningChanges } from "./meaning";
import { diffText } from "./textDiff";

interface CompareWorkerRequest {
  id: number;
  before: string;
  after: string;
  timeoutMs: number;
}

self.onmessage = (event: MessageEvent<CompareWorkerRequest>) => {
  const { id, before, after, timeoutMs } = event.data;
  const result = diffText(before, after, { timeoutMs });
  self.postMessage({ id, result, meaning: result.timedOut ? null : findMeaningChanges(before, after) });
};
