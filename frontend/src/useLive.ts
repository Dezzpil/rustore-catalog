import { useEffect, useRef, useState } from "react";
import type { Snapshot } from "./api";
import { api } from "./api";

export type LiveState = {
  snap: Snapshot | null;
  status: "connecting" | "live" | "polling" | "offline";
  tick: number | null;
  lastFrameAt: number | null;
  lastError: string | null;
};

const POLL_MS = 5000;
const INITIAL_STATE: LiveState = {
  snap: null,
  status: "connecting",
  tick: null,
  lastFrameAt: null,
  lastError: null,
};

/** Кадр приходит по SSE; если поток закрылся — продолжаем опрашивать /api/live. */
export function useLive(runId?: number): LiveState {
  const [state, setState] = useState<LiveState>(INITIAL_STATE);
  const sourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    setState(INITIAL_STATE);
    let disposed = false;
    let pollTimer: number | undefined;
    const url = runId ? `/api/live/stream?run_id=${runId}` : "/api/live/stream";

    const applyFrame = (snap: Snapshot) => {
      if (disposed) return;
      setState((prev) => ({
        ...prev,
        snap,
        status: "live",
        lastFrameAt: Date.now(),
        lastError: null,
      }));
    };

    const startPolling = (reason: string) => {
      if (disposed || pollTimer) return;
      setState((prev) => ({ ...prev, status: prev.snap ? "polling" : "offline", lastError: reason }));
      const poll = async () => {
        try {
          applyFrame(await api.live(runId));
          if (!disposed) setState((prev) => ({ ...prev, status: "polling" }));
        } catch (err) {
          if (!disposed) setState((prev) => ({ ...prev, status: "offline", lastError: String(err) }));
        }
      };
      poll();
      pollTimer = window.setInterval(poll, POLL_MS);
    };

    const source = new EventSource(url);
    sourceRef.current = source;
    source.addEventListener("snapshot", (event: MessageEvent<string>) => {
      try {
        applyFrame(JSON.parse(event.data) as Snapshot);
      } catch (err) {
        setState((prev) => ({ ...prev, lastError: String(err) }));
      }
    });
    source.addEventListener("error", () => {
      if (source.readyState === EventSource.CLOSED) startPolling("поток закрыт");
      else startPolling("нет соединения");
    });

    return () => {
      disposed = true;
      if (pollTimer) window.clearInterval(pollTimer);
      source.close();
      sourceRef.current = null;
    };
  }, [runId]);

  return state;
}
