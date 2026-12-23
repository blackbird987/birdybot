import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { fixtureData } from "../fixtures/client";
import { App } from "./app";
import "./index.css";
import { DataContext } from "./lib/data";

// The pages put you back where you were, they know when their content is in.
history.scrollRestoration = "manual";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <DataContext value={fixtureData}>
      <App />
    </DataContext>
  </StrictMode>,
);
