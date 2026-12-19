import { describe, expect, it } from "vitest";
import { ApiError, LoginRequired } from "../api";
import { lockoutSeconds, loginErrorText } from "./login";

describe("loginErrorText", () => {
  it("names a wrong password", () => {
    expect(loginErrorText(new LoginRequired())).toBe("비밀번호가 맞지 않습니다");
  });
  it("names the lockout and its seconds", () => {
    const e = new ApiError(429, "too many wrong passwords: try again in 812 s");
    expect(lockoutSeconds(e.message)).toBe(812);
    expect(loginErrorText(e)).toBe("비밀번호를 여러 번 틀려 잠시 잠겼습니다 (812초 뒤 다시)");
  });
  it("names the lockout without seconds", () => {
    expect(lockoutSeconds("429 Too Many Requests")).toBeNull();
    expect(loginErrorText(new ApiError(429, "429 Too Many Requests"))).toContain("잠시 뒤 다시 시도하세요");
  });
  it("is the server for anything else", () => {
    expect(loginErrorText(new ApiError(502, "502 Bad Gateway"))).toBe("서버에 연결하지 못했습니다 (502 Bad Gateway)");
  });
});
