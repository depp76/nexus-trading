// Times in the server's zone. The server (the Mac mini) writes naive Korean times
// ("2026-12-18T10:04:31"); the browser may be anywhere, so they are read as +09:00 and the
// day is the day in Seoul. Pure, tested in time.test.ts.

const SEOUL = "Asia/Seoul";

/** Today in Seoul as "YYYY-MM-DD". */
export function todayKst(now: Date = new Date()): string {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: SEOUL, year: "numeric", month: "2-digit", day: "2-digit" })
    .formatToParts(now);
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${get("year")}-${get("month")}-${get("day")}`;
}

/** A server time as an instant: a naive time is Korean (+09:00); one with its own offset or "Z" is kept. */
export function parseServerTime(text: string): Date {
  let t = text.trim().replace(" ", "T");
  // Milliseconds to three digits (Date.parse's form): ".5" -> ".500", ".123456" -> ".123".
  t = t.replace(/\.(\d+)/, (_, f: string) => `.${f.padEnd(3, "0").slice(0, 3)}`);
  if (!/(Z|[+-]\d{2}:?\d{2})$/.test(t)) t += "+09:00";
  return new Date(t);
}
