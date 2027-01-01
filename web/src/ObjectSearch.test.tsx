import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ObjectSearch } from "./ObjectSearch";
import { App } from "./App";
import type { ObjectSearchItem } from "./types";

const fetchMock = vi.fn<typeof fetch>();
const image: ObjectSearchItem = { job_id: "saved", source: "yard/NVR_00_20270101120000.jpg",
  kind: "image", camera_id: "00", captured_at: "20270101120000", timezone: "Europe/Bucharest",
  capture_time_source: "camera_clock", artifact: "lookback-0", artifact_available: true,
  detections: [{ label: "dog", count: 1 }], offsets: [] };
const video: ObjectSearchItem = { ...image, job_id: "clip", kind: "video", source: "yard/clip.mp4",
  artifact: "annotated", capture_time_source: "file_mtime",
  offsets: [{ label: "dog", start_seconds: 12, end_seconds: 18, track_id: 1 }] };
const cameras = [{ camera_id: "00", name: "Yard", source: null, has_mask: false }];
const coverage = { indexed_sources: 3, unsearchable_sources: 1, notes: ["Retained results only."] };
const job = { id: "saved", source: image.source, kind: "image", status: "completed", result: null };
function response(data: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(data), { status,
    headers: { "Content-Type": "application/json" } }));
}
beforeEach(() => {
  window.history.replaceState(null, "", "/?tab=search");
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("matchMedia", vi.fn(() => ({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  })));
  fetchMock.mockImplementation(input => {
    const url = String(input);
    if (url === "/api/search/object-labels") return response({ labels: ["person", "dog", "cat"] });
    if (url.startsWith("/api/search/objects")) return response({ items: [image], next_cursor: "next", coverage });
    if (url === "/api/config") return response({ workspace: "uploads", watch_enabled: false,
      analyze_videos: true, setup_complete: true });
    if (url === "/api/cameras") return response(cameras);
    if (url === "/api/health") return response({ source: {}, device: {}, queue: {}, encoder: {} });
    return response(job);
  });
});
afterEach(() => { vi.unstubAllGlobals(); fetchMock.mockReset(); });

it("searches across cameras by default and restores specific-type filters without library collisions", async () => {
  window.history.replaceState(null, "", "/?tab=search&search=library-filter");
  render(<ObjectSearch cameras={cameras} onSelect={vi.fn()} />);
  await screen.findByRole("button", { name: "Open matching image" });
  expect(fetchMock.mock.calls.some(([input]) => String(input) === "/api/search/objects?category=all&limit=30")).toBe(true);
  fireEvent.change(screen.getByRole("combobox", { name: "Object type" }), { target: { value: "label:dog" } });
  fireEvent.change(screen.getByRole("combobox", { name: "Search camera" }), { target: { value: "00" } });
  fireEvent.change(screen.getByLabelText("Search from date"), { target: { value: "2026-12-30" } });
  fireEvent.change(screen.getByLabelText("Search through date"), { target: { value: "2027-01-01" } });
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => {
    const params = new URL(String(input), "http://localhost").searchParams;
    return params.get("label") === "dog" && params.get("camera") === "00" &&
      params.get("start") === "2026-12-30" && params.get("end") === "2027-01-01";
  })).toBe(true));
  expect(new URLSearchParams(window.location.search).get("search")).toBe("library-filter");
  expect(screen.getByText(/1 sources lack searchable metadata/)).toBeInTheDocument();
});

it("opens the exact saved snapshot without starting inference and paginates on the server", async () => {
  const select = vi.fn();
  render(<ObjectSearch cameras={cameras} onSelect={select} />);
  fireEvent.click(await screen.findByRole("button", { name: "Open matching image" }));
  await waitFor(() => expect(select).toHaveBeenCalledWith(job, image.source, undefined));
  expect(screen.getByAltText(/Detected dog/)).toHaveAttribute("src", "/api/jobs/saved/artifacts/lookback-0");
  fireEvent.click(screen.getByRole("button", { name: "Next search page" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => String(input).includes("cursor=next"))).toBe(true));
  fireEvent.change(screen.getByRole("combobox", { name: "Object type" }), { target: { value: "group:animals" } });
  expect(new URLSearchParams(window.location.search).has("object_cursor")).toBe(false);
  expect(fetchMock.mock.calls.every(([input]) => !String(input).startsWith("/api/analyze"))).toBe(true);
});

