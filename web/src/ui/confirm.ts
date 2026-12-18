// The app's confirmation windows (docs/ui.md 8.197): pure parts of ui/ConfirmDialog.tsx.

/** What a key does in a confirmation window: Esc cancels; Enter does nothing unless a button has the focus
 *  (8.17 "기본 버튼 없음": no default button -- a stray Enter never deletes or overwrites); the rest as usual. */
export function confirmKey(key: string, onButton: boolean): "cancel" | "swallow" | "pass" {
  if (key === "Escape") return "cancel";
  if (key === "Enter" && !onButton) return "swallow";
  return "pass";
}

/** The confirming button's look: a risky action in the warning colour's border, never the primary fill. */
export function confirmButtonClass(danger: boolean): string {
  return danger ? "warn" : "primary";
}
