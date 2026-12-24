// The nightly news-title collection's switch and last run in the 계정 menu (server/news_state.py, the "news"
// notice; docs/ui.md 8.228).
import type { Notice } from "../api";

interface LastRun { mark: string; status: string; ended_at: string | null; stocks: number; new_titles: number; waiting: number }

interface Labels { running: boolean; status: string; labelled: number; waiting: number; weeks_waiting?: number }

const STATUS: Record<string, string> = {
  done: "완료", partial: "일부 남음", stopped: "중단됨", cancelled: "멈춤", failed: "실패", running: "중단됨",
};

/** "12-23" of the night, on Korea's clock (news.db keeps UTC). */
function nightOf(mark: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit" })
    .formatToParts(new Date(mark));
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${get("month")}-${get("day")}`;
}

/** Whether it is on; null until the server has said so (an older one never does). */
export function newsOn(notice: Notice | undefined): boolean | null {
  return typeof notice?.enabled === "boolean" ? notice.enabled : null;
}

/** The line under the switch: what is going on, else the last night and when the next one is. */
export function newsLine(notice: Notice | undefined): string {
  if (!notice) return "";
  if (notice.running) return notice.enabled ? "지금 수집 중" : "멈추는 중";
  const labels = notice.labels as Labels | null | undefined;
  if (labels?.running && labels.weeks_waiting) return `AI 묶는 중 · 남은 주 ${labels.weeks_waiting.toLocaleString("ko-KR")}건`;
  if (labels?.running && !labels.waiting) return "AI 분류 중";
  if (labels?.running) return `AI 분류 중 · 남은 제목 ${labels.waiting.toLocaleString("ko-KR")}건`;
  const last = notice.last_run as LastRun | null | undefined;
  const parts = [];
  if (notice.error) parts.push(notice.error === "disabled" ? "이 서버는 KIS를 쓰지 않음" : `실패 (${String(notice.error)})`);
  else if (last) parts.push(`${nightOf(last.mark)} ${STATUS[last.status] ?? last.status} · 새 제목 ${last.new_titles.toLocaleString("ko-KR")}건`);
  if (labels && (labels.status === "unavailable" || labels.status === "failed")) parts.push("AI 분류 실패");
  parts.push(notice.enabled ? "매일 01:00 수집" : "꺼짐");
  return parts.join(" · ");
}
