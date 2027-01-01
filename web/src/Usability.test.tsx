import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { ImageViewer } from "./ImageViewer";
import { Freshness, HealthStatus } from "./HealthStatus";
import { CameraHistory } from "./CameraHistory";
import { CameraProfiles } from "./CameraProfiles";
import type { Camera } from "./types";

const fetchMock = vi.fn<typeof fetch>();
function response(data: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(data), { status,
    headers: { "Content-Type": "application/json" } }));
}
const camera: Camera = { camera_id: "yard", name: "Yard", source: null, has_mask: false,
  status: "stale", last_received_at: "2026-12-31T10:00:00Z",
  last_analyzed_at: "2026-12-31T09:59:00Z", last_matching_at: "2026-12-31T09:00:00Z" };
const job = { id: "saved", kind: "image", source: "sample.jpg", reference: null,
  status: "cancelled", progress: .2, stage: "cancelled", error: null, result: null,
  created_at: "2026-12-31T10:00:00Z" };
beforeEach(() => {
  window.history.replaceState(null, "", "/");
  localStorage.clear();
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation(input => {
    const url = String(input);
    if (url === "/api/config") return response({ workspace: "uploads", workspace_path: "/srv/uploads",
      watch_enabled: true, analyze_videos: true, setup_complete: true });
    if (url === "/api/cameras") return response([camera]);
    if (url.startsWith("/api/detections")) return response([]);
    if (url.startsWith("/api/tree")) return response({ entries: [
      { name: "sample.jpg", path: "sample.jpg", kind: "image", size: 100 },
    ], next_cursor: "page2", total: 201 });
    if (url.startsWith("/api/cameras/yard/analyses")) return response({ items: [], next_cursor: null });
    if (url === "/api/jobs?summary=true") return response([]);
    if (url === "/api/health") return response({ checked_at: "2027-01-01T00:00:00Z",
      source: { path: "/srv/uploads", accessible: true, watch_enabled: true, pending: 2,
        last_received_at: camera.last_received_at, last_analyzed_at: camera.last_analyzed_at },
      device: { configured: "auto", active: "cpu", cuda_available: false },
      queue: { queued: 3, running: 1, capacity: 10 }, encoder: { configured: "ffmpeg", available: true } });
    return response(job);
  });
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); fetchMock.mockReset(); });

it("restores URL destinations, camera and folder and respects back navigation", async () => {
  window.history.replaceState(null, "", "/?tab=history&camera=yard&status=cancelled");
  render(<App />);
  expect(screen.getByRole("button", { name: "History" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("combobox", { name: "Camera" })).toHaveValue("yard");
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) =>
    String(input).includes("/api/cameras/yard/analyses?status=cancelled"))).toBe(true));
  fireEvent.click(screen.getByRole("button", { name: "Library" }));
  await screen.findByTitle("sample.jpg");
  fireEvent.change(screen.getByRole("textbox", { name: "Filter files" }), { target: { value: "gate" } });
  expect(new URLSearchParams(window.location.search).get("search")).toBe("gate");
  act(() => {
    window.history.replaceState(null, "", "/?tab=history&camera=yard&status=cancelled");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(screen.queryByRole("region", { name: "Media library" })).toBeNull();
  expect(screen.getByRole("combobox", { name: "Status" })).toHaveValue("cancelled");
});

it("uses server-side search, sorting and cursor pagination", async () => {
  window.history.replaceState(null, "", "/?tab=library&folder=yard&search=gate&sort=oldest");
  render(<App />);
  await screen.findByTitle("sample.jpg");
  const first = fetchMock.mock.calls.find(([input]) => String(input).startsWith("/api/tree"))!;
  const query = new URL(String(first[0]), "http://localhost").searchParams;
  expect(Object.fromEntries(query)).toEqual({ path: "yard", search: "gate", sort: "oldest", limit: "100" });
  fireEvent.click(screen.getByRole("button", { name: "Next page" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes("cursor=page2"))).toBe(true));
  expect(new URLSearchParams(window.location.search).get("cursor")).toBe("page2");
});

it("shows distinct received/analyzed/matching freshness and live compute/queue status", async () => {
  render(<App />);
  await screen.findByRole("heading", { name: "Yard" });
  expect(await screen.findByText(/3 queued · 1 running \/ 10/)).toBeInTheDocument();
  expect(screen.getByText(/Camera status: stale/)).toBeInTheDocument();
  expect(screen.getAllByText(/Last received:/).length).toBe(2);
  expect(screen.getAllByText(/Last analyzed:/).length).toBe(2);
  expect(screen.getByText(/Last matching:/)).toHaveTextContent("2026-12-31T09:00:00Z");
  expect(screen.getByText(/Source: Accessible/)).toHaveTextContent("2 uploads pending");
});

