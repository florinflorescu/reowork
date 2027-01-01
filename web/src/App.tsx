import { useCallback, useEffect, useRef, useState } from "react";
import {
  api, artifactUrl, checkedFetch, formatCaptureTime as snapshotTime, maskCamera, maskUrl, mediaUrl,
} from "./api";
import type { Analysis, AnalysisRequest, Camera, Entry, Job, JobSummary } from "./types";
import { GmailStatus } from "./GmailStatus";
import { CameraDashboard } from "./CameraDashboard";
import { CameraHistory } from "./CameraHistory";
import { MaskEditor } from "./MaskEditor";
import { SourceSettings } from "./SourceSettings";
import { CameraProfiles } from "./CameraProfiles";
import { HealthStatus } from "./HealthStatus";
import { ImageViewer } from "./ImageViewer";
import { ObjectSearch } from "./ObjectSearch";
import { useUrlState } from "./useUrlState";
import { usePolling } from "./usePolling";

const basename = (value: string) => value.split("/").at(-1) || value;
const message = (error: unknown) => error instanceof Error ? error.message : String(error);
const desktopQuery = "(min-width: 900px)";
function savedTheme() {
  try {
    const theme = localStorage.getItem("reowork-theme");
    return theme && ["system", "light", "dark"].includes(theme) ? theme : "system";
  } catch { return "system"; }
}

function Media({ path, video, annotated = false, offset }: {
  path: string; video: boolean; annotated?: boolean; offset?: number;
}) {
  const [failed, setFailed] = useState(false);
  const player = useRef<HTMLVideoElement>(null);
  useEffect(() => setFailed(false), [path]);
  useEffect(() => {
    if (player.current && player.current.readyState >= 1 && offset !== undefined) {
      player.current.currentTime = offset;
    }
  }, [offset]);
  return <div className="media-frame">
    {failed && <p role="alert" className="media-error">
      Unable to preview {annotated ? "this result" : "this source format"}.
      {!annotated && video && " The processed H.264 video will appear when analysis finishes."}
    </p>}
    {video
      ? <video ref={player} key={path} src={path} controls playsInline preload="metadata"
          onLoadedMetadata={event => { if (offset !== undefined) event.currentTarget.currentTime = offset; }}
          onError={() => setFailed(true)} />
      : <img src={path} alt={annotated ? "Analysis with object annotations" : "Selected source"}
          onError={() => setFailed(true)} />}
  </div>;
}

function SnapshotClip({ path, poster }: { path: string; poster: string }) {
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  useEffect(() => { setLoaded(false); setFailed(false); }, [path]);
  return <div className="snapshot-clip">
    {!loaded ? <button onClick={() => setLoaded(true)}>Load snapshot video</button>
      : <video src={path} poster={poster} controls playsInline preload="none"
          aria-label="Snapshot video player" onError={() => setFailed(true)} />}
    {failed && <p role="alert" className="error">Unable to play the snapshot video.</p>}
  </div>;
}

function ComparisonDetails({ comparison }: { comparison: NonNullable<Analysis["comparison"]> }) {
  const changes = comparison.changes;
  return <>
    <div className="metrics">
      {(["moved", "appeared", "disappeared", "unchanged"] as const).map(kind =>
        <span key={kind} className={`metric ${kind}`}>
          <strong>{changes.filter(change => change.kind === kind).length}</strong> {kind}
        </span>)}
    </div>
    <p className="hint">{comparison.motion_regions.length} pixel-change regions.
      Matching is an estimate, not proof of identity. Shadows and lighting can cause changes.
      All coordinates use the after image&apos;s size.</p>
    <div className="table-wrap"><table>
      <thead><tr><th>Object</th><th>Change</th><th>Displacement (x, y)</th></tr></thead>
      <tbody>{changes.map((change, i) => <tr key={i}>
        <td>{change.label}</td><td><span className={`badge ${change.kind}`}>{change.kind}</span></td>
        <td>{change.displacement
          ? `${change.displacement[0].toFixed(1)}, ${change.displacement[1].toFixed(1)} px` : "—"}</td>
      </tr>)}</tbody>
    </table></div>
  </>;
}

