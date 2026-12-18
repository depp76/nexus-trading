// The filter line (docs/ui.md 8.200; History's since 8.194): what narrows the table, right over it, in one shape on
// every tab -- "<what> · <undo link>", parts side by side. Universe's pinned 전략 신호 order and its count of the rows
// a search or the 종목 filter left are parts of it.
export interface FilterItem {
  key: string;
  text: string;
  /** The undo link's word: 전체 보기, 고정 해제, 조건 지우기. */
  action: string;
  onAction: () => void;
  title?: string;
}

/** `표시 12 / 전체 300개`: the rows shown of the rows there are. */
export function countText(shown: number, total: number): string {
  return `표시 ${shown.toLocaleString()} / 전체 ${total.toLocaleString()}개`;
}

export default function FilterBar({ items }: { items: FilterItem[] }) {
  if (!items.length) return null;
  return (
    <div className="filter-line" role="status">
      {items.map((f) => (
        <span key={f.key} className="filter-part" title={f.title}>
          <span>{f.text}</span>
          <span className="faint">·</span>
          <button className="link" onClick={f.onAction}>{f.action}</button>
        </span>
      ))}
    </div>
  );
}