it("computes camera-clock age in the configured timezone without changing capture timestamps", () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2027-01-01T10:00:00Z"));
  render(<Freshness label="Last matching" value="20270101113000" timezone="Europe/Bucharest" />);
  expect(screen.getByText(/Last matching:/)).toHaveTextContent("2027-01-01 11:30:00 · 30m ago");
});

it("does not overlap slow health polls, aborts hidden requests and cleans up on unmount", async () => {
  vi.useFakeTimers();
  fetchMock.mockImplementation(() => new Promise(() => {}));
  const view = render(<HealthStatus onSetup={vi.fn()} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(20000); });
  expect(fetchMock).toHaveBeenCalledTimes(1);
  const signal = fetchMock.mock.calls[0][1]?.signal;
  Object.defineProperty(document, "hidden", { configurable: true, value: true });
  fireEvent(document, new Event("visibilitychange"));
  expect(signal?.aborted).toBe(true);
  view.unmount();
  Object.defineProperty(document, "hidden", { configurable: true, value: false });
  await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

it("filters history on the server and fetches thumbnails only after opting in", async () => {
  const original = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation((input, options) => String(input).includes("/analyses?")
    ? response({ items: [{ ...job, id: "done", status: "completed", captured_at: "20261231100000",
      folder: "yard", snapshots: 1, has_video: false, artifact: "annotated",
      capture_time_source: "file_mtime", timezone: "UTC" }], next_cursor: null })
    : original(input, options));
  const view = render(<CameraHistory cameras={[camera]} camera="yard" onCameraChange={vi.fn()} onSelect={vi.fn()} />);
  await screen.findByText("2026-12-31 10:00:00");
  expect(view.container.querySelector("img")).toBeNull();
  fireEvent.change(screen.getByLabelText("From date"), { target: { value: "2026-12-30" } });
  fireEvent.change(screen.getByLabelText("Status"), { target: { value: "cancelled" } });
  fireEvent.click(screen.getByRole("checkbox", { name: "Changes only" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => {
    const url = new URL(String(input), "http://localhost");
    return url.searchParams.get("start") === "2026-12-30" && url.searchParams.get("status") === "cancelled"
      && url.searchParams.get("changes_only") === "true";
  })).toBe(true));
  fireEvent.click(screen.getByRole("checkbox", { name: "Show thumbnails" }));
  expect(await screen.findByAltText(/Analysis preview/)).toHaveAttribute("loading", "lazy");
  expect(screen.getByText(/File modification time · UTC/)).toBeInTheDocument();
});

it("supports zoom, bounded keyboard panning, reset, annotation toggle and comparison slider", () => {
  const view = render(<ImageViewer original="/original" annotated="/annotated" before="/before"
    detections={[{ label: "person", confidence: .9, bbox: [10, 20, 60, 80], track_id: null }]} />);
  const image = screen.getByAltText("Analysis with object annotations");
  Object.defineProperties(image, { clientWidth: { value: 400 }, clientHeight: { value: 200 } });
  fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
  fireEvent.click(screen.getByRole("button", { name: "Pan left" }));
  fireEvent.click(screen.getByRole("button", { name: "Pan left" }));
  fireEvent.click(screen.getByRole("button", { name: "Pan left" }));
  expect(image.parentElement?.style.transform).toContain("translate(100px, 0px)");
  fireEvent.click(screen.getByRole("button", { name: "Zoom out" }));
  expect(image.parentElement?.style.transform).toBe("translate(0px, 0px) scale(1)");
  fireEvent.click(screen.getByRole("button", { name: "person 90%" }));
  expect(screen.getByRole("img", { name: "Highlighted person detection" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Show original" }));
  expect(screen.getByAltText("Selected source")).toHaveAttribute("src", "/original");
  fireEvent.click(screen.getByRole("button", { name: "Before / after comparison" }));
  fireEvent.change(screen.getByRole("slider", { name: "Before / after slider" }), { target: { value: "30" } });
  expect(screen.getByAltText("Before image").style.clipPath).toBe("inset(0 70% 0 0)");
  fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
  view.rerender(<ImageViewer original="/new" annotated="/new-annotated" />);
  expect(screen.getByText("100%")).toBeInTheDocument();
  expect(screen.queryByRole("img", { name: "Highlighted person detection" })).toBeNull();
});

it("restores cancelled jobs without relabeling them as failures or starting recognition", async () => {
  window.history.replaceState(null, "", "/?tab=history&job=saved");
  render(<App />);
  expect(await screen.findByText("Analysis cancelled")).toBeInTheDocument();
  expect(screen.queryByText("Analysis failed")).toBeNull();
  expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  expect(fetchMock.mock.calls.some(([input]) => String(input).startsWith("/api/analyze"))).toBe(false);
});

it("shows queued, cancelling and cancelled transitions without submitting replacement jobs", async () => {
  vi.useFakeTimers();
  const original = fetchMock.getMockImplementation()!;
  let status = "queued";
  fetchMock.mockImplementation((input, options) => {
    if (String(input) === "/api/jobs/saved/cancel") { status = "cancelling"; return response({ ...job, status, stage: status }); }
    if (String(input) === "/api/jobs/saved") return response({ ...job, status, stage: status });
    return original(input, options);
  });
  window.history.replaceState(null, "", "/?tab=history&job=saved");
  render(<App />);
  await act(async () => {});
  expect(screen.getByText("Queued · queued")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await act(async () => {});
  expect(screen.getByText("Cancelling · cancelling")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Cancel" })).toBeNull();
  status = "cancelled";
  await act(async () => { await vi.advanceTimersByTimeAsync(750); });
  expect(screen.getByText("Analysis cancelled")).toBeInTheDocument();
  expect(screen.queryByText("Analysis failed")).toBeNull();
  expect(fetchMock).toHaveBeenCalledWith("/api/jobs/saved/cancel", expect.objectContaining({ method: "POST" }));
  expect(fetchMock.mock.calls.some(([input]) => String(input).startsWith("/api/analyze"))).toBe(false);
});

it("makes inaccessible sources actionable without claiming an empty source", async () => {
  fetchMock.mockImplementation(() => response({ checked_at: "2027-01-01T00:00:00Z",
    source: { path: "/srv/missing", accessible: false, watch_enabled: true, pending: 0, error: "Permission denied" },
    device: { configured: "cpu", active: "cpu", cuda_available: false },
    queue: { queued: 0, running: 0, capacity: 10 }, encoder: { configured: "auto", available: false } }));
  const setup = vi.fn();
  render(<HealthStatus onSetup={setup} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Permission denied");
  expect(screen.getByText(/Source: Unavailable/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Check source setup" }));
  expect(setup).toHaveBeenCalled();
});

it("changes an NVR camera profile without accidentally mapping the workspace root", async () => {
  render(<CameraProfiles cameras={[camera]} onSaved={vi.fn()} />);
  fireEvent.click(screen.getByText("Yard profile"));
  fireEvent.change(screen.getByLabelText("Confidence threshold"), { target: { value: "0.5" } });
  fireEvent.click(screen.getByRole("button", { name: "Save camera profile" }));
  await screen.findByText(/Camera profile saved/);
  const call = fetchMock.mock.calls.find(([, options]) => options?.method === "PATCH")!;
  const body = JSON.parse(String(call[1]?.body));
  expect(body.confidence).toBe(.5);
  expect(body).not.toHaveProperty("source_folder");
});

it("persists appearance and creates a mapped camera from empty setup", async () => {
  window.history.replaceState(null, "", "/?tab=settings");
  const view = render(<App />);
  fireEvent.change(screen.getByLabelText("Appearance"), { target: { value: "light" } });
  expect(localStorage.getItem("reowork-theme")).toBe("light");
  expect(document.documentElement.dataset.theme).toBe("light");
  view.unmount();
  const saved = vi.fn();
  render(<CameraProfiles cameras={[]} onSaved={saved} />);
  fireEvent.click(screen.getByText("Add camera/source"));
  fireEvent.change(screen.getByLabelText("Camera ID"), { target: { value: "gate" } });
  fireEvent.change(screen.getByLabelText("Friendly name"), { target: { value: "Front gate" } });
  fireEvent.change(screen.getByLabelText("Source folder relative to workspace"), { target: { value: "gate" } });
  fireEvent.click(screen.getByRole("button", { name: "Add camera" }));
  await waitFor(() => expect(saved).toHaveBeenCalled());
  expect(fetchMock).toHaveBeenCalledWith("/api/cameras/gate", expect.objectContaining({
    method: "PATCH", body: JSON.stringify({ name: "Front gate", source_folder: "gate", profile: "balanced" }),
  }));
});
