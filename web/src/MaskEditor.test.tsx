import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MaskEditor } from "./MaskEditor";

const mockFetch = vi.fn<typeof fetch>();
let failImage = false;

beforeEach(() => {
  failImage = false;
  vi.stubGlobal("fetch", mockFetch);
  vi.stubGlobal("Image", class {
    naturalWidth = 1200;
    naturalHeight = 720;
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    set src(value: string) {
      if (value) queueMicrotask(() => failImage ? this.onerror?.() : this.onload?.());
    }
  });
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.setAttribute("open", ""); } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.removeAttribute("open"); } },
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals(); mockFetch.mockReset();
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
});

describe("mask editor loading safeguards", () => {
  it("does not allow painting over a saved mask that failed to load, and offers a retry", async () => {
    mockFetch.mockImplementation(() => Promise.resolve(new Response("", { status: 500 })));
    render(<MaskEditor camera="00" source="NVR_00_20261030080020.jpg"
      onClose={vi.fn()} onSaved={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to load saved mask");
    expect(screen.getByRole("button", { name: "Paint" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save mask" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Retry loading" }));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(2));
    expect(mockFetch).toHaveBeenCalledWith(
      "/api/masks/00", expect.objectContaining({ cache: "no-store" }),
    );
  });

  it("reports a missing source image rather than opening a blank editable canvas", async () => {
    failImage = true;
    mockFetch.mockImplementation(() => Promise.resolve(new Response("", { status: 404 })));
    render(<MaskEditor camera="00" source="missing.jpg" onClose={vi.fn()} onSaved={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to load the image");
    expect(screen.getByRole("button", { name: "Save mask" })).toBeDisabled();
  });

  it("allows cancellation of a failed load without saving or deleting anything", async () => {
    const close = vi.fn();
    const saved = vi.fn();
    mockFetch.mockImplementation(() => Promise.resolve(new Response("", { status: 500 })));
    render(<MaskEditor camera="00" source="missing.jpg" onClose={close} onSaved={saved} />);
    await screen.findByRole("alert");
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(close).toHaveBeenCalledOnce();
    expect(saved).not.toHaveBeenCalled();
    expect(mockFetch.mock.calls.every(([, options]) => !options?.method)).toBe(true);
  });
});
