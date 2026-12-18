import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import { applyToolbarWidth } from "./ui/toolbar";

// The shared toolbar button width, measured again once the web font has loaded.
applyToolbarWidth();
void document.fonts?.ready.then(applyToolbarWidth);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
