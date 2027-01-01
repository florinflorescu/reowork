import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CameraDashboard } from "./CameraDashboard";
import type { CameraDetection, Job } from "./types";

const person: CameraDetection = {
  job_id: "person-event", camera_id: "00", folder: "yard", source: "yard/NVR_00_20261029080020.jpg",
  captured_at: "20261029080020", created_at: "2026-10-29T06:00:25Z",
  detections: [{ label: "person", count: 2 }],
};
const animal: CameraDetection = {
  job_id: "animal-event", camera_id: "01", folder: "yard", source: "yard/NVR_01_20261029080010.jpg",
  captured_at: "20261029080010", created_at: "2026-10-29T06:00:15Z",
  detections: [{ label: "cat", count: 1 }],
};
const job: Job = {
  id: person.job_id, kind: "compare", source: person.source,
  reference: "yard/NVR_00_20261029080010.jpg", status: "completed", progress: 1,
  stage: "completed", error: null, result: null, created_at: person.created_at,
};
const mockFetch = vi.fn<typeof fetch>();

function response(data: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(data), {
    status, headers: { "Content-Type": "application/json" },
  }));
}

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", mockFetch);
  mockFetch.mockImplementation(input => String(input).startsWith("/api/jobs/")
    ? response(job) : response([person, animal]));
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  mockFetch.mockReset();
});

