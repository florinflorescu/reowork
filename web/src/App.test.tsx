import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "./App";

function response(data: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json" },
  }));
}

const entries = [
  { name: "camera", path: "camera", kind: "directory", size: 0 },
  { name: "before.jpg", path: "before.jpg", kind: "image", size: 100 },
  { name: "after.jpg", path: "after.jpg", kind: "image", size: 100 },
  { name: "clip.mp4", path: "clip.mp4", kind: "video", size: 200 },
];

const mockFetch = vi.fn<typeof fetch>();
const snapshots = [
  "NVR_00_20261030112400.jpg", "NVR_00_20261030112430.jpg", "NVR_00_20261030112600.jpg",
];
const comparison = (kind: "moved" | "unchanged") => ({
  changes: [{ kind, label: "person", before: null, after: null,
    displacement: kind === "moved" ? [20, 0] : [0, 0] }],
  motion_regions: [], reference_size: [300, 200], current_size: [300, 200],
});
const investigationJob = {
  id: "investigation", kind: "image", source: snapshots[2], reference: snapshots[1],
  status: "completed", progress: 1, stage: "completed", error: null,
  created_at: "2026-10-30T09:26:01Z",
  result: {
    detections: [], tracks: [], comparison: comparison("unchanged"),
    investigation: {
      window_seconds: 120, window_start: "20261030112400", captured_at: "20261030112600",
      snapshots: snapshots.map(source => ({
        source, captured_at: source.slice(7, 21), detections: [],
      })),
      steps: [1, 2].map(index => ({
        source: snapshots[index], reference: snapshots[index - 1],
        captured_at: snapshots[index].slice(7, 21),
        comparison: comparison(index === 1 ? "moved" : "unchanged"),
        artifact: `lookback-${index}`,
      })),
    },
  },
};
vi.mock("./MaskEditor", () => ({
  MaskEditor: ({ camera, source, onClose, onSaved }: {
    camera: string; source: string; onClose: () => void; onSaved: () => void;
  }) => <section role="dialog" aria-label="Mask editor">
    <p>Editing {camera}: {source}</p>
    <button onClick={onClose}>Cancel editor</button>
    <button onClick={onSaved}>Save editor</button>
  </section>,
}));

beforeEach(() => {
  vi.stubGlobal("fetch", mockFetch);
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  mockFetch.mockImplementation((input) => {
    const url = String(input);
    if (url === "/api/config") return response({
      workspace: "courtyard", watch_enabled: false, analyze_videos: true,
    });
    if (url === "/api/jobs?summary=true") return response([]);
    if (url === "/api/cameras") return response([]);
    if (url.startsWith("/api/detections?")) return response([]);
    if (url.startsWith("/api/tree")) return response({ entries });
    return response({
      id: "job-1", kind: "image", source: "before.jpg", reference: null,
      status: "queued", progress: 0, stage: "queued", result: null,
    });
  });
});

afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); mockFetch.mockReset(); });

