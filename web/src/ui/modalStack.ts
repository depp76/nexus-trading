// The open windows, innermost last: Escape closes the top one only (a window opened from another --
// 입출금 추가 over 입출금 장부 -- used to close both, each having its own key listener). Pure,
// tested in modalStack.test.ts; ui/Modal.tsx holds the page's one stack.

export interface ModalStack {
  /** A window opened: returns the function that takes it off again (in any order). */
  push(close: () => void): () => void;
  /** Escape: the top window's close; false when none is open. */
  escape(): boolean;
  size(): number;
}

export function createModalStack(): ModalStack {
  const open: { close: () => void }[] = [];
  return {
    push(close) {
      const entry = { close };
      open.push(entry);
      return () => {
        const i = open.indexOf(entry);
        if (i >= 0) open.splice(i, 1);
      };
    },
    escape() {
      const top = open[open.length - 1];
      if (!top) return false;
      top.close();
      return true;
    },
    size: () => open.length,
  };
}
