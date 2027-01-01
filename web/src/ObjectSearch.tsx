import { useEffect, useRef, useState } from "react";
import { api, artifactUrl, formatCaptureTime } from "./api";
import type { Camera, Job, ObjectSearchItem, ObjectSearchPage } from "./types";
import { useUrlState } from "./useUrlState";

const groups = [
  { value: "all", label: "All objects" }, { value: "people", label: "People" },
  { value: "animals", label: "Animals" }, { value: "vehicles", label: "Vehicles" },
];
const errorMessage = (error: unknown) => error instanceof Error ? error.message : String(error);
const secondsLabel = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

function MatchThumbnail({ item }: { item: ObjectSearchItem }) {
  const [failed, setFailed] = useState(false);
  if (item.kind === "video") return <div className="object-search-placeholder">Video clip</div>;
  if (!item.artifact_available || !item.artifact || failed) {
    return <div className="object-search-placeholder">Preview unavailable</div>;
  }
  return <img loading="lazy" src={artifactUrl(item.job_id, item.artifact)}
    alt={`Detected ${item.detections.map(value => value.label).join(", ")} in ${item.source}`}
    onError={() => setFailed(true)} />;
}

export function ObjectSearch({ cameras, onSelect }: {
  cameras: Camera[];
  onSelect: (job: Job, source?: string, offset?: number) => void;
}) {
  const { query, update } = useUrlState();
  const object = query.get("object") || "group:all";
  const camera = query.get("object_camera") || "";
  const start = query.get("object_start") || "";
  const end = query.get("object_end") || "";
  const cursor = query.get("object_cursor") || "";
  const [labels, setLabels] = useState<string[]>([]);
  const [page, setPage] = useState<ObjectSearchPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [labelsError, setLabelsError] = useState("");
  const [opening, setOpening] = useState<string | null>(null);
  const [openError, setOpenError] = useState("");
  const [revision, setRevision] = useState(0);
  const selection = useRef<AbortController | null>(null);
  const invalidRange = Boolean(start && end && start > end);
  const kind = object.startsWith("label:") ? "label" : "category";
  const value = object.startsWith("label:") ? object.slice(6) : object.slice(6) || "all";

  useEffect(() => {
    const controller = new AbortController();
    setLabelsError("");
    api<{ labels: string[] }>("/api/search/object-labels", { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setLabels(data.labels); })
      .catch(error => { if (!controller.signal.aborted) setLabelsError(errorMessage(error)); });
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    const controller = new AbortController();
    setPage(null); setError(""); setOpenError("");
    selection.current?.abort(); setOpening(null);
    if (invalidRange) { setLoading(false); return () => controller.abort(); }
    setLoading(true);
    const parameters = new URLSearchParams({ [kind]: value, limit: "30" });
    if (camera) parameters.set("camera", camera);
    if (start) parameters.set("start", start);
    if (end) parameters.set("end", end);
    if (cursor) parameters.set("cursor", cursor);
    api<ObjectSearchPage>(`/api/search/objects?${parameters}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setPage(data); })
      .catch(error => { if (!controller.signal.aborted) setError(errorMessage(error)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [kind, value, camera, start, end, cursor, invalidRange, revision]);
  useEffect(() => () => selection.current?.abort(), []);

  function filter(values: Record<string, string>) {
    update({ ...values, object_cursor: "" });
  }
  async function open(item: ObjectSearchItem, offset?: number) {
    selection.current?.abort();
    const controller = new AbortController();
    selection.current = controller;
    setOpening(item.job_id); setOpenError("");
    try {
      const job = await api<Job>(`/api/jobs/${encodeURIComponent(item.job_id)}`, { signal: controller.signal });
      if (!controller.signal.aborted) onSelect(job, item.kind === "image" ? item.source : undefined, offset);
    } catch (error) {
      if (!controller.signal.aborted) setOpenError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setOpening(null);
    }
  }

  return <section className="object-search" aria-labelledby="object-search-title">
    <h2 id="object-search-title">Search objects</h2>
    <p className="hint">Find detected people, animals, vehicles or specific object types in saved images and videos.
      By default: today and the previous two dates in each camera&apos;s timezone. Dates below are inclusive.</p>
    <div className="object-search-filters">
      <label>Object type<select value={object} onChange={event => filter({ object: event.target.value })}>
        <optgroup label="Groups">{groups.map(group =>
          <option key={group.value} value={`group:${group.value}`}>{group.label}</option>)}</optgroup>
        <optgroup label="Specific types">
          {[...new Set([...labels, ...(kind === "label" ? [value] : [])])].sort().map(label =>
            <option key={label} value={`label:${label}`}>{label}</option>)}
        </optgroup>
      </select></label>
      <label>Search camera<select value={camera} onChange={event => filter({ object_camera: event.target.value })}>
        <option value="">All cameras</option>
        {camera && !cameras.some(item => item.camera_id === camera) &&
          <option value={camera}>Camera {camera}</option>}
        {cameras.map(item => <option key={item.camera_id} value={item.camera_id}>
          {item.name || `Camera ${item.camera_id}`}</option>)}
      </select></label>
      <label>Search from date<input type="date" value={start}
        onChange={event => filter({ object_start: event.target.value })} /></label>
      <label>Search through date<input type="date" value={end}
        onChange={event => filter({ object_end: event.target.value })} /></label>
      <button onClick={() => filter({ object: "", object_camera: "", object_start: "", object_end: "" })}>
        Reset search</button>
      <button disabled={loading} onClick={() => setRevision(value => value + 1)}>Refresh search</button>
    </div>
    <p className="hint">Search does not analyze files or identify individuals. Unprocessed files, removed results,
      failed jobs and objects excluded by the original analysis settings are not included.
      Repeated images show their latest completed analysis only.</p>
    {invalidRange && <p role="alert" className="error">From date must be on or before through date.</p>}
    {labelsError && <p role="alert" className="error">Unable to load object types: {labelsError}</p>}
    {loading && <p role="status">Searching saved detections...</p>}
    {error && <div role="alert" className="error"><p>{error}</p>
      <button onClick={() => { filter({ object_cursor: "" }); setRevision(value => value + 1); }}>Retry search</button>
    </div>}
    {page && <p className="hint">{page.coverage.indexed_sources} indexed sources available.
      {page.coverage.unsearchable_sources > 0 && ` ${page.coverage.unsearchable_sources} sources lack searchable metadata.`}
      {page.coverage.notes.map(note => <span className="object-search-note" key={note}>{note}</span>)}</p>}
    {page && !page.items.length && <p role="status">No matching objects in the retained analyses for this range.
      Try another object, camera or date range. This does not prove the object was absent.</p>}
    {openError && <p role="alert" className="error">Unable to open saved result: {openError}</p>}
    <div className="object-search-grid" aria-busy={loading}>
      {page?.items.map(item => <article className="object-search-card" key={`${item.job_id}:${item.source}`}>
        <MatchThumbnail item={item} />
        <div className="object-search-details">
          <h3>{item.camera_id
            ? cameras.find(camera => camera.camera_id === item.camera_id)?.name || `Camera ${item.camera_id}`
            : "Unassigned camera"}</h3>
          <p><time>{formatCaptureTime(item.captured_at)}</time> <small>{item.timezone} · {
            item.capture_time_source === "file_mtime" ? "File modification time (estimate)" : "Camera clock"}</small></p>
          <p className="object-search-source">{item.source}</p>
          <p>{item.detections.map(value => `${value.label} (${value.count})`).join(", ")}</p>
          <button disabled={opening !== null} onClick={() => void open(item)}>
            {opening === item.job_id ? "Opening..." : item.kind === "video" ? "Open video report" : "Open matching image"}
          </button>
          {item.kind === "video" && <div className="object-search-offsets" aria-label="Video matches">
            {!item.artifact_available && <p className="hint">Video preview unavailable; open the saved report.</p>}
            {item.offsets.map((offset, index) => <div key={index}>
              {offset.start_seconds !== null && Number.isFinite(offset.start_seconds) && item.artifact_available
                ? <button disabled={opening !== null} onClick={() => void open(item, offset.start_seconds!)}>
                  {offset.label} at {secondsLabel(offset.start_seconds)}
                </button>
                : <small>{offset.label}: playback offset unavailable</small>}
            </div>)}
          </div>}
        </div>
      </article>)}
    </div>
    <div className="control-row">
      {cursor && <button disabled={loading} onClick={() => filter({ object_cursor: "" })}>First search page</button>}
      {page?.next_cursor && <button disabled={loading}
        onClick={() => update({ object_cursor: page.next_cursor! })}>Next search page</button>}
    </div>
  </section>;
}
