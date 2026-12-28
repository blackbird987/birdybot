import { act, cleanup, configure, getConfig } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";
import { phone } from "./test-media";

// For the same reason as `testTimeout` in vite.config.ts.
configure({ asyncUtilTimeout: 10_000 });
// What a `find` or `waitFor` waited for can be on the page a moment before React runs
// its effects, and a click in between misses what they listen to.
const { asyncWrapper } = getConfig();
configure({
  asyncWrapper: async (wait) => {
    const result = await asyncWrapper(wait);
    await act(async () => {});
    return result;
  },
});
afterEach(cleanup);
// The contract test runs without a page.
if (typeof window !== "undefined") beforeEach(phone);

// Vitest has these for the browser of a test, and they can't read the blobs of jsdom.
URL.createObjectURL = () => "blob:test";
URL.revokeObjectURL = () => {};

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
