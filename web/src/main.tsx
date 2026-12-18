import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import { applyToolbarWidth } from "./ui/toolbar";

// The shared toolbar button width, measured again once the web font has loaded (both weights the
// buttons use: a face not yet loaded would be measured in the fallback font).
applyToolbarWidth();
void Promise.all(["400 9pt Pretendard", "600 9pt Pretendard"].map((f) => document.fonts?.load(f)))
  .then(applyToolbarWidth, () => undefined);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
