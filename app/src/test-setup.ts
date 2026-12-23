import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// For the same reason as `testTimeout` in vite.config.ts.
configure({ asyncUtilTimeout: 10_000 });
afterEach(cleanup);

// jsdom knows the element, but not how to open or close it. The contract test runs without a page.
if (typeof HTMLDialogElement !== "undefined") {
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) {
    this.open = false;
    this.dispatchEvent(new Event("close"));
  };
}
