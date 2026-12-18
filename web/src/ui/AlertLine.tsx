// The alert line (docs/ui.md 8.200; Total Asset's since 8.188): what needs a look, under the toolbar, in one shape on
// every tab -- "! <what> [<action>] · <what> [<action>]". Progress and outcomes (done, saved, computing) stay in the
// footer. `inline` draws it inside a line of its own (the Dashboard's section heads), not as a line under the toolbar.
export interface AlertItem {
  key: string;
  text: string;
  /** The link's word, e.g. 검토; none: the line only says it (the server is already retrying). */
  action?: string;
  onAction?: () => void;
  title?: string;
  disabled?: boolean;
}

export default function AlertLine({ items, inline = false }: { items: AlertItem[]; inline?: boolean }) {
  const shown = items.filter((a) => a.text);
  if (!shown.length) return null;
  const Tag = inline ? "span" : "div";
  return (
    <Tag className={inline ? "alert-line inline" : "alert-line"} role="status">
      <span className="alert-mark">!</span>
      {shown.map((a, i) => (
        <span key={a.key} className="alert-part" title={a.title}>
          {i > 0 && <span className="alert-sep">·</span>}
          <span className="alert-text">{a.text}</span>
          {a.action && a.onAction && (
            <button className="link" disabled={a.disabled} onClick={a.onAction}>[{a.action}]</button>
          )}
        </span>
      ))}
    </Tag>
  );
}