describe("FTP camera activity dashboard", () => {
  it("opens a camera's complete history without selecting or rerunning the latest match", async () => {
    const history = vi.fn();
    const select = vi.fn();
    render(<CameraDashboard onSelect={select} onHistory={history} cameras={[
      { camera_id: "00", name: "Yard", source: person.source, has_mask: false },
      { camera_id: "02", name: "Garage", source: null, has_mask: false },
    ]} />);
    fireEvent.click(screen.getByRole("button", { name: "All analyses for Yard" }));
    expect(history).toHaveBeenCalledWith("00");
    fireEvent.click(screen.getByRole("button", { name: "All analyses for Garage" }));
    expect(history).toHaveBeenLastCalledWith("02");
    expect(select).not.toHaveBeenCalled();
    await screen.findByText("2 person");
    expect(mockFetch.mock.calls.every(([input]) => String(input).startsWith("/api/detections?"))).toBe(true);
  });

  it("changes the per-camera video setting without opening an analysis", async () => {
    const toggle = vi.fn().mockResolvedValue(undefined);
    const select = vi.fn();
    const camera = { camera_id: "00", name: "Yard", source: person.source, has_mask: false };
    const view = render(<CameraDashboard onSelect={select} onToggleVideo={toggle} cameras={[camera]} />);
    fireEvent.click(screen.getByLabelText("Actions for Yard"));
    const checkbox = screen.getByRole("checkbox", { name: "Build snapshot videos for Yard" });
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    await waitFor(() => expect(toggle).toHaveBeenCalledWith("00", true));
    view.rerender(<CameraDashboard onSelect={select} onToggleVideo={toggle}
      cameras={[{ ...camera, build_video: true }]} />);
    expect(checkbox).toBeChecked();
    fireEvent.click(checkbox);
    await waitFor(() => expect(toggle).toHaveBeenLastCalledWith("00", false));
    expect(select).not.toHaveBeenCalled();
  });

  it("reports a video setting failure and keeps the setting disabled", async () => {
    render(<CameraDashboard onSelect={vi.fn()}
      cameras={[{ camera_id: "00", source: person.source, has_mask: false }]}
      onToggleVideo={vi.fn().mockRejectedValue(new Error("FFmpeg is unavailable"))} />);
    fireEvent.click(screen.getByLabelText("Actions for Camera 00"));
    const checkbox = screen.getByRole("checkbox", { name: "Build snapshot videos for Camera 00" });
    fireEvent.click(checkbox);
    expect(await screen.findByRole("alert")).toHaveTextContent("FFmpeg is unavailable");
    expect(checkbox).not.toBeChecked();
    expect(checkbox).not.toBeDisabled();
  });

  it("keeps one section per camera across folders and includes cameras without a match", async () => {
    mockFetch.mockImplementation(() => response([
      person, animal, { ...person, job_id: "older", folder: "driveway",
        captured_at: "20261029070000" },
    ]));
    render(<CameraDashboard onSelect={vi.fn()} cameras={[
      { camera_id: "00", name: "Front yard", source: person.source, has_mask: false },
      { camera_id: "02", name: "Garage", source: null, has_mask: false },
    ]} />);
    expect(await screen.findByText("2 person")).toBeInTheDocument();
    expect(screen.getAllByRole("article")).toHaveLength(3);
    expect(screen.getByRole("heading", { name: "Front yard" })).toBeInTheDocument();
    expect(screen.queryByText("driveway")).not.toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: "Garage" }))
      .getByText("No matching detections yet.")).toBeInTheDocument();
    expect(screen.getAllByText("LATEST MATCH")).toHaveLength(1);
  });

  it("renames without opening an analysis and allows restoring the default name", async () => {
    const rename = vi.fn().mockResolvedValue(undefined);
    const select = vi.fn();
    const view = render(<CameraDashboard onSelect={select} onRename={rename}
      cameras={[{ camera_id: "00", source: person.source, has_mask: false }]} />);
    fireEvent.click(screen.getByLabelText("Actions for Camera 00"));
    fireEvent.click(await screen.findByRole("button", { name: "Rename Camera 00" }));
    fireEvent.change(screen.getByLabelText("Friendly name"), { target: { value: "Front yard" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(rename).toHaveBeenCalledWith("00", "Front yard"));
    await waitFor(() => expect(screen.queryByLabelText("Friendly name")).not.toBeInTheDocument());
    expect(select).not.toHaveBeenCalled();
    view.rerender(<CameraDashboard onSelect={select} onRename={rename}
      cameras={[{ camera_id: "00", name: "Front yard", source: person.source, has_mask: false }]} />);
    fireEvent.click(screen.getByLabelText("Actions for Front yard"));
    fireEvent.click(screen.getByRole("button", { name: "Rename Front yard" }));
    fireEvent.change(screen.getByLabelText("Friendly name"), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    await waitFor(() => expect(rename).toHaveBeenLastCalledWith("00", ""));
  });

  it("keeps a failed rename editable and reports the error", async () => {
    render(<CameraDashboard onSelect={vi.fn()}
      cameras={[{ camera_id: "00", name: "Yard", source: person.source, has_mask: false }]}
      onRename={vi.fn().mockRejectedValue(new Error("Unable to save name"))} />);
    fireEvent.click(screen.getByLabelText("Actions for Yard"));
    fireEvent.click(screen.getByRole("button", { name: "Rename Yard" }));
    fireEvent.change(screen.getByLabelText("Friendly name"), { target: { value: "Garage" } });
    fireEvent.click(screen.getByRole("button", { name: "Save name" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to save name");
    expect(screen.getByLabelText("Friendly name")).toHaveValue("Garage");
    expect(screen.getByRole("heading", { name: "Yard" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByLabelText("Friendly name")).not.toBeInTheDocument();
  });

  it("shows camera identity, camera-local time and distinct scene-change kinds", async () => {
    render(<CameraDashboard onSelect={vi.fn()} />);
    expect(await screen.findByText("Camera 00")).toBeInTheDocument();
    expect(screen.getAllByText("2026-10-29 08:00:20").length).toBeGreaterThan(0);
    expect(screen.getByText("2 person")).toBeInTheDocument();
    expect(screen.getByText("1 cat")).toBeInTheDocument();
    expect(screen.getAllByText("LATEST MATCH")).toHaveLength(1);
    fireEvent.error(screen.getByAltText("Latest detection from camera 00"));
    expect(screen.getByText("Preview unavailable")).toBeInTheDocument();
  });

  it("requests the selected object group and ignores late replies for an old filter", async () => {
    let finishPeople: (value: Response) => void = () => { throw new Error("Request not started"); };
    mockFetch.mockImplementation(input => {
      if (String(input).endsWith("category=people")) {
        return new Promise(resolve => { finishPeople = resolve; });
      }
      return response(String(input).endsWith("category=animals") ? [animal] : [person, animal]);
    });
    render(<CameraDashboard onSelect={vi.fn()} />);
    await screen.findByText("Camera 00");
    fireEvent.click(screen.getByRole("button", { name: "People" }));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/detections?category=people", expect.anything(),
    ));
    fireEvent.click(screen.getByRole("button", { name: "Animals" }));
    await screen.findByText("Camera 01");
    await act(async () => { finishPeople(await response([person])); });
    expect(screen.queryByText("Camera 00")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Animals" }))
      .toHaveAttribute("aria-pressed", "true");
    fireEvent.click(screen.getByRole("button", { name: "Vehicles" }));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(
      "/api/detections?category=vehicles", expect.anything(),
    ));
  });

  it("opens the existing analysis without submitting another analysis job", async () => {
    const select = vi.fn();
    render(<CameraDashboard onSelect={select} />);
    fireEvent.click(await screen.findByRole("button", { name: /Open camera 00 detection/ }));
    await waitFor(() => expect(select).toHaveBeenCalledWith(job));
    expect(mockFetch).toHaveBeenCalledWith("/api/jobs/person-event", expect.anything());
    expect(mockFetch.mock.calls.some(([input]) => String(input).includes("/analyze/"))).toBe(false);
  });

  it("shows a saved-mask badge and keeps mask editing separate from event selection", async () => {
    const edit = vi.fn();
    const select = vi.fn();
    render(<CameraDashboard onSelect={select} onEditMask={edit}
      cameras={[{ camera_id: "00", source: person.source, has_mask: true }]} />);
    fireEvent.click(screen.getByLabelText("Actions for Camera 00"));
    fireEvent.click(await screen.findByRole("button", { name: "Edit mask for camera 00" }));
    expect(screen.getByText("Mask saved")).toBeInTheDocument();
    expect(edit).toHaveBeenCalledWith("00", person.source);
    expect(select).not.toHaveBeenCalled();
    expect(mockFetch.mock.calls.some(([url]) => String(url).startsWith("/api/jobs/"))).toBe(false);
  });

  it("polls for new events and stops polling after unmount", async () => {
    vi.useFakeTimers();
    mockFetch.mockImplementationOnce(() => response([]));
    const view = render(<CameraDashboard onSelect={vi.fn()} />);
    await act(async () => {});
    expect(screen.getByText("No matching detections yet.")).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByText("Camera 00")).toBeInTheDocument();
    view.unmount();
    const calls = mockFetch.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(10000); });
    expect(mockFetch).toHaveBeenCalledTimes(calls);
  });

  it("reports load failures without presenting them as no activity", async () => {
    mockFetch.mockImplementation(() => response({ detail: "Database unavailable" }, 500));
    render(<CameraDashboard onSelect={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Database unavailable");
    expect(screen.queryByText("No matching detections yet.")).not.toBeInTheDocument();
  });

  it("reports an unavailable analysis instead of opening a false result", async () => {
    mockFetch.mockImplementation(input => String(input).startsWith("/api/jobs/")
      ? response({ detail: "Analysis no longer available" }, 404) : response([person]));
    const select = vi.fn();
    render(<CameraDashboard onSelect={select} />);
    fireEvent.click(await screen.findByRole("button", { name: /Open camera 00 detection/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Analysis no longer available");
    expect(select).not.toHaveBeenCalled();
  });
});
