import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SourceSettings } from "./SourceSettings";

const fetchMock = vi.fn<typeof fetch>();
const config = { workspace: "uploads", workspace_path: "/srv/uploads", watch_enabled: false,
  analyze_videos: true, setup_complete: false, source_retention_enabled: false,
  retention_enabled: false, retention_days: 2, source_retention_days: 2 };
function response(data: unknown) {
  return Promise.resolve(new Response(JSON.stringify(data), { headers: { "Content-Type": "application/json" } }));
}
beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  fetchMock.mockImplementation((input, options) => {
    const url = String(input);
    if (url.startsWith("/api/source-folders")) return response({ path: "/srv/yard",
      parent: "/srv", folders: [{ name: "gate", path: "/srv/yard/gate" }] });
    if (url.startsWith("/api/tree")) return response({ entries: [{
      name: "sample.jpg", path: "sample.jpg", kind: "image", size: 100,
    }] });
    if (url.startsWith("/api/retention/preview")) return response({ pictures: 4, jobs: 2,
      artifacts: 3, sample_paths: ["old.jpg"], source_enabled: true, source_days: 2, artifact_days: 2 });
    return response({ ...config, ...(options?.body ? JSON.parse(String(options.body)) : {}),
      workspace_path: options?.body ? JSON.parse(String(options.body)).workspace || config.workspace_path : config.workspace_path });
  });
});
afterEach(() => { vi.unstubAllGlobals(); fetchMock.mockReset(); });

it("connects a server folder, inspects samples and enables watching without deleting originals", async () => {
  const saved = vi.fn();
  render(<SourceSettings firstRun onSaved={saved} />);
  expect(await screen.findByRole("checkbox", { name: "Watch source folder" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Browse server folders" }));
  fireEvent.click(await screen.findByRole("button", { name: "Use this server folder" }));
  expect(screen.getByLabelText("Server source folder")).toHaveValue("/srv/yard");
  expect(document.querySelector('input[type="file"]')).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Connect & inspect samples" }));
  expect(await screen.findByAltText("Sample sample.jpg")).toHaveAttribute("src", "/api/file?path=sample.jpg");
  const inspectPatch = fetchMock.mock.calls.find(([, options]) => options?.method === "PATCH")!;
  expect(JSON.parse(String(inspectPatch[1]?.body))).toEqual({
    workspace: "/srv/yard", watch_enabled: false, source_retention_enabled: false,
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "Watch source folder" }));
  fireEvent.click(screen.getByRole("button", { name: "Save source settings" }));
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(2));
  const patches = fetchMock.mock.calls.filter(([, options]) => options?.method === "PATCH");
  const body = JSON.parse(String(patches.at(-1)![1]?.body));
  expect(body).toMatchObject({ watch_enabled: true, setup_complete: true,
    source_retention_enabled: false, retention_enabled: false });
  expect(body).not.toHaveProperty("confirm_source_deletion");
});

it("blocks source deletion until dry-run and confirmation, then invalidates consent when days change", async () => {
  render(<SourceSettings onSaved={vi.fn()} />);
  const checkbox = await screen.findByRole("checkbox", { name: /Permanently delete old source/ });
  fireEvent.click(checkbox);
  const save = screen.getByRole("button", { name: "Save source settings" });
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Preview retention (dry run)" }));
  expect(await screen.findByText(/4 source pictures/)).toBeInTheDocument();
  expect(save).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: /I understand source pictures/ }));
  expect(save).toBeEnabled();
  fireEvent.change(screen.getByLabelText("Keep source pictures for days"), { target: { value: "3" } });
  expect(save).toBeDisabled();
  expect(screen.queryByRole("checkbox", { name: /I understand source pictures/ })).toBeNull();
  fireEvent.change(screen.getByLabelText("Keep source pictures for days"), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Preview retention (dry run)" }));
  fireEvent.click(await screen.findByRole("checkbox", { name: /I understand source pictures/ }));
  fireEvent.click(save);
  await screen.findByText(/Source settings saved/);
  const patch = fetchMock.mock.calls.find(([, options]) => options?.method === "PATCH")!;
  expect(JSON.parse(String(patch[1]?.body))).toMatchObject({
    source_retention_enabled: true, confirm_source_deletion: true,
  });
});

it("refuses an incompatible preview instead of granting deletion consent", async () => {
  const original = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation((input, options) => String(input).startsWith("/api/retention/preview")
    ? response({ pictures: 0, jobs: 0, artifacts: 0, sample_paths: [], source_enabled: false, source_days: 2 })
    : original(input, options));
  render(<SourceSettings onSaved={vi.fn()} />);
  fireEvent.click(await screen.findByRole("checkbox", { name: /Permanently delete old source/ }));
  fireEvent.click(screen.getByRole("button", { name: "Preview retention (dry run)" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Source deletion remains blocked");
  expect(screen.getByRole("button", { name: "Save source settings" })).toBeDisabled();
  expect(fetchMock.mock.calls.some(([, options]) => options?.method === "PATCH")).toBe(false);
});

it("rejects non-integer or out-of-range retention days before saving", async () => {
  render(<SourceSettings onSaved={vi.fn()} />);
  const days = await screen.findByLabelText("Keep source pictures for days");
  for (const value of ["", "0", "3651", "1.5"]) {
    fireEvent.change(days, { target: { value } });
    expect(screen.getByRole("button", { name: "Save source settings" })).toBeDisabled();
  }
  expect(fetchMock.mock.calls.some(([, options]) => options?.method === "PATCH")).toBe(false);
  fireEvent.change(days, { target: { value: "3650" } });
  expect(screen.getByRole("button", { name: "Save source settings" })).toBeEnabled();
});

it("disables inherited source deletion when connecting a different server folder", async () => {
  const original = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation((input, options) => String(input) === "/api/config" && !options?.method
    ? response({ ...config, setup_complete: true, watch_enabled: true, source_retention_enabled: true })
    : original(input, options));
  render(<SourceSettings onSaved={vi.fn()} />);
  expect(await screen.findByRole("checkbox", { name: /Permanently delete old source/ })).toBeChecked();
  fireEvent.change(screen.getByLabelText("Server source folder"), { target: { value: "/srv/new-camera" } });
  fireEvent.click(screen.getByRole("button", { name: "Connect & inspect samples" }));
  await screen.findByAltText("Sample sample.jpg");
  expect(screen.getByRole("checkbox", { name: /Permanently delete old source/ })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Watch source folder" })).not.toBeChecked();
  expect(screen.queryByRole("checkbox", { name: /I understand source pictures/ })).toBeNull();
  const patch = fetchMock.mock.calls.find(([, options]) => options?.method === "PATCH")!;
  expect(JSON.parse(String(patch[1]?.body))).toEqual({
    workspace: "/srv/new-camera", watch_enabled: false, source_retention_enabled: false,
  });
});
