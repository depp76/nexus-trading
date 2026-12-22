// The 뉴스 tab's data (GET /api/news, services/news_view.py) and its wording (docs/ui.md 8.230).

export interface NewsTitle { id: string; at: string; outlet: string; title: string }
export interface NewsGroup { disclosure: boolean; folded: string; outlets: number; count: number; titles: NewsTitle[] }
export interface NewsWeek { start: string; end: string; more: number; folded: number; groups: NewsGroup[] }
export interface StockNews {
  status: "ok" | "none";
  message?: string;
  name?: string; code?: string; total?: number; since?: string; until?: string;
  missing?: [string, string][];
  dropped?: [string, number][];
  folded?: [string, number][];
  weeks?: NewsWeek[];
}

const num = (n: number) => n.toLocaleString("ko-KR");
const md = (day: string) => day.slice(5);

/** "제목 11,656건 중 127묶음 · 09-23 ~ 12-22 10:45 수집". */
export function newsBasis(news: StockNews): string {
  const shown = (news.weeks ?? []).reduce((n, w) => n + w.groups.length, 0);
  return `제목 ${num(news.total ?? 0)}건 중 ${num(shown)}묶음 · ${md(news.since ?? "")} ~ ${md(news.until ?? "")} 수집`;
}

/** What the rules left out and what they folded, for the basis line's tooltip. */
export function droppedText(news: StockNews): string {
  const part = (head: string, rows: [string, number][] | undefined, unit: string) =>
    rows?.length ? [[head, ...rows.map(([why, n]) => `${why} ${num(n)}${unit}`)].join("\n")] : [];
  return [...part("제외한 제목", news.dropped, "건"), ...part("접은 묶음 (전체에서 보임)", news.folded, "묶음")].join("\n\n");
}

/** The part not collected yet, "" when there is none. */
export function missingText(news: StockNews): string {
  const parts = (news.missing ?? []).map(([a, b]) => `${md(a)} ~ ${md(b)}`);
  return parts.length ? `일부 기간 수집 중: ${parts.join(", ")}` : "";
}

/** "12-21 ~ 12-27", and how many groups the weekly limit hides and the rules folded. */
export function weekText(week: NewsWeek): string {
  return `${md(week.start)} ~ ${md(week.end)}${week.more ? ` · 외 ${num(week.more)}묶음` : ""}${week.folded ? ` · 접음 ${num(week.folded)}묶음` : ""}`;
}

/** The narrow first word of a row: 공시, 기사, or why the row is folded (전체 only). */
export function kindText(group: NewsGroup): string {
  return group.disclosure ? "공시" : group.folded || "기사";
}

/** "언론사 7곳" of an article told more than once, "" of one title. */
export function outletsText(group: NewsGroup): string {
  return group.outlets > 1 ? `언론사 ${group.outlets}곳` : group.titles[0]?.outlet ?? "";
}

/** KIS gives titles without a link: the title's news search, opened only when pressed. */
export function searchUrl(title: string): string {
  return `https://search.naver.com/search.naver?where=news&query=${encodeURIComponent(title)}`;
}