function Results({ job, selectedSource }: { job: Job; selectedSource?: string }) {
  const { query, update } = useUrlState();
  const snapshotSource = query.get("snapshot") || "";
  const rawOffset = query.get("video_offset");
  const offset = rawOffset !== null && Number.isFinite(Number(rawOffset)) && Number(rawOffset) >= 0
    ? Number(rawOffset) : undefined;
  const setSnapshotSource = (source: string) => update({ snapshot: source });
  const result = job.result;
  const investigation = result?.investigation;
  const currentIndex = investigation?.snapshots.findIndex(snapshot =>
    snapshot.source === (snapshotSource || selectedSource)) ?? -1;
  const index = currentIndex < 0 ? (investigation?.snapshots.length ?? 1) - 1 : currentIndex;
  useEffect(() => {
    const keydown = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLElement && (event.target.closest("input,textarea,select,button,[contenteditable]"))) return;
      if (!investigation || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      const next = investigation.snapshots[index + (event.key === "ArrowLeft" ? -1 : 1)];
      if (next) { event.preventDefault(); update({ snapshot: next.source }); }
    };
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, [investigation, index, update]);
  if (!result) return null;
  const selected = investigation?.snapshots.find(snapshot =>
    snapshot.source === (snapshotSource || selectedSource),
  ) ?? investigation?.snapshots.at(-1);
  const step = investigation?.steps.find(item => item.source === selected?.source);
  const comparison = investigation ? step?.comparison : result.comparison;
  const detections = selected?.detections ?? result.detections;
  const artifact = investigation
    ? `lookback-${investigation.snapshots.findIndex(snapshot => snapshot.source === selected?.source)}`
    : "annotated";
  return <>
    <div className="result-heading">
      <h2>Analysis</h2>
      <a href={artifactUrl(job.id, "json")} target="_blank" rel="noreferrer">Open JSON ↗</a>
    </div>
    {result.masks && Object.keys(result.masks).length > 0 && <p className="hint">
      Camera mask applied to this analysis. Objects centered inside excluded zones were ignored.
    </p>}
    {investigation && <section className="investigation"
      aria-label={`${investigation.window_seconds / 60}-minute investigation`}>
      <h3>Past {investigation.window_seconds / 60} minutes · {investigation.snapshots.length} snapshots</h3>
      <p className="hint">{snapshotTime(investigation.window_start)} to {
        snapshotTime(investigation.captured_at)} (camera-local).
        {" "}Every available snapshot in this window is analyzed, comparing chronological neighbors.
        Counts below are for the selected step, not unique individuals across the window.</p>
      <div className="snapshot-picker" role="group" aria-label="Select investigation snapshot">
        {investigation.snapshots.map((snapshot, index) => <button key={snapshot.source}
          aria-pressed={selected?.source === snapshot.source}
          onClick={() => setSnapshotSource(snapshot.source)}>
          <span>{snapshotTime(snapshot.captured_at)}</span>
          <small>{index === 0 ? "Window baseline" : "Compare with previous"} · {
            snapshot.detections.length} objects</small>
        </button>)}
      </div>
      <div className="control-row">
        <button disabled={index <= 0} onClick={() => setSnapshotSource(investigation.snapshots[index - 1].source)}>Previous snapshot</button>
        <button disabled={index >= investigation.snapshots.length - 1}
          onClick={() => setSnapshotSource(investigation.snapshots[index + 1].source)}>Next snapshot</button>
        <small>Left / right arrow keys switch snapshots.</small>
      </div>
      {investigation.snapshots.length === 1 && <p className="hint">
        No earlier snapshot in this {investigation.window_seconds / 60}-minute window.
        Only this image was analyzed.</p>}
      {investigation.video && <section className="snapshot-video" aria-label="Snapshot video">
        <h3>Watch the changes</h3>
        <p className="hint">{investigation.video.duration_seconds} seconds · {
          investigation.video.hold_seconds} second per picture · {
          investigation.video.width}×{investigation.video.height} · {
          (investigation.video.size_bytes / 1024 / 1024).toFixed(2)} MB.
          {" "}Time-lapse, not continuous footage; gaps between captures are compressed.</p>
        <SnapshotClip path={artifactUrl(job.id, investigation.video.artifact)}
          poster={artifactUrl(job.id, "lookback-0")} />
      </section>}
    </section>}
    {job.kind === "video" ? <Media path={artifactUrl(job.id, artifact)} video annotated offset={offset} />
      : <ImageViewer key={selected?.source || job.source}
        original={mediaUrl(selected?.source || job.source)} annotated={artifactUrl(job.id, artifact)}
        before={step ? mediaUrl(step.reference) : job.reference ? mediaUrl(job.reference) : undefined}
        detections={detections} />}
    {comparison ? <ComparisonDetails comparison={comparison} /> : job.kind === "video" ? <>
      <p className="hint">{result.frame_count} frames · {result.fps?.toFixed(1)} fps ·
        {" "}{result.tracks.length} tracks. IDs are local to this clip; no face recognition.
        Annotated video has no audio.</p>
      <div className="table-wrap"><table>
        <thead><tr><th>ID</th><th>Object</th><th>Frames</th><th>Displacement</th></tr></thead>
        <tbody>{result.tracks.map(track => <tr key={track.track_id}>
          <td>#{track.track_id}</td><td>{track.label}</td>
          <td>{track.first_frame}–{track.last_frame}</td>
          <td>{Math.hypot(...track.displacement).toFixed(1)} px</td>
        </tr>)}</tbody>
      </table></div>
      {!result.tracks.length && <p>No tracked objects detected in this clip.</p>}
    </> : <>
      <p className="hint">{detections.length} objects detected</p>
      {!detections.length && <p>No objects passed the detector&apos;s confidence threshold.
        This does not mean the scene is empty; small or poorly lit objects can still be missed.</p>}
    </>}
  </>;
}

