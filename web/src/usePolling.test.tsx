import { act, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { usePolling } from "./usePolling";

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
});

it("resumes hidden-page polling without overlapping and aborts on unmount", async () => {
  vi.useFakeTimers();
  Object.defineProperty(document, "hidden", { configurable: true, value: true });
  const load = vi.fn().mockResolvedValue(undefined);
  function Probe() { usePolling(load, 1000); return null; }
  const view = render(<Probe />);
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(load).not.toHaveBeenCalled();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
  expect(load).toHaveBeenCalledTimes(1);
  await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
  expect(load).toHaveBeenCalledTimes(2);
  const signal = load.mock.calls[1][0] as AbortSignal;
  view.unmount();
  expect(signal.aborted).toBe(true);
  await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
  expect(load).toHaveBeenCalledTimes(2);
});
