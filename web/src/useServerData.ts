// One server resource a page shows: fetched when the page opens and again whenever `key`
// changes (the WebSocket notice that says the server has something new). Answers are taken
// in the order the requests were sent (requests.ts), a 401 asks for the login, and a failed
// request keeps what is shown, says why and is tried again every RETRY_MS (a page whose key never
// changes -- the Strategy tab's meta -- would otherwise show the error until the page is reloaded).
import { useCallback, useEffect, useRef, useState } from "react";
import { errorText, LoginRequired } from "./api";
import { createGate } from "./requests";

/** A failed request is asked again after this long, for as long as it fails. */
export const RETRY_MS = 10_000;

export interface ServerData<T> {
  data: T | null;
  /** Why the last request failed; "" when it did not. */
  error: string;
  reload: () => Promise<void>;
}

export function useServerData<T>(fetcher: () => Promise<T>, key: string, onLoginRequired: () => void): ServerData<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [failures, setFailures] = useState(0);   // in a row; each one arms the next retry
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
      setFailures(0);
    } catch (e) {
      if (!ticket.live()) return;
      if (e instanceof LoginRequired) { onLoginRequired(); return; }
      if (!ticket.take()) return;
      setError(errorText(e));
      setFailures((n) => n + 1);
    }
  }, [gate, onLoginRequired]);
  useEffect(() => { void reload(); }, [reload, key]);
  useEffect(() => {
    if (!failures) return;
    const timer = window.setTimeout(() => void reload(), RETRY_MS);
    return () => window.clearTimeout(timer);
  }, [failures, reload]);
  // The page is gone (a logout unmounts every tab): a late answer is dropped.
  useEffect(() => () => gate.reset(), [gate]);
  return { data, error, reload };
}

/** A notice as the key of useServerData: any change of it asks again. */
export function noticeKey(notice: unknown): string {
  return notice ? JSON.stringify(notice) : "";
}
