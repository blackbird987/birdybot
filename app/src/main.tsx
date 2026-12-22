import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { fixtureData } from "../fixtures/client";
import { MAIN_THREAD, ODD_THREAD } from "../fixtures/home";
import { App } from "./app";
import "./index.css";
import { DataContext } from "./lib/data";

// The screens put you back where you were, they know when their content is in.
history.scrollRestoration = "manual";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <DataContext value={fixtureData}>
      <App mainThread={MAIN_THREAD} oddThread={ODD_THREAD} />
    </DataContext>
  </StrictMode>,
);
