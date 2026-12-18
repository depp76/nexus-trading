// The toolbar's menu buttons (docs/ui.md 8.189, docs/Nexus_Trading_Tab_UX_Review.md G2 · H1): one button of the shared
// toolbar width opens a list of choices, each group picked at once. Pure parts: the items, the keyboard's moves.

/** The mark after a menu button's label (the review's ∨, drawn as the triangle of docs/Nexus_Tab_Toolbars.png). */
export const MENU_MARK = "▾";

export interface MenuItem { key: string; label: string; checked: boolean }
export interface MenuGroup { label?: string; items: MenuItem[] }

export function flatItems(groups: MenuGroup[]): MenuItem[] {
  return groups.flatMap((g) => g.items);
}

/** Where the focus starts when the menu opens: the first checked item, else the first. */
export function startIndex(groups: MenuGroup[]): number {
  return Math.max(0, flatItems(groups).findIndex((i) => i.checked));
}

/** The focus after `key` (↑ ↓ wrap around, Home / End); `cur` for any other key. */
export function nextIndex(cur: number, count: number, key: string): number {
  if (count <= 0) return 0;
  if (key === "ArrowDown") return (cur + 1) % count;
  if (key === "ArrowUp") return (cur - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return cur;
}

/** `종목: 전체 ▾`: the button shows what is chosen, then the menu mark. */
export function menuLabel(text: string): string {
  return `${text} ${MENU_MARK}`;
}