export function App() {
  const { query, update } = useUrlState();
  const tab = ["cameras", "history", "search", "library", "settings"].includes(query.get("tab") || "")
    ? query.get("tab")! : "cameras";
  const libraryOpen = tab === "library";
  const setLibraryOpen = (open: boolean) => update({ tab: open ? "library" : "cameras" });
  const folder = query.get("folder") || "";
  const setFolder = (value: string) => update({ folder: value, cursor: "" });
  const [entries, setEntries] = useState<Entry[]>([]);
  const [browseError, setBrowseError] = useState("");
  const [historyError, setHistoryError] = useState("");
  const [workspace, setWorkspace] = useState("Workspace");
  const [watching, setWatching] = useState(false);
  const [analyzeVideos, setAnalyzeVideos] = useState(true);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [setupComplete, setSetupComplete] = useState(true);
  const [theme, setTheme] = useState(savedTheme);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [total, setTotal] = useState<number | undefined>();
  const [libraryLoading, setLibraryLoading] = useState(false);
  const [libraryRevision, setLibraryRevision] = useState(0);
  const [savingSettings, setSavingSettings] = useState(false);
  const [settingsError, setSettingsError] = useState("");
  const [retention, setRetention] = useState<{ enabled: boolean; error?: string | null } | null>(null);
  const [cancellingJob, setCancellingJob] = useState(false);
  const [mode, setMode] = useState<"single" | "compare">("single");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [request, setRequest] = useState<AnalysisRequest | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [activitySource, setActivitySource] = useState<string | undefined>();
  const [historySelection, setHistorySelection] = useState(0);
  const viewer = useRef<HTMLElement>(null);
  const [submitting, setSubmitting] = useState(false);
  const [analysisError, setAnalysisError] = useState("");
  const [history, setHistory] = useState<JobSummary[]>([]);
  const [openingHistory, setOpeningHistory] = useState<string | null>(null);
  const [historyOpenError, setHistoryOpenError] = useState("");
  const search = query.get("search") || "";
  const setSearch = (value: string) => update({ search: value, cursor: "" });
  const sort = query.get("sort") || "name";
  const cursor = query.get("cursor") || "";
  const [cameras, setCameras] = useState<Camera[]>([]);
  const historyCamera = query.get("camera") || "";
  const cameraHistoryPanel = useRef<HTMLDivElement>(null);
  const [cameraError, setCameraError] = useState("");
  const [maskTarget, setMaskTarget] = useState<{ camera: string; source: string } | null>(null);
  const [maskRevision, setMaskRevision] = useState(0);
  const [maskNotice, setMaskNotice] = useState("");

  const loadCameras = useCallback(async (signal: AbortSignal) => {
    await api<Camera[]>("/api/cameras", { signal })
      .then(data => {
        if (!signal.aborted) { setCameras(data); setCameraError(""); }
      })
      .catch(error => { if (!signal.aborted) setCameraError(message(error)); });
  }, []);
  usePolling(loadCameras, 10000, true, maskRevision);

  const editMask = useCallback((camera: string, source: string) => {
    setMaskNotice("");
    setMaskTarget({ camera, source });
  }, []);

  async function updateCameraSettings(camera: string, settings: {
    name?: string; build_video?: boolean;
  }) {
    const updated = await api<Pick<Camera, "camera_id" | "name" | "build_video">>(
      `/api/cameras/${encodeURIComponent(camera)}`,
      { method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settings) },
    );
    setCameras(current => current.map(item =>
      item.camera_id === updated.camera_id ? { ...item, ...updated } : item));
    setMaskRevision(value => value + 1);
  }

  async function deleteCameraMask(camera: string) {
    if (!window.confirm(`Delete the mask for camera ${camera} in every folder?`)) return;
    try {
      await checkedFetch(maskUrl(camera), { method: "DELETE" });
      setMaskRevision(value => value + 1);
      setMaskNotice(`Mask deleted for camera ${camera}. Existing analyses are unchanged.`);
    } catch (error) { setCameraError(message(error)); }
  }

  useEffect(() => {
    try { localStorage.setItem("reowork-theme", theme); } catch { /* Storage can be disabled in private browsers. */ }
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => { document.documentElement.dataset.theme = theme === "system"
      ? system.matches ? "dark" : "light" : theme; };
    apply(); system.addEventListener("change", apply);
    return () => system.removeEventListener("change", apply);
  }, [theme]);

  useEffect(() => {
    const controller = new AbortController();
    api<{ workspace: string; watch_enabled: boolean; analyze_videos: boolean;
      device?: { configured: string; active: string; cuda_available: boolean; gpu_name?: string | null };
      queue_depth?: number;
      setup_complete?: boolean;
      retention_enabled?: boolean;
      retention?: { enabled: boolean; error?: string | null } }>(
      "/api/config", { signal: controller.signal },
    )
      .then(config => {
        if (controller.signal.aborted) return;
        setWorkspace(config.workspace); setWatching(config.watch_enabled);
        setAnalyzeVideos(config.analyze_videos); setSettingsLoaded(true);
        setSetupComplete(config.setup_complete !== false);
        setRetention(config.retention ?? (typeof config.retention_enabled === "boolean"
          ? { enabled: config.retention_enabled } : null));
      })
      .catch(error => { if (!controller.signal.aborted) setBrowseError(message(error)); });
    return () => controller.abort();
  }, []);

  const loadLibrary = useCallback(async (signal: AbortSignal) => {
    setLibraryLoading(true);
      try {
        const data = await api<{ entries: Entry[]; next_cursor?: string | null; total?: number }>(
          `/api/tree?${new URLSearchParams({ path: folder, search, sort, limit: "100", ...(cursor ? { cursor } : {}) })}`, { signal },
        );
        if (!signal.aborted) { setEntries(data.entries); setNextCursor(data.next_cursor ?? null); setTotal(data.total); setBrowseError(""); }
      } catch (error) {
        if (!signal.aborted) setBrowseError(message(error));
      } finally {
        if (!signal.aborted) setLibraryLoading(false);
      }
  }, [folder, search, sort, cursor]);
  usePolling(loadLibrary, 5000, libraryOpen, libraryRevision);

  const loadRecent = useCallback(async (signal: AbortSignal) => {
      try {
        const data = await api<JobSummary[]>("/api/jobs?summary=true", { signal });
        if (!signal.aborted) { setHistory(data); setHistoryError(""); }
      } catch (error) {
        if (!signal.aborted) setHistoryError(message(error));
      }
  }, []);
  usePolling(loadRecent, 4000, tab === "history");

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    setSubmitting(true);
    setAnalysisError("");
    setActivitySource(undefined);
    setJob(null);
    const { kind, ...body } = request;
    api<Job>(`/api/analyze/${kind}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body), signal: controller.signal,
    }).then(data => {
      if (!controller.signal.aborted) { setJob(data); update({ job: data.id, snapshot: "" }); }
    }).catch(error => {
      if (!controller.signal.aborted) setAnalysisError(message(error));
    }).finally(() => { if (!controller.signal.aborted) setSubmitting(false); });
    return () => controller.abort();
  }, [request, update]);

  const activeId = job && ["queued", "running", "cancelling"].includes(job.status) ? job.id : null;
  const displayedId = job?.id;
  useEffect(() => {
    if (displayedId) viewer.current?.scrollIntoView?.({
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      block: "start",
    });
  }, [displayedId, activitySource, historySelection]);

  const pollJob = useCallback(async (signal: AbortSignal) => {
    await api<Job>(`/api/jobs/${encodeURIComponent(activeId || "")}`, { signal })
        .then(data => {
          if (!signal.aborted) { setJob(data); setAnalysisError(""); }
        })
        .catch(error => { if (!signal.aborted) setAnalysisError(message(error)); });
  }, [activeId]);
  usePolling(pollJob, 750, !!activeId);

  function choose(entry: Entry) {
    if (entry.kind === "video" && (!settingsLoaded || !analyzeVideos || savingSettings)) return;
    if (entry.kind === "directory") {
      setFolder(entry.path);
      setSearch("");
    } else if (mode === "compare") {
      update({ job: "", snapshot: "" });
      if (entry.kind !== "image") return;
      if (!before || after) {
        setBefore(entry.path); setAfter(""); setJob(null); setRequest(null);
        setSubmitting(false); setAnalysisError("");
      } else {
        update({ job: "", snapshot: "" });
        setAfter(entry.path);
        setRequest({ kind: "compare", a: before, b: entry.path });
        if (!window.matchMedia(desktopQuery).matches) setLibraryOpen(false);
      }
    } else {
      setRequest({ kind: entry.kind, path: entry.path });
      if (!window.matchMedia(desktopQuery).matches) setLibraryOpen(false);
    }
  }

  function changeMode(next: "single" | "compare") {
    update({ job: "", snapshot: "" });
    setMode(next); setRequest(null); setJob(null); setBefore(""); setAfter("");
    setAnalysisError(""); setSubmitting(false);
  }

  function openLibrary() {
    setLibraryOpen(true);
    window.scrollTo({
      top: 0,
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
    });
  }

  const openHistory = useCallback((item: Job, source?: string, offset?: number) => {
    setRequest(null); setJob(item); setAnalysisError(""); setSubmitting(false);
    setOpeningHistory(null);
    setActivitySource(source);
    setHistorySelection(value => value + 1);
    update({ job: item.id, snapshot: source || "", video_offset: offset === undefined ? "" : String(offset) });
  }, [update]);

  useEffect(() => {
    const id = query.get("job");
    if (!id) { setJob(null); return; }
    if (id === job?.id) return;
    const controller = new AbortController();
    api<Job>(`/api/jobs/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) { setJob(data); setAnalysisError(""); } })
      .catch(error => { if (!controller.signal.aborted) setAnalysisError(message(error)); });
    return () => controller.abort();
  }, [query, job?.id, historySelection]);

  useEffect(() => {
    if (!openingHistory) return;
    const controller = new AbortController();
    setHistoryOpenError("");
    api<Job>(`/api/jobs/${encodeURIComponent(openingHistory)}`, { signal: controller.signal })
      .then(item => { if (!controller.signal.aborted) openHistory(item); })
      .catch(error => { if (!controller.signal.aborted) setHistoryOpenError(message(error)); })
      .finally(() => { if (!controller.signal.aborted) setOpeningHistory(null); });
    return () => controller.abort();
  }, [openingHistory, openHistory]);

  const openCameraHistory = useCallback((camera: string) => {
    update({ tab: "history", camera });
    cameraHistoryPanel.current?.scrollIntoView?.({
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      block: "start",
    });
  }, [update]);

  async function changeVideoAnalysis(enabled: boolean) {
    setSavingSettings(true);
    setSettingsError("");
    try {
      const config = await api<{ analyze_videos: boolean }>("/api/config", {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ analyze_videos: enabled }),
      });
      setAnalyzeVideos(config.analyze_videos);
    } catch (error) {
      setSettingsError(message(error));
    } finally {
      setSavingSettings(false);
    }
  }

  const source = job?.source ?? (request && "path" in request ? request.path : after);
  const reference = job?.reference ?? (request?.kind === "compare" ? request.a : "");
  const video = job?.kind === "video" || request?.kind === "video";
  const sourceCamera = !video && source ? maskCamera(source) : null;
  const busy = submitting || Boolean(activeId);
  const parts = folder.split("/").filter(part => part && part !== ".");

  return <div className="app">
    <header className="topbar">
      <div className="brand"><span className="brand-mark">R</span>
        <div><h1>ReoWork</h1><span>COURTYARD OBSERVER</span></div>
      </div>
      <nav className="primary-nav" aria-label="Main navigation">
        {["cameras", "history", "search", "library", "settings"].map(item =>
          <button key={item} aria-current={tab === item ? "page" : undefined}
            onClick={() => update({ tab: item })}>{item[0].toUpperCase() + item.slice(1)}</button>)}
      </nav>
      <div className="local-status"><i /> Local inference
        <span className="status-divider">/</span>{watching ? "Folder watch active" : "On-demand analysis"}
      </div>
    </header>
    <HealthStatus onSetup={() => update({ tab: "settings" })} />
    {!setupComplete && tab !== "settings" && <div className="setup-banner" role="status">
      Connect your camera source to get started.
      <button onClick={() => update({ tab: "settings" })}>Set up source folder</button>
    </div>}
    <div className="layout workspace-layout">
      <main>
      {tab === "library" && <section className="sidebar" id="media-library" aria-label="Media library">
        <div className="section-label">MEDIA LIBRARY <span>{workspace}</span></div>
        <nav className="breadcrumbs" aria-label="Folder breadcrumbs">
          <button onClick={() => setFolder("")}>Workspace</button>
          {parts.map((part, index) => <span key={index}> / <button
            onClick={() => setFolder(parts.slice(0, index + 1).join("/"))}>{part}</button></span>)}
        </nav>
        <input className="search" aria-label="Filter files" placeholder="Filter this folder…"
          value={search} onChange={event => setSearch(event.target.value)} />
        <label>Sort files<select value={sort} onChange={event => update({ sort: event.target.value, cursor: "" })}>
          <option value="name">Name</option><option value="newest">Newest</option><option value="oldest">Oldest</option>
        </select></label>
        {libraryLoading && <p role="status">Loading files…</p>}
        {browseError && <p role="alert" className="error">{browseError}</p>}
        <div className="file-list">
          {parts.length > 0 && <button className="file" onClick={() => setFolder(parts.slice(0, -1).join("/"))}>
            <span className="file-icon">↰</span><span>Parent folder</span></button>}
          {entries.map(entry =>
            <div className="file-row" key={entry.path}>
            <button title={entry.path}
              disabled={entry.kind === "video" && (
                mode === "compare" || !settingsLoaded || !analyzeVideos || savingSettings
              )}
              className={`file ${source === entry.path || before === entry.path ? "selected" : ""}`}
              onClick={() => choose(entry)}>
              <span className={`file-icon ${entry.kind}`}>
                {entry.kind === "directory" ? "▱" : entry.kind === "video" ? "▷" : "▧"}
              </span>
              <span className="file-name">{entry.name}<small>
                {entry.kind === "directory" ? "Folder" : `${entry.kind} · ${(entry.size / 1024).toFixed(0)} KB`}
              </small></span>
              {entry.path === before && mode === "compare" && <span className="slot">A</span>}
              {entry.path === after && mode === "compare" && <span className="slot">B</span>}
            </button>
            {entry.kind === "image" && maskCamera(entry.path) && <button className="file-mask"
              aria-label={`Edit mask for camera ${maskCamera(entry.path)} using ${entry.name}`}
              onClick={() => editMask(maskCamera(entry.path)!, entry.path)}>Mask</button>}
            </div>)}
          {!entries.length && !browseError && <p className="empty-folder">
            No media here. <button onClick={() => update({ tab: "settings" })}>Set up source folder</button>
            or adjust your search.</p>}
        </div>
        <div className="control-row">
          {total !== undefined && <span>{total} files / folders</span>}
          {cursor && <button onClick={() => update({ cursor: "" })}>First page</button>}
          {nextCursor && <button disabled={libraryLoading} onClick={() => update({ cursor: nextCursor })}>Next page</button>}
          {browseError && <button onClick={() => setLibraryRevision(value => value + 1)}>Retry library</button>}
        </div>
      </section>}
      {tab === "settings" && <>
        <SourceSettings firstRun={!setupComplete} onSaved={config => {
          setWorkspace(config.workspace); setWatching(config.watch_enabled);
          setAnalyzeVideos(config.analyze_videos); setSetupComplete(config.setup_complete !== false);
          setSettingsLoaded(true);
          if (typeof config.retention_enabled === "boolean") setRetention({ enabled: config.retention_enabled });
        }} />
        <label className="theme-picker">Appearance<select value={theme} onChange={event => setTheme(event.target.value)}>
          <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
        </select></label>
        <CameraProfiles cameras={cameras} onSaved={() => setMaskRevision(value => value + 1)} />
        <section className="analysis-settings" aria-label="Application settings">
          <div className="section-label">APPLICATION SETTINGS</div>
          <label>
            <input type="checkbox" role="switch" checked={analyzeVideos}
              disabled={!settingsLoaded || savingSettings}
              onChange={event => void changeVideoAnalysis(event.target.checked)} />
            Analyze videos
          </label>
          <small>Applies to FTP, Gmail and manual analysis. Saved across restarts.</small>
          <small>{analyzeVideos
            ? "Videos already running will finish if disabled."
            : "Video analysis is off. Files and emails are kept."}</small>
          {savingSettings && <small role="status">Saving settings...</small>}
          {settingsError && <p role="alert" className="error">{settingsError}</p>}
          {retention?.enabled && <small>Retention is enabled. Review source and output deletion separately above.</small>}
          {retention?.error && <p role="alert" className="error">
            Daily cleanup failed: {retention.error}</p>}
        </section>
        <section className="camera-masks" aria-label="Camera masks">
          <div className="section-label">CAMERA MASKS</div>
          <small>Masks follow the NVR camera ID across folders. New FTP image analyses only.</small>
          {!cameras.length && !cameraError && <p className="hint">
            Open an NVR image&apos;s Mask action to create a camera mask.</p>}
          {cameras.map(camera => <div className="camera-mask-row" key={camera.camera_id}>
            <div><strong>{camera.name || `Camera ${camera.camera_id}`}</strong>
              <small>{camera.has_mask ? "Mask saved" : "No mask"}</small></div>
            {camera.source && <button onClick={() => editMask(camera.camera_id, camera.source!)}>
              Edit<span className="sr-only"> mask for camera {camera.camera_id}</span></button>}
            {camera.has_mask && <button onClick={() => void deleteCameraMask(camera.camera_id)}>
              Delete<span className="sr-only"> mask for camera {camera.camera_id}</span></button>}
          </div>)}
        </section>
        <GmailStatus />
      </>}
      {tab === "history" && <>
        <div className="history-heading section-label">RECENT ANALYSES</div>
        {historyError && <p role="alert" className="error">{historyError}</p>}
        {historyOpenError && <p role="alert" className="error">{historyOpenError}</p>}
        {openingHistory && <p role="status" className="hint">Opening analysis...</p>}
        <div className="history">{history.map(item =>
          <button key={item.id} className="history-item" disabled={openingHistory === item.id}
            onClick={() => setOpeningHistory(item.id)}>
            <span className={`status-dot ${item.status}`} />
            <span>{basename(item.source)}<small>{item.kind} · {item.status}</small></span>
          </button>)}</div>
      </>}
      {tab === "search" && <ObjectSearch cameras={cameras} onSelect={openHistory} />}
        {maskNotice && <p role="status" className="mask-notice">{maskNotice}</p>}
        {tab === "cameras" && <CameraDashboard onSelect={openHistory} cameras={cameras} onEditMask={editMask}
          onRename={(camera, name) => updateCameraSettings(camera, { name })}
          onToggleVideo={(camera, enabled) => updateCameraSettings(camera, { build_video: enabled })}
          onHistory={openCameraHistory}
          onProfile={() => update({ tab: "settings" })}
          onSetup={() => update({ tab: "settings" })}
          cameraError={cameraError} />}
        {tab === "history" && <div ref={cameraHistoryPanel}>
          <CameraHistory cameras={cameras} camera={historyCamera} onCameraChange={openCameraHistory}
            onSelect={openHistory} retentionEnabled={retention?.enabled} />
        </div>}
        {tab === "library" && <><div className="workspace-header">
          <div><span className="eyebrow">YOUR SPACE, UNDERSTOOD</span>
            <h2>{mode === "compare" ? "What changed?" : "Explore your footage"}</h2></div>
          <div className="segmented" aria-label="Analysis mode">
            <button className={mode === "single" ? "active" : ""}
              onClick={() => changeMode("single")}>Detect & track</button>
            <button className={mode === "compare" ? "active" : ""}
              onClick={() => changeMode("compare")}>Compare images</button>
          </div>
        </div>
        {mode === "compare" && <div className="compare-picker">
          <div><span className="slot">A</span><span>Before <strong>{before ? basename(before) : "Choose an image"}</strong></span></div>
          <span>→</span>
          <div><span className="slot">B</span><span>After <strong>{after ? basename(after) : "Choose a second image"}</strong></span></div>
          <button onClick={() => { setBefore(""); setAfter(""); setRequest(null); setJob(null); setSubmitting(false); }}>
            Clear</button>
        </div>}</>}
        {analysisError && <div role="alert" className="error"><p>{analysisError}</p>
          <p>Check source accessibility and the live queue above. If the queue is full, wait before retrying.</p>
          <button disabled={submitting} onClick={() => {
            if (request) setRequest({ ...request });
            else setHistorySelection(value => value + 1);
          }}>Retry request</button>
          <button onClick={() => update({ tab: "settings" })}>Check source setup</button>
        </div>}
        {job && ["failed", "cancelled"].includes(job.status) && <div className={job.status === "failed" ? "error" : "progress-card"} role={job.status === "failed" ? "alert" : "status"}>
          <strong>{job.status === "cancelled" ? "Analysis cancelled" : "Analysis failed"}</strong><p>{job.error}</p>
          <button onClick={() => update({ tab: "settings" })}>Check source setup</button>
          <button disabled={job.kind === "video" && (
            !settingsLoaded || !analyzeVideos || savingSettings
          )}
            onClick={() => setRequest(job.kind === "compare"
            ? { kind: "compare", a: job.reference!, b: job.source }
            : { kind: job.kind, path: job.source })}>Retry</button>
        </div>}
        {busy && <div className="progress-card" role="status">
          <div><span className="spinner" /><strong>{submitting ? "Starting analysis…" :
            `${job?.status === "cancelling" ? "Cancelling" : job?.status === "queued" ? "Queued" : "Running"} · ${job?.stage}`}</strong>
            <span>{Math.round((job?.progress ?? 0) * 100)}%</span></div>
          <progress value={job?.progress ?? 0} max={1} />
          {job && (job.status === "queued" || job.status === "running") && <button
            disabled={cancellingJob}
            onClick={() => {
              setCancellingJob(true);
              api<Job>(`/api/jobs/${job.id}/cancel`, { method: "POST" })
                .then(data => { if (data?.status) setJob(data); })
                .catch(error => setAnalysisError(message(error)))
                .finally(() => setCancellingJob(false));
            }}>
            {cancellingJob ? "Cancelling…" : "Cancel"}
          </button>}
          <small>The first run may download model weights. Processing stays on this computer.</small>
        </div>}
        {source && tab !== "settings" ? <section className="viewer" ref={viewer}>
          <div className="result-heading"><h2>{basename(source)}</h2>
            <span className="source-label">{video ? "VIDEO" : "IMAGE"}</span></div>
          {sourceCamera && <div className="viewer-mask-action">
            <button onClick={() => editMask(sourceCamera, source)}>Edit camera mask</button>
            <small>{cameras.some(camera => camera.camera_id === sourceCamera && camera.has_mask)
              ? "Mask saved for new analyses" : "Ignore zones in this camera's view"}</small>
          </div>}
          {!job?.result && (video ? <Media path={mediaUrl(source)} video />
            : <ImageViewer key={source} original={mediaUrl(source)}
                before={reference ? mediaUrl(reference) : undefined} />)}
          {job?.status === "completed" && <Results key={`${job.id}:${activitySource ?? ""}`}
            job={job} selectedSource={activitySource} />}
        </section> : tab === "library" && mode === "compare" ? <section className="welcome">
          <div className="viewfinder"><span /><span /><span /><span /><i /></div>
          <h2>Two moments. See the difference.</h2>
          <p>Choose a before image, then an after image. We will highlight objects that
            appeared, disappeared, or likely moved.</p>
          <div className="feature-tags"><span>Object detection</span><span>Video tracking</span><span>Image comparison</span></div>
        </section> : tab !== "settings" && <p className="hint">Select a camera event to open its image and analysis,
          or <button className="inline-action" onClick={openLibrary}>
            open the media library</button> to analyze a file.</p>}
        <footer>Private by design · Local YOLO inference · No face identification</footer>
      </main>
    </div>
    {maskTarget && <MaskEditor key={`${maskTarget.camera}:${maskTarget.source}`}
      camera={maskTarget.camera} source={maskTarget.source}
      onClose={() => setMaskTarget(null)}
      onSaved={() => {
        setMaskNotice(`Mask updated for camera ${maskTarget.camera}. Existing analyses are unchanged.`);
        setMaskTarget(null); setMaskRevision(value => value + 1);
      }} />}
  </div>;
}
