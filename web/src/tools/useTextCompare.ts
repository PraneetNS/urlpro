import { useEffect, useRef, useState } from "react";
import { findMeaningChanges, type MeaningChange } from "./meaning";
import { type DiffResult, diffText } from "./textDiff";

export const DEFAULT_DIFF_TIMEOUT_MS = 3000;

interface CompareAnswer {
  id: number;
  result: DiffResult;
  meaning?: MeaningChange[] | null;
}

export interface CompareState {
  result: DiffResult | null;
  meaning: MeaningChange[] | null;
  computing: boolean;
  timedOut: boolean;
}

const IDLE: CompareState = { result: null, meaning: null, computing: false, timedOut: false };

function finished(result: DiffResult, meaning?: MeaningChange[] | null): CompareState {
  return {
    result: result.timedOut ? null : result,
    meaning: result.timedOut ? null : (meaning ?? null),
    computing: false,
    timedOut: result.timedOut,
  };
}

function compareNow(before: string, after: string, timeoutMs: number): CompareState {
  const result = diffText(before, after, { timeoutMs });
  return finished(result, result.timedOut ? null : findMeaningChanges(before, after));
}

/** Compares two texts in a background worker, so that long ones do not freeze the page. */
export function useTextCompare(
  before: string,
  after: string,
  timeoutMs = DEFAULT_DIFF_TIMEOUT_MS,
): CompareState {
  const hasInput = before.length > 0 || after.length > 0;
  const [state, setState] = useState<CompareState>(IDLE);
  const reqIdRef = useRef(0);

  useEffect(() => {
    if (!hasInput) {
      setState(IDLE);
      return;
    }

    const reqId = ++reqIdRef.current;

    if (typeof Worker === "undefined") {
      setState(compareNow(before, after, timeoutMs));
      return;
    }

    setState((prev) => ({ ...prev, computing: true, timedOut: false }));
    const worker = new Worker(new URL("./compareWorker.ts", import.meta.url), {
      type: "module",
    });

    const timer = window.setTimeout(() => {
      worker.terminate();
      if (reqIdRef.current === reqId) {
        setState({ ...IDLE, timedOut: true });
      }
    }, timeoutMs);

    worker.onmessage = (event: MessageEvent<CompareAnswer>) => {
      if (event.data.id !== reqId) return;
      window.clearTimeout(timer);
      worker.terminate();
      if (reqIdRef.current === reqId) {
        setState(finished(event.data.result, event.data.meaning));
      }
    };

    worker.onerror = () => {
      window.clearTimeout(timer);
      worker.terminate();
      if (reqIdRef.current === reqId) {
        setState(compareNow(before, after, timeoutMs));
      }
    };

    worker.postMessage({ id: reqId, before, after, timeoutMs });

    return () => {
      window.clearTimeout(timer);
      worker.terminate();
    };
  }, [before, after, hasInput, timeoutMs]);

  return state;
}
