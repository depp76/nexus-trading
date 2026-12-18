// Number texts and their colors as the desktop wrote them (src/services/asset_kpis.py
// fmt_amount / fmt_pct; the deleted desktop's ui/assets_tab.py, ui/history_table.py): Python's
// f"{v:,.0f}", f"{v:+,.0f}", f"{v:+.1f}%" and the PROFIT / LOSS rule of docs/ui.md 8.73
// (a color only when the value as shown is not 0).
import { LOSS, PROFIT } from "./theme";

/** f"{v:,.{digits}f}" */
export function fixed(v: number, digits = 0): string {
  return v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

/** f"{v:+,.{digits}f}": "+" for a value that is not negative, "-0" kept as Python prints it. */
export function signed(v: number, digits = 0): string {
  const text = fixed(v, digits);
  return text.startsWith("-") ? text : `+${text}`;
}

/** fmt_amount: won, or `usd` dollars ($12,345; a few hundred won short is $0, not -$0). "-" for none. */
export function fmtAmount(v: number | null | undefined, isSigned = false, usd = false): string {
  if (v === null || v === undefined) return "-";
  if (usd) {
    const whole = Math.round(v);
    const sign = isSigned ? (whole > 0 ? "+" : whole < 0 ? "-" : "") : whole < 0 ? "-" : "";
    return `${sign}$${fixed(Math.abs(whole))}`;
  }
  return isSigned ? signed(v) : fixed(v);
}

/** An amount put back into an input field: thousands commas and every decimal it has
 *  (fmtAmount rounds to the won, which an edit would then save). */
export function amountInput(v: number): string {
  return v.toLocaleString("en-US", { maximumFractionDigits: 10 });
}

/** fmt_pct: a ratio (0.123) as "+12.3%"; "-" for none. */
export function fmtPct(v: number | null | undefined): string {
  return v === null || v === undefined ? "-" : `${signed(v * 100, 1)}%`;
}

/** PROFIT above 0, LOSS below, nothing at 0 (or for no value). */
export function signColor(v: number | null | undefined): string | undefined {
  return v ? (v > 0 ? PROFIT : LOSS) : undefined;
}

/** An amount's color: by the amount rounded to the won, so "+0" stays plain (8.73). */
export function amountColor(v: number | null | undefined): string | undefined {
  return v === null || v === undefined ? undefined : signColor(Math.round(v));
}

/** A ratio's color: by the rate as shown, to 0.1%, so "+0.0%" stays plain (8.73). */
export function pctColor(v: number | null | undefined): string | undefined {
  return v === null || v === undefined ? undefined : signColor(Math.round(v * 1000) / 10);
}

/** The server's color names (services/asset_kpis.py "profit" / "loss") as theme colors. */
export function namedColor(name: string | null | undefined): string | undefined {
  return name === "profit" ? PROFIT : name === "loss" ? LOSS : undefined;
}

/** +1 / -1 / 0 as a theme color. */
export function signOf(sign: number): string | undefined {
  return sign > 0 ? PROFIT : sign < 0 ? LOSS : undefined;
}
