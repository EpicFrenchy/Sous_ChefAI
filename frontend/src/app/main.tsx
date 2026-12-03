import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { installAudioUnlock } from "./audio/context";
import "./styles/base.css";
import "./styles/app.css";

// Browsers keep audio off until a tap; turn it on at the first one, anywhere.
installAudioUnlock();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