it("shows clip offsets, mtime provenance and graceful unavailable previews", async () => {
  fetchMock.mockImplementation(input => String(input).startsWith("/api/search/objects")
    ? response({ items: [video, { ...image, artifact_available: false }], next_cursor: null, coverage })
    : String(input) === "/api/search/object-labels" ? response({ labels: ["dog"] }) : response(job));
  const select = vi.fn();
  render(<ObjectSearch cameras={cameras} onSelect={select} />);
  fireEvent.click(await screen.findByRole("button", { name: "dog at 0:12" }));
  await waitFor(() => expect(select).toHaveBeenCalledWith(job, undefined, 12));
  expect(screen.getByText(/File modification time \(estimate\)/)).toBeInTheDocument();
  expect(screen.getByText("Preview unavailable")).toBeInTheDocument();
  act(() => {
    window.history.replaceState(null, "", "/?tab=search&object=group:animals");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(screen.getByRole("combobox", { name: "Object type" })).toHaveValue("group:animals");
});

it("keeps missing video offsets honest and falls back when a retained thumbnail cannot load", async () => {
  fetchMock.mockImplementation(input => String(input).startsWith("/api/search/objects")
    ? response({ items: [image, { ...video, artifact_available: false,
      offsets: [{ label: "dog", start_seconds: null, end_seconds: null, track_id: 1 }] }],
      next_cursor: null, coverage })
    : String(input) === "/api/search/object-labels" ? response({ labels: ["dog"] }) : response(job));
  const select = vi.fn();
  render(<ObjectSearch cameras={cameras} onSelect={select} />);
  expect(await screen.findByText("dog: playback offset unavailable")).toBeInTheDocument();
  fireEvent.error(screen.getByAltText(/Detected dog/));
  expect(screen.getByText("Preview unavailable")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Open video report" }));
  await waitFor(() => expect(select).toHaveBeenCalledWith(job, undefined, undefined));
});

it("rejects reversed dates without a request and reports recoverable search failures", async () => {
  window.history.replaceState(null, "", "/?tab=search&object_start=2027-01-02&object_end=2027-01-01");
  render(<ObjectSearch cameras={cameras} onSelect={vi.fn()} />);
  expect(screen.getByRole("alert")).toHaveTextContent("From date must be on or before through date.");
  expect(fetchMock.mock.calls.every(([input]) => !String(input).startsWith("/api/search/objects"))).toBe(true);
  fetchMock.mockImplementation(input => String(input).startsWith("/api/search/objects")
    ? response({ detail: "Invalid search cursor" }, 400) : response({ labels: [] }));
  fireEvent.click(screen.getByRole("button", { name: "Reset search" }));
  expect(await screen.findByRole("button", { name: "Retry search" })).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("Invalid search cursor");
});

it("ignores stale searches and explains that no matches are not proof of absence", async () => {
  let resolveOld: (response: Response) => void = () => {};
  fetchMock.mockImplementation(input => {
    if (String(input) === "/api/search/object-labels") return response({ labels: ["dog"] });
    if (String(input).includes("category=animals")) return response({ items: [], next_cursor: null, coverage });
    return new Promise(resolve => { resolveOld = resolve; });
  });
  render(<ObjectSearch cameras={cameras} onSelect={vi.fn()} />);
  fireEvent.change(screen.getByRole("combobox", { name: "Object type" }), { target: { value: "group:animals" } });
  expect(await screen.findByText(/No matching objects in the retained analyses/)).toBeInTheDocument();
  await act(async () => resolveOld(new Response(JSON.stringify({ items: [image], next_cursor: null, coverage }))));
  expect(screen.queryByRole("button", { name: "Open matching image" })).toBeNull();
});

it("restores search and video seek URLs in the app", async () => {
  window.history.replaceState(null, "", "/?tab=search&job=clip&video_offset=12");
  fetchMock.mockImplementation(input => {
    const url = String(input);
    if (url === "/api/jobs/clip") return response({ ...job, id: "clip", kind: "video", source: video.source,
      result: { id: "clip", kind: "video", source: video.source, detections: [], tracks: [],
        artifacts: { annotated: "annotated.mp4" }, frame_count: 30, fps: 1 } });
    if (url === "/api/search/object-labels") return response({ labels: ["dog"] });
    if (url.startsWith("/api/search/objects")) return response({ items: [], next_cursor: null, coverage });
    if (url === "/api/cameras") return response(cameras);
    if (url === "/api/config") return response({ workspace: "uploads", watch_enabled: false, analyze_videos: true });
    return response({});
  });
  const { container } = render(<App />);
  expect(screen.getByRole("button", { name: "Search" })).toHaveAttribute("aria-current", "page");
  await waitFor(() => expect(container.querySelector("video")).not.toBeNull());
  const player = container.querySelector("video")!;
  fireEvent.loadedMetadata(player);
  expect(player.currentTime).toBe(12);
  expect(fetchMock.mock.calls.every(([input]) => !String(input).startsWith("/api/analyze"))).toBe(true);
});
