import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// For the same reason as `testTimeout` in vite.config.ts.
configure({ asyncUtilTimeout: 10_000 });
afterEach(cleanup);
