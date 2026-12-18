// The Dashboard charts' numbers (ported from the desktop's ui/dashboard_charts.py): pure, so they are tested.

/** Won as 억 with one decimal ("3.5억"); "-" for none. */
export function eokText(won: number | null | undefined): string {
  return won === null || won === undefined ? "-" : `${(won / 1e8).toFixed(1)}억`;
}

/** The first index of `dates` (ISO, ascending) inside the last `months` months before the last date. */
export function windowStart(dates: string[], months: number): number {
  if (!dates.length) return 0;
  const last = new Date(`${dates[dates.length - 1]}T00:00:00Z`);
  const from = new Date(Date.UTC(last.getUTCFullYear(), last.getUTCMonth() - months, last.getUTCDate()));
  const iso = from.toISOString().slice(0, 10);
  const at = dates.findIndex((d) => d >= iso);
  return at < 0 ? 0 : at;
}

/** The withdrawn money of each week: the whole wealth less the securities accounts (never below 0). */
export function withdrawn(total: (number | null)[], securities: (number | null)[]): (number | null)[] {
  return total.map((t, i) => {
    const s = securities[i];
    return t === null || s === null || s === undefined ? null : Math.max(t - s, 0);
  });
}

/** An axis label for a week's date: "yy.mm". */
export function monthLabel(date: string): string {
  return `${date.slice(2, 4)}.${date.slice(5, 7)}`;
}
