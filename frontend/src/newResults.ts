import { useCallback, useEffect, useState } from "react";
import { analysisApi, type AnalysisResult } from "./api";

const SEEN_KEY = "analysis.seenResultId";
const FEED_LIMIT = 20;

function readSeen(): number | null {
  try {
    const raw = window.localStorage.getItem(SEEN_KEY);
    const value = raw === null ? NaN : Number(raw);
    return Number.isFinite(value) ? value : null;
  } catch {
    return null;
  }
}

function writeSeen(id: number): void {
  try {
    window.localStorage.setItem(SEEN_KEY, String(id));
  } catch {
    // приватный режим: отметка доживёт до перезагрузки страницы
  }
}

export type NewResults = {
  items: AnalysisResult[];
  count: number;
  /** Отметить разбор прочитанным: всё, что старше него, из ленты уходит. */
  markSeen: (id: number) => void;
  markAllSeen: () => void;
};

/** Новые разборы: всё, что появилось в базе после отмеченного владельцем id.
 *
 *  Отметка живёт в `localStorage` — уведомление про игру, которая прошла разбор,
 *  не должно пропадать после перезагрузки. Первый заход историю новостью не
 *  считает: отметка ставится на самый свежий разбор. */
export function useNewResults(latestId: number | null): NewResults {
  const [seenId, setSeenId] = useState<number | null>(readSeen);
  const [feed, setFeed] = useState<{ items: AnalysisResult[]; total: number }>({ items: [], total: 0 });

  useEffect(() => {
    if (latestId === null) return;
    if (seenId === null) {
      writeSeen(latestId);
      setSeenId(latestId);
      return;
    }
    if (latestId <= seenId) {
      setFeed({ items: [], total: 0 });
      return;
    }
    let alive = true;
    void analysisApi
      .results(new URLSearchParams({ since_id: String(seenId), sort: "created", limit: String(FEED_LIMIT) }))
      .then((res) => {
        if (alive) setFeed({ items: res.items, total: res.total });
      })
      .catch(() => {
        if (alive) setFeed({ items: [], total: 0 });
      });
    return () => {
      alive = false;
    };
  }, [latestId, seenId]);

  const markSeen = useCallback(
    (id: number) => {
      const next = Math.max(seenId ?? 0, id);
      writeSeen(next);
      setSeenId(next);
    },
    [seenId]
  );

  const markAllSeen = useCallback(() => {
    if (latestId !== null) markSeen(latestId);
  }, [latestId, markSeen]);

  return { items: feed.items, count: feed.total, markSeen, markAllSeen };
}
