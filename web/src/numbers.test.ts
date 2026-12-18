// The desktop's number texts (services/asset_kpis.py fmt_amount / fmt_pct) and the 8.73 color rule.
import { describe, expect, it } from "vitest";
import { amountColor, amountInput, fixed, fmtAmount, fmtPct, namedColor, pctColor, signed, signColor } from "./numbers";
import { LOSS, PROFIT } from "./theme";

describe("amounts", () => {
  it("writes won like f'{v:,.0f}' and f'{v:+,.0f}'", () => {
    expect(fmtAmount(1234567.4)).toBe("1,234,567");
    expect(fmtAmount(-1234.6)).toBe("-1,235");
    expect(fmtAmount(1234.6, true)).toBe("+1,235");
    expect(fmtAmount(0, true)).toBe("+0");
    expect(fmtAmount(-1234.6, true)).toBe("-1,235");
    expect(fmtAmount(null)).toBe("-");
    expect(fmtAmount(undefined, true)).toBe("-");
  });
  it("writes dollars without a -$0", () => {
    expect(fmtAmount(12345.4, false, true)).toBe("$12,345");
    expect(fmtAmount(-0.3, false, true)).toBe("$0");
    expect(fmtAmount(-12.6, false, true)).toBe("-$13");
    expect(fmtAmount(12.6, true, true)).toBe("+$13");
    expect(fmtAmount(0.2, true, true)).toBe("$0");
  });
  it("keeps the digits asked for", () => {
    expect(fixed(1234.5, 2)).toBe("1,234.50");
    expect(signed(0.04, 1)).toBe("+0.0");
    expect(signed(-12.34, 1)).toBe("-12.3");
  });
});

describe("rates", () => {
  it("writes a ratio like f'{v * 100:+.1f}%'", () => {
    expect(fmtPct(0.1234)).toBe("+12.3%");
    expect(fmtPct(-0.005)).toBe("-0.5%");
    expect(fmtPct(0)).toBe("+0.0%");
    expect(fmtPct(null)).toBe("-");
  });
});

describe("colors (docs/ui.md 8.73)", () => {
  it("colors by the sign", () => {
    expect(signColor(1)).toBe(PROFIT);
    expect(signColor(-1)).toBe(LOSS);
    expect(signColor(0)).toBeUndefined();
    expect(signColor(null)).toBeUndefined();
  });
  it("leaves a value shown as 0 plain", () => {
    expect(amountColor(0.4)).toBeUndefined();
    expect(amountColor(-0.6)).toBe(LOSS);
    expect(pctColor(0.0004)).toBeUndefined();
    expect(pctColor(0.0006)).toBe(PROFIT);
    expect(pctColor(-0.0006)).toBe(LOSS);
  });
  it("maps the server's names", () => {
    expect(namedColor("profit")).toBe(PROFIT);
    expect(namedColor("loss")).toBe(LOSS);
    expect(namedColor(null)).toBeUndefined();
  });
});

describe("amountInput", () => {
  it("keeps the decimals an amount has", () => {
    expect(amountInput(1234567)).toBe("1,234,567");
    expect(amountInput(1234.5)).toBe("1,234.5");
    expect(amountInput(-12.25)).toBe("-12.25");
  });
});
