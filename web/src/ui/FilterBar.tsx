// The filter line (docs/ui.md 8.200; History's since 8.194): what narrows the table, right over it, in one shape on
// every tab -- "<what> · <undo link>", parts side by side. Universe's pinned 전략 신호 order is a part of it (its
// count of the rows a search or the 종목 filter left was, until 8.210).
export interface FilterItem {
  key: string;
  text: string;
  /** The undo link's word: 전체 보기, 고정 해제. */
  action: string;
  onAction: () => void;
  title?: string;
}

/** Drawn without a filter too, empty (docs/ui.md 8.212): a filter set or cleared leaves the table where it is. */
export default function FilterBar({ items }: { items: FilterItem[] }) {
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
