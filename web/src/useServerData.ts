// One server resource a page shows: fetched when the page opens and again whenever `key`
// changes (the WebSocket notice that says the server has something new). Answers are taken
// in the order the requests were sent (requests.ts), a 401 asks for the login, and a failed
// request keeps what is shown and says why.
import { useCallback, useEffect, useRef, useState } from "react";
import { LoginRequired } from "./api";
import { createGate } from "./requests";

export interface ServerData<T> {
  data: T | null;
  /** Why the last request failed; "" when it did not. */
  error: string;
  reload: () => Promise<void>;
}

export function useServerData<T>(fetcher: () => Promise<T>, key: string, onLoginRequired: () => void): ServerData<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const gate = useRef(createGate()).current;
  const fetchRef = useRef(fetcher);
  fetchRef.current = fetcher;
  const reload = useCallback(async () => {
    const ticket = gate.begin();
    try {
      const got = await fetchRef.current();
      if (!ticket.take()) return;
      setData(got);
      setError("");
    } catch (e) {
      if (!ticket.live()) return;
      if (e instanceof LoginRequired) { onLoginRequired(); return; }
      if (!ticket.take()) return;
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [gate, onLoginRequired]);
  useEffect(() => { void reload(); }, [reload, key]);
  // The page is gone (a tab switch, a logout): a late answer is dropped.
  useEffect(() => () => gate.reset(), [gate]);
  return { data, error, reload };
}

/** A notice as the key of useServerData: any change of it asks again. */
export function noticeKey(notice: unknown): string {
  return notice ? JSON.stringify(notice) : "";
}
