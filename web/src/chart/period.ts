// The MA chart's period buttons: where a "1개월" ... "10년" view starts. Calendar arithmetic on
// the ISO text itself, so the answer does not depend on the browser's time zone, and the day is
// held to the target month's last one: Date.setMonth turned 03-31 minus one month into "02-31"
// = 03-03 and left out the bars of 03-02 (code review/codex.md 2026-12-17).

function daysInMonth(year: number, month: number): number {
  if (month === 2) return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0 ? 29 : 28;
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/** The day `months` months before `iso` ("YYYY-MM-DD"): the same day of that month, or its last. */
export function monthsBefore(iso: string, months: number): string {
  const [y, m, d] = iso.slice(0, 10).split("-").map(Number);
  const total = y * 12 + (m - 1) - months;
  const year = Math.floor(total / 12);
  const month = total - year * 12 + 1;
  const day = Math.min(d, daysInMonth(year, month));
  return `${String(year).padStart(4, "0")}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

/** The index of the first date within `months` of the last one (0 for all). */
export function startIndex(dates: string[], months: number | null): number {
  if (!months || dates.length === 0) return 0;
  const from = monthsBefore(dates[dates.length - 1], months);
  const i = dates.findIndex((d) => d >= from);
  return i < 0 ? 0 : i;
}
