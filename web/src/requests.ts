// Which answers of a repeated request the page takes (code review/codex.md 2026-12-17): the
// rows are asked again at every notice, so answers can come back in another order than they
// were asked, or after the user has logged out. An answer is taken when no later request has
// been answered yet and no logout came between its request and its answer.

export interface Ticket {
  /** False once the user has logged out since the request was sent. */
  live(): boolean;
  /** True when the answer is to be used; it then outdates every earlier request. */
  take(): boolean;
}

export interface Gate {
  /** Call when a request is sent. */
  begin(): Ticket;
  /** A logout or a 401: every request under way is void. */
  reset(): void;
}

export function createGate(): Gate {
  let session = 0;
  let sent = 0;
  let taken = 0;
  return {
    begin() {
      const mySession = session;
      const mine = ++sent;
      const live = () => mySession === session;
      return {
        live,
        take() {
          if (!live() || mine < taken) return false;
          taken = mine;
          return true;
        },
      };
    },
    reset() { session += 1; },
  };
}
