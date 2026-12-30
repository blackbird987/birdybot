import { type ReactNode, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app";
import "./index.css";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { listenForInstall } from "./lib/install";
import { createDevice, LoginContext } from "./lib/login";
import { startWorker } from "./lib/notifications";

// The pages put you back where you were, they know when their content is in.
history.scrollRestoration = "manual";
listenForInstall();

/** The bot's own data, or made-up sessions at `/?sample`: those need no bot and no login. */
async function source(app: ReactNode): Promise<ReactNode> {
  if (new URLSearchParams(window.location.search).has("sample")) {
    const { fixtureData } = await import("../fixtures/client");
    return <DataContext value={fixtureData}>{app}</DataContext>;
  }
  const { data, login } = createClient(createDevice());
  startWorker(login.device);
  return (
    <LoginContext value={login}>
      <DataContext value={data}>{app}</DataContext>
    </LoginContext>
  );
}

const root = createRoot(document.getElementById("root")!);
root.render(<StrictMode>{await source(<App />)}</StrictMode>);
