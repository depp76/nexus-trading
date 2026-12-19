// The login form's failure line (code review/gemini.md 2026-12-19): a wrong password, the server's lockout after five
// wrong ones (server/app.py: 429 "too many wrong passwords: try again in N s"), or no server at all.
import { ApiError, errorText, LoginRequired } from "../api";

/** The seconds a 429's message names, or null when it names none. */
export function lockoutSeconds(message: string): number | null {
  const m = /try again in (\d+)\s*s/.exec(message);
  return m ? Number(m[1]) : null;
}

/** The login failure as one Korean line. */
export function loginErrorText(e: unknown): string {
  if (e instanceof LoginRequired) return "비밀번호가 맞지 않습니다";
  if (e instanceof ApiError && e.status === 429) {
    const s = lockoutSeconds(e.message);
    return s === null ? "비밀번호를 여러 번 틀려 잠시 잠겼습니다. 잠시 뒤 다시 시도하세요"
      : `비밀번호를 여러 번 틀려 잠시 잠겼습니다 (${s}초 뒤 다시)`;
  }
  // Anything else (the server down, a proxy's 502) is not the password.
  return `서버에 연결하지 못했습니다 (${errorText(e)})`;
}
