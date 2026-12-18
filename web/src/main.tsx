import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import ErrorBoundary from "./ui/ErrorBoundary";
import "./styles.css";
import { fontGate, startFontGate } from "./ui/fonts";
import { applyToolbarWidth } from "./ui/toolbar";

// The shared toolbar button width, measured again once the web font has loaded (both weights the
// buttons use: a face not yet loaded would be measured in the fallback font); the charts wait for the
// same gate (ui/fonts.ts).
applyToolbarWidth();
fontGate.subscribe(applyToolbarWidth);
startFontGate();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary label="Nexus Trading">
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