describe("media workspace", () => {
  it("does not fetch or poll library reports and files while the library is closed", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })));
    render(<App />);
    await act(async () => {});
    const libraryCalls = () => mockFetch.mock.calls.filter(([input]) =>
      String(input).startsWith("/api/tree") || String(input).startsWith("/api/jobs?"));
    expect(libraryCalls()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Library & settings" }));
    await act(async () => {});
    expect(libraryCalls()).toHaveLength(2);
    expect(mockFetch).toHaveBeenCalledWith("/api/jobs?summary=true", expect.anything());
    fireEvent.click(screen.getByRole("button", { name: "Close library" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    expect(libraryCalls()).toHaveLength(2);
  });

  it("loads a full saved report only when its lightweight recent-history entry is selected", async () => {
    const original = mockFetch.getMockImplementation()!;
    const summary = {
      id: investigationJob.id, kind: "image", source: snapshots[2], reference: snapshots[1],
      status: "completed", progress: 1, stage: "completed", error: null,
      created_at: investigationJob.created_at,
    };
    mockFetch.mockImplementation((input, options) => {
      if (String(input) === "/api/jobs?summary=true") return response([summary]);
      if (String(input) === "/api/jobs/investigation") return response(investigationJob);
      return original(input, options);
    });
    render(<App />);
    const entry = await screen.findByRole("button", { name: new RegExp(snapshots[2]) });
    expect(mockFetch.mock.calls.some(([input]) => input === "/api/jobs/investigation")).toBe(false);
    fireEvent.click(entry);
    expect(await screen.findByRole("heading", { name: "Past 2 minutes · 3 snapshots" })).toBeInTheDocument();
    expect(mockFetch).toHaveBeenCalledWith("/api/jobs/investigation", expect.objectContaining({
      signal: expect.any(AbortSignal),
    }));
    expect(mockFetch.mock.calls.some(([input]) => String(input).startsWith("/api/analyze/"))).toBe(false);
  });

  it("keeps a failed saved-report load visible and retryable without starting recognition", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => {
      if (String(input) === "/api/jobs?summary=true") return response([{
        id: "expired", kind: "image", source: snapshots[2], reference: null,
        status: "completed", progress: 1, stage: "completed", error: null,
        created_at: investigationJob.created_at,
      }]);
      if (String(input) === "/api/jobs/expired") return response({ detail: "Analysis expired" }, 404);
      return original(input, options);
    });
    render(<App />);
    const entry = await screen.findByRole("button", { name: new RegExp(snapshots[2]) });
    fireEvent.click(entry);
    expect(await screen.findByRole("alert")).toHaveTextContent("Analysis expired");
    await waitFor(() => expect(entry).not.toBeDisabled());
    fireEvent.click(entry);
    await waitFor(() => expect(mockFetch.mock.calls.filter(([input]) =>
      input === "/api/jobs/expired")).toHaveLength(2));
    expect(mockFetch.mock.calls.some(([input]) => String(input).startsWith("/api/analyze/"))).toBe(false);
  });

  it("does not overlap library polling while the previous requests are still pending", async () => {
    vi.useFakeTimers();
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => {
      if (String(input).startsWith("/api/tree") || String(input) === "/api/jobs?summary=true") {
        return new Promise<Response>(() => {});
      }
      return original(input, options);
    });
    const view = render(<App />);
    await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
    const requests = mockFetch.mock.calls.filter(([input]) =>
      String(input).startsWith("/api/tree") || input === "/api/jobs?summary=true");
    expect(requests).toHaveLength(2);
    view.unmount();
    expect(requests.every(([, options]) => options?.signal?.aborted)).toBe(true);
  });

  it("displays the saved ten-minute investigation window rather than a hardcoded two minutes", async () => {
    const original = mockFetch.getMockImplementation()!;
    const extended = { ...investigationJob, result: { ...investigationJob.result,
      investigation: { ...investigationJob.result.investigation,
        window_seconds: 600, window_start: "20261030111600" },
    } };
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/tree")
      ? response({ entries: [{ name: snapshots[2], path: snapshots[2], kind: "image", size: 100 }] })
      : String(input) === "/api/analyze/image" ? response(extended) : original(input, options));
    render(<App />);
    fireEvent.click(await screen.findByTitle(snapshots[2]));
    expect(await screen.findByRole("heading", { name: "Past 10 minutes · 3 snapshots" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "10-minute investigation" })).toBeInTheDocument();
  });

  it("opens the camera history from a card and loads an existing investigation without recognition", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => {
      const url = String(input);
      if (url === "/api/cameras") return response([
        { camera_id: "00", name: "Yard", source: snapshots[2], has_mask: false },
      ]);
      if (url.startsWith("/api/cameras/00/analyses?")) return response({
        items: [{
          id: investigationJob.id, kind: "image", source: snapshots[2], folder: ".",
          captured_at: "20261030112600", created_at: investigationJob.created_at,
          status: "completed", progress: 1, stage: "completed", error: null,
          snapshots: 3, has_video: false,
        }], next_cursor: null,
      });
      if (url === "/api/jobs/investigation") return response(investigationJob);
      return original(input, options);
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "All analyses for Yard" }));
    expect(screen.getByRole("combobox", { name: "Camera" })).toHaveValue("00");
    fireEvent.click(await screen.findByRole("button", {
      name: "Open image analysis at 2026-10-30 11:26:00 (completed)",
    }));
    expect(await screen.findByRole("heading", { name: "Past 2 minutes · 3 snapshots" })).toBeInTheDocument();
    expect(mockFetch.mock.calls.some(([input]) => String(input).startsWith("/api/analyze/"))).toBe(false);
    const viewer = screen.getByRole("heading", { name: snapshots[2] }).closest(".viewer")!;
    const scroll = vi.fn();
    Object.defineProperty(viewer, "scrollIntoView", { value: scroll });
    fireEvent.click(screen.getByRole("button", { name: "All analyses for Yard" }));
    const saved = screen.getByRole("button", {
      name: "Open image analysis at 2026-10-30 11:26:00 (completed)",
    });
    await waitFor(() => expect(saved).not.toBeDisabled());
    fireEvent.click(saved);
    await waitFor(() => expect(scroll).toHaveBeenCalledWith(expect.objectContaining({
      block: "start",
    })));
  });

  it("loads a generated clip only on request with inline controls and no autoplay", async () => {
    const original = mockFetch.getMockImplementation()!;
    const clipJob = { ...investigationJob, result: { ...investigationJob.result,
      investigation: { ...investigationJob.result.investigation, video: {
        artifact: "window-video", hold_seconds: 1, duration_seconds: 3,
        width: 960, height: 540, size_bytes: 262144,
      } },
    } };
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/tree")
      ? response({ entries: [{ name: snapshots[2], path: snapshots[2], kind: "image", size: 100 }] })
      : String(input) === "/api/analyze/image" ? response(clipJob) : original(input, options));
    const view = render(<App />);
    fireEvent.click(await screen.findByTitle(snapshots[2]));
    expect(await screen.findByRole("heading", { name: "Watch the changes" })).toBeInTheDocument();
    expect(screen.getByText(/0.25 MB/)).toBeInTheDocument();
    expect(view.container.querySelector("video")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Load snapshot video" }));
    const video = screen.getByLabelText("Snapshot video player");
    expect(video).toHaveAttribute("src", "/api/jobs/investigation/artifacts/window-video");
    expect(video).toHaveAttribute("preload", "none");
    expect(video).toHaveAttribute("playsinline");
    expect(video).toHaveAttribute("controls");
    expect(video).not.toHaveAttribute("autoplay");
    fireEvent.error(video);
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to play the snapshot video");
  });

  it("persists the camera video switch without changing the friendly name", async () => {
    const original = mockFetch.getMockImplementation()!;
    let enabled = false;
    mockFetch.mockImplementation((input, options) => {
      if (String(input) === "/api/cameras/00" && options?.method === "PATCH") {
        enabled = JSON.parse(String(options.body)).build_video;
        return response({ camera_id: "00", name: "Yard", build_video: enabled });
      }
      if (String(input) === "/api/cameras") {
        return response([{ camera_id: "00", name: "Yard", source: snapshots[2],
          has_mask: false, build_video: enabled }]);
      }
      return original(input, options);
    });
    render(<App />);
    const checkbox = await screen.findByRole("checkbox", { name: "Build snapshot videos for Yard" });
    fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox).toBeChecked());
    expect(screen.getByRole("heading", { name: "Yard" })).toBeInTheDocument();
    expect(mockFetch).toHaveBeenCalledWith("/api/cameras/00", expect.objectContaining({
      method: "PATCH", body: JSON.stringify({ build_video: true }),
    }));
  });

  it("saves a camera name through the API and refreshes its dashboard label", async () => {
    const original = mockFetch.getMockImplementation()!;
    let name: string | null = null;
    mockFetch.mockImplementation((input, options) => {
      if (String(input) === "/api/cameras/00" && options?.method === "PATCH") {
        name = JSON.parse(String(options.body)).name;
        return response({ camera_id: "00", name });
      }
      if (String(input) === "/api/cameras") {
        return response([{ camera_id: "00", name, source: snapshots[2], has_mask: false }]);
      }
      return original(input, options);
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Rename Camera 00" }));
    fireEvent.change(screen.getByLabelText("Friendly name"), { target: { value: "Front yard" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect(await screen.findByRole("heading", { name: "Front yard" })).toBeInTheDocument();
    expect(mockFetch).toHaveBeenCalledWith("/api/cameras/00", expect.objectContaining({
      method: "PATCH", body: JSON.stringify({ name: "Front yard" }),
    }));
  });

  it("shows all investigation snapshots and changes the before/after report with the selected step", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/tree")
      ? response({ entries: [{
        name: snapshots[2], path: snapshots[2], kind: "image", size: 100,
      }] })
      : String(input) === "/api/analyze/image" ? response(investigationJob)
      : original(input, options));
    render(<App />);
    fireEvent.click(await screen.findByTitle(snapshots[2]));
    expect(await screen.findByRole("heading", { name: /Past 2 minutes · 3 snapshots/ }))
      .toBeInTheDocument();
    expect(screen.getByAltText("Analysis with object annotations"))
      .toHaveAttribute("src", "/api/jobs/investigation/artifacts/lookback-2");
    fireEvent.click(screen.getByRole("button", { name: /2026-10-30 11:24:30/ }));
    expect(screen.getByAltText("Analysis with object annotations"))
      .toHaveAttribute("src", "/api/jobs/investigation/artifacts/lookback-1");
    expect(screen.getByText("20.0, 0.0 px")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /2026-10-30 11:24:00/ }));
    expect(screen.queryByRole("heading", { name: "Before" })).not.toBeInTheDocument();
    expect(screen.getByAltText("Analysis with object annotations"))
      .toHaveAttribute("src", "/api/jobs/investigation/artifacts/lookback-0");
    expect(mockFetch.mock.calls.filter(([url]) => url === "/api/analyze/image")).toHaveLength(1);
  });

  it("opens a dashboard event at its actual comparison step inside a later investigation", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/detections?")
      ? response([{
        job_id: investigationJob.id, camera_id: "00", folder: ".", source: snapshots[1],
        captured_at: "20261030112430", created_at: investigationJob.created_at,
        detections: [{ label: "person", count: 1 }], artifact: "lookback-1",
      }]) : String(input) === "/api/jobs/investigation" ? response(investigationJob)
      : original(input, options));
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Open camera 00 detection/ }));
    await screen.findByRole("heading", { name: /Past 2 minutes/ });
    expect(screen.getByRole("button", { name: /^2026-10-30 11:24:30/ }))
      .toHaveAttribute("aria-pressed", "true");
    expect(screen.getByAltText("Analysis with object annotations"))
      .toHaveAttribute("src", "/api/jobs/investigation/artifacts/lookback-1");
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes("/analyze/"))).toBe(false);
  });

  it("opens a mask from the library without running analysis and refreshes status after saving", async () => {
    const original = mockFetch.getMockImplementation()!;
    const source = "NVR_00_20261029080020.jpg";
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/tree")
      ? response({ entries: [{ name: source, path: source, kind: "image", size: 100 }] })
      : original(input, options));
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: `Edit mask for camera 00 using ${source}` }));
    expect(screen.getByRole("dialog")).toHaveTextContent(`Editing 00: ${source}`);
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes("/analyze/"))).toBe(false);
    const count = mockFetch.mock.calls.filter(([url]) => url === "/api/cameras").length;
    fireEvent.click(screen.getByRole("button", { name: "Save editor" }));
    await waitFor(() => expect(
      mockFetch.mock.calls.filter(([url]) => url === "/api/cameras").length,
    ).toBeGreaterThan(count));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByText(/Mask updated for camera 00/)).toBeInTheDocument();
  });

  it("opens a dashboard mask directly without selecting or reanalyzing the event", async () => {
    const original = mockFetch.getMockImplementation()!;
    const source = "NVR_00_20261029080020.jpg";
    mockFetch.mockImplementation((input, options) => String(input).startsWith("/api/detections?")
      ? response([{
        job_id: "event", camera_id: "00", folder: ".", source,
        captured_at: "20261029080020", created_at: "2026-10-29T06:00:25Z",
        detections: [{ label: "person", count: 1 }],
      }]) : original(input, options));
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Edit mask for camera 00" }));
    expect(screen.getByRole("dialog")).toHaveTextContent(`Editing 00: ${source}`);
    fireEvent.click(screen.getByRole("button", { name: "Cancel editor" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes("/analyze/"))).toBe(false);
  });

  it("keeps camera mask status errors explicit rather than showing an empty camera list", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => String(input) === "/api/cameras"
      ? response({ detail: "Mask status unavailable" }, 500) : original(input, options));
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Mask status unavailable");
  });

  it("starts with the library closed on phones and closes it after selecting media", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })));
    render(<App />);
    const library = screen.getByRole("button", { name: "Library & settings" });
    expect(library).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Latest detections" })).toBeVisible();
    fireEvent.click(library);
    expect(screen.getByRole("complementary")).toBeVisible();
    expect(library).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(await screen.findByTitle("before.jpg"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/image", expect.anything(),
    ));
    expect(library).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("keeps the phone library open for folders and the first comparison image", async () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })));
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Compare images" }));
    fireEvent.click(screen.getByRole("button", { name: "Library & settings" }));
    fireEvent.click(await screen.findByTitle("camera"));
    fireEvent.click(await screen.findByTitle("before.jpg"));
    expect(screen.getByRole("complementary")).toBeVisible();
    fireEvent.click(screen.getByTitle("after.jpg"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/compare", expect.anything(),
    ));
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
  });

  it("brings the phone library into view when opened from the manual-analysis hint", () => {
    vi.stubGlobal("matchMedia", vi.fn(() => ({
      matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })));
    const scrollTo = vi.fn();
    vi.stubGlobal("scrollTo", scrollTo);
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "open the media library" }));
    expect(screen.getByRole("complementary")).toBeVisible();
    expect(scrollTo).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
  });

  it("updates the library when crossing the desktop breakpoint and removes the listener", () => {
    const desktop = { matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() };
    vi.stubGlobal("matchMedia", vi.fn(() => desktop));
    const { unmount } = render(<App />);
    const listener = desktop.addEventListener.mock.calls[0][1];
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    desktop.matches = true;
    act(() => listener());
    expect(screen.getByRole("complementary")).toBeVisible();
    desktop.matches = false;
    act(() => listener());
    expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
    unmount();
    expect(desktop.removeEventListener).toHaveBeenCalledWith("change", listener);
  });

  it("browses subfolders and starts image analysis on selection", async () => {
    render(<App />);
    fireEvent.click(await screen.findByTitle("camera"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/tree?path=camera", expect.anything(),
    ));
    fireEvent.click(await screen.findByTitle("before.jpg"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/image", expect.objectContaining({ body: '{"path":"before.jpg"}' }),
    ));
  });

  it("selects two ordered pictures for comparison and excludes videos", async () => {
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: "Compare images" }));
    expect(await screen.findByTitle("clip.mp4")).toBeDisabled();
    fireEvent.click(await screen.findByTitle("before.jpg"));
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes("/analyze/"))).toBe(false);
    fireEvent.click(screen.getByTitle("after.jpg"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/compare", expect.objectContaining({
        body: '{"a":"before.jpg","b":"after.jpg"}',
      }),
    ));
  });

  it("submits videos to the video tracker", async () => {
    render(<App />);
    fireEvent.click(await screen.findByTitle("clip.mp4"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/video", expect.objectContaining({ body: '{"path":"clip.mp4"}' }),
    ));
  });

  it("opens a dashboard event in the main image and comparison viewer", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => {
      if (String(input).startsWith("/api/detections?")) return response([{
        job_id: "camera-event", camera_id: "00", folder: ".",
        source: "NVR_00_20261029080020.jpg", captured_at: "20261029080020",
        created_at: "2026-10-29T06:00:25Z",
        detections: [{ label: "person", count: 1 }],
      }]);
      if (String(input) === "/api/jobs/camera-event") return response({
        id: "camera-event", kind: "compare", source: "NVR_00_20261029080020.jpg",
        reference: "NVR_00_20261029080010.jpg", status: "completed", progress: 1,
        stage: "completed", error: null, created_at: "2026-10-29T06:00:25Z",
        result: {
          detections: [], tracks: [], comparison: {
            changes: [{ kind: "moved", label: "person", displacement: [20, 0] }],
            motion_regions: [],
          },
        },
      });
      return original(input, options);
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Open camera 00 detection/ }));
    expect(await screen.findByRole("heading", { name: "NVR_00_20261029080020.jpg" }))
      .toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Before" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open JSON/ }))
      .toHaveAttribute("href", "/api/jobs/camera-event/artifacts/json");
    expect(mockFetch.mock.calls.some(([url]) => String(url).includes("/analyze/"))).toBe(false);
  });

  it("displays analysis errors rather than a successful empty result", async () => {
    mockFetch.mockImplementation((input) => String(input).includes("/analyze/")
      ? response({ detail: "File changed during upload" }, 400)
      : String(input).startsWith("/api/tree") ? response({ entries })
      : String(input).startsWith("/api/detections?") ? response([])
      : String(input) === "/api/jobs?summary=true" ? response([])
      : String(input) === "/api/cameras" ? response([])
      : response({ workspace: "test", watch_enabled: false, analyze_videos: true }));
    render(<App />);
    fireEvent.click(await screen.findByTitle("before.jpg"));
    expect(await screen.findByRole("alert")).toHaveTextContent("File changed during upload");
  });

  it("saves the video switch and disables manual video selection", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) =>
      String(input) === "/api/config" && options?.method === "PATCH"
        ? response({ analyze_videos: false })
        : original(input, options));
    render(<App />);
    const toggle = await screen.findByRole("switch", { name: "Analyze videos" });
    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/config", expect.objectContaining({
        method: "PATCH", body: '{"analyze_videos":false}',
      }),
    ));
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(screen.getByTitle("clip.mp4")).toBeDisabled();
    fireEvent.click(screen.getByTitle("before.jpg"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/analyze/image", expect.anything(),
    ));
  });

  it("loads a saved disabled video preference", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) => String(input) === "/api/config"
      ? response({ workspace: "test", watch_enabled: false, analyze_videos: false })
      : original(input, options));
    render(<App />);
    await waitFor(() => expect(
      screen.getByRole("switch", { name: "Analyze videos" }),
    ).toBeEnabled());
    expect(screen.getByRole("switch", { name: "Analyze videos" })).not.toBeChecked();
    expect(screen.getByTitle("clip.mp4")).toBeDisabled();
  });

  it("shows save errors without changing the video preference", async () => {
    const original = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation((input, options) =>
      String(input) === "/api/config" && options?.method === "PATCH"
        ? response({ detail: "Settings could not be saved" }, 500)
        : original(input, options));
    render(<App />);
    const toggle = screen.getByRole("switch", { name: "Analyze videos" });
    await waitFor(() => expect(toggle).toBeEnabled());
    fireEvent.click(toggle);
    expect(await screen.findByRole("alert")).toHaveTextContent("Settings could not be saved");
    expect(toggle).toBeChecked();
    expect(screen.getByTitle("clip.mp4")).toBeEnabled();
  });
});
