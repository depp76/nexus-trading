// The Universe's 목록에서 제거 wording (docs/ui.md 8.186, docs/Nexus_Trading_Tab_UX_Review.md G5 · U3): the window
// names the action, the stock by name and code, and that the trade records stay.

/** 을 / 를 after `word`: by the last Hangul syllable's final consonant; "을(를)" when it does not end in Hangul. */
export function objectParticle(word: string): string {
  const code = word.trim().codePointAt(word.trim().length - 1) ?? 0;
  if (code < 0xac00 || code > 0xd7a3) return "을(를)";
  return (code - 0xac00) % 28 ? "을" : "를";
}

/** '삼성전자(005930)': the name with the code, the code alone when there is no name. */
export function stockLabel(row: { ticker: string; name?: string }): string {
  const name = (row.name ?? "").trim();
  return name && name !== row.ticker ? `${name}(${row.ticker})` : row.ticker;
}

/** The particle follows the name ('삼성전자(005930)를'); a code alone takes 을(를). */
function particleFor(row: { ticker: string; name?: string }): string {
  const name = (row.name ?? "").trim();
  return name && name !== row.ticker ? objectParticle(name) : "을(를)";
}

export function removeConfirmText(row: { ticker: string; name?: string }): string {
  return `${stockLabel(row)}${particleFor(row)} 목록에서 제거합니다. 거래 기록은 지워지지 않습니다.`;
}

export function removedText(row: { ticker: string; name?: string }): string {
  return `${stockLabel(row)}${particleFor(row)} 목록에서 제거했습니다.`;
}

export function removeFailedText(row: { ticker: string; name?: string }): string {
  return `${stockLabel(row)}${particleFor(row)} 제거하지 못했습니다`;
}
