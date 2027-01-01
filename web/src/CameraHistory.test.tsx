import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CameraHistory } from "./CameraHistory";
import type { Camera, CameraAnalysis, Job } from "./types";

const cameras: Camera[] = [
  { camera_id: "00", name: "Front yard", source: null, has_mask: false },
  { camera_id: "01", name: "Garage", source: null, has_mask: false },
];
const item: CameraAnalysis = {
  id: "saved", kind: "image", source: "yard/NVR_00_20261101060000.jpg",
  folder: "yard", captured_at: "20261101060000", created_at: "2026-11-01T04:00:01Z",
  status: "completed", progress: 1, stage: "completed", error: null, snapshots: 3,
  has_video: true,
};
const failed: CameraAnalysis = {
  ...item, id: "failed", captured_at: "20261101055900", status: "failed",
  source: "driveway/NVR_00_20261101055900.jpg", folder: "driveway",
  error: "Could not decode the picture", has_video: false, snapshots: 0,
};
const job: Job = { ...item, reference: null, result: null };
const mockFetch = vi.fn<typeof fetch>();
const select = vi.fn();
const changeCamera = vi.fn();
const props = { cameras, camera: "00", onSelect: select, onCameraChange: changeCamera };

function response(data: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json" },
  }));
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", mockFetch);
  mockFetch.mockImplementation(input => String(input).startsWith("/api/jobs/")
    ? response(job) : response({ items: [item, failed], next_cursor: null }));
});

afterEach(() => {
  vi.unstubAllGlobals();
  mockFetch.mockReset();
  select.mockReset();
  changeCamera.mockReset();
});

describe("per-camera analysis history", () => {
  it("uses friendly names and shows retained static/failed analyses without loading media", async () => {
    const view = render(<CameraHistory {...props} retentionEnabled />);
    expect(screen.getByRole("combobox", { name: "Camera" })).toHaveValue("00");
    expect(screen.getByRole("option", { name: "Front yard (Camera 00)" })).toBeInTheDocument();
    expect(await screen.findByText("2026-11-01 06:00:00")).toBeInTheDocument();
    expect(screen.getByText("3 snapshots")).toBeInTheDocument();
    expect(screen.getByText("Video available")).toBeInTheDocument();
    expect(screen.getByText("Could not decode the picture")).toBeInTheDocument();
    expect(screen.getByText(/driveway · NVR_00/)).toBeInTheDocument();
    expect(screen.getByText(/All retained analyses loaded/)).toBeInTheDocument();
    expect(view.container.querySelectorAll("img, video")).toHaveLength(0);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByRole("combobox", { name: "Camera" }), { target: { value: "01" } });
    expect(changeCamera).toHaveBeenCalledWith("01");
  });

  it("opens the saved job using GET without submitting another analysis", async () => {
    render(<CameraHistory {...props} />);
    fireEvent.click(await screen.findByRole("button", {
      name: "Open image analysis at 2026-11-01 06:00:00 (completed)",
    }));
    await waitFor(() => expect(select).toHaveBeenCalledWith(job));
    expect(mockFetch).toHaveBeenCalledWith("/api/jobs/saved", expect.objectContaining({
      signal: expect.any(AbortSignal),
    }));
    expect(mockFetch.mock.calls.every(([, options]) => !options?.method)).toBe(true);
  });

  it("appends older pages, retries failed pages and refreshes from the beginning", async () => {
    let olderRequests = 0;
    let firstRequests = 0;
    const older = { ...item, id: "older", captured_at: "20261101055800" };
    const newer = { ...item, id: "newer", captured_at: "20261101060100" };
    mockFetch.mockImplementation(input => {
      const query = new URL(String(input), "http://localhost").searchParams;
      if (query.has("cursor")) {
        expect(query.get("cursor")).toBe("older==");
        return ++olderRequests === 1
          ? response({ detail: "History temporarily unavailable" }, 500)
          : response({ items: [older], next_cursor: null });
      }
      return response(++firstRequests === 1
        ? { items: [item, failed], next_cursor: "older==" }
        : { items: [newer], next_cursor: null });
    });
    render(<CameraHistory {...props} />);
    fireEvent.click(await screen.findByRole("button", { name: "Load more analyses" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("History temporarily unavailable");
    expect(screen.getByText("2026-11-01 06:00:00")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load more analyses" }));
    expect(await screen.findByText("2026-11-01 05:58:00")).toBeInTheDocument();
    expect(screen.getByText(/3 analyses shown/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh analyses" }));
    expect(await screen.findByText("2026-11-01 06:01:00")).toBeInTheDocument();
    expect(screen.queryByText("2026-11-01 05:58:00")).not.toBeInTheDocument();
    expect(screen.getByText(/1 analysis shown/)).toBeInTheDocument();
  });

  it("reports loading errors rather than pretending the history is empty", async () => {
    mockFetch.mockImplementationOnce(() => response({ detail: "Cannot load history" }, 500));
    render(<CameraHistory {...props} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot load history");
    expect(screen.queryByText("No retained analyses for this camera.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry loading analyses" }));
    expect(await screen.findByText("2026-11-01 06:00:00")).toBeInTheDocument();
  });

  it("reports an expired saved job without changing the viewer", async () => {
    mockFetch.mockImplementation(input => String(input).startsWith("/api/jobs/")
      ? response({ detail: "Analysis expired" }, 404)
      : response({ items: [item], next_cursor: null }));
    render(<CameraHistory {...props} />);
    fireEvent.click(await screen.findByRole("button", { name: /Open image analysis at/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Analysis expired");
    expect(select).not.toHaveBeenCalled();
  });

  it("ignores late replies from the previous camera", async () => {
    let resolveOld!: (response: Response) => void;
    mockFetch.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
      .mockImplementation(() => response({
        items: [{ ...item, id: "garage", captured_at: "20261101060200" }], next_cursor: null,
      }));
    const view = render(<CameraHistory {...props} />);
    const options = mockFetch.mock.calls[0][1]!;
    view.rerender(<CameraHistory {...props} camera="01" />);
    expect(options.signal?.aborted).toBe(true);
    expect(await screen.findByText("2026-11-01 06:02:00")).toBeInTheDocument();
    await act(async () => resolveOld(await response({ items: [item], next_cursor: "old-page" })));
    expect(screen.queryByText("2026-11-01 06:00:00")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load more analyses" })).not.toBeInTheDocument();
  });
});
