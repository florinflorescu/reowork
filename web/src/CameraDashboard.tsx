import { useCallback, useEffect, useState } from "react";
import { api, artifactUrl, formatCaptureTime as captureTime } from "./api";
import type { ActivityCategory, Camera, CameraDetection, Job } from "./types";
import { Freshness } from "./HealthStatus";
import { useUrlState } from "./useUrlState";
import { usePolling } from "./usePolling";

const categories: { value: ActivityCategory; label: string }[] = [
  { value: "all", label: "All detections" },
  { value: "people", label: "People" },
  { value: "vehicles", label: "Vehicles" },
  { value: "animals", label: "Animals" },
];

function Thumbnail({ event }: { event: CameraDetection }) {
  const [failed, setFailed] = useState(false);
  return failed
    ? <span className="activity-preview-missing">Preview unavailable</span>
    : <img src={artifactUrl(event.job_id, event.artifact ?? "annotated")}
        alt={`Latest detection from camera ${event.camera_id}`} loading="lazy"
        onError={() => setFailed(true)} />;
}

function CameraHeading({ camera, onRename, onToggleVideo, onEditMask, onProfile, source }: {
  camera: Camera; onRename?: (camera: string, name: string) => Promise<void>;
  onToggleVideo?: (camera: string, enabled: boolean) => Promise<void>;
  onEditMask?: (camera: string, source: string) => void;
  onProfile?: (camera: string) => void; source?: string | null;
}) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState("");
  const [saving, setSaving] = useState(false);
  const [savingVideo, setSavingVideo] = useState(false);
  const [error, setError] = useState("");
  const label = camera.name || `Camera ${camera.camera_id}`;

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!onRename || saving) return;
    setSaving(true);
    setError("");
    try {
      await onRename(camera.camera_id, name);
      setEditing(false);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to rename camera");
    } finally {
      setSaving(false);
    }
  }

  async function toggleVideo(enabled: boolean) {
    if (!onToggleVideo || savingVideo) return;
    setSavingVideo(true);
    setError("");
    try {
      await onToggleVideo(camera.camera_id, enabled);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Unable to save camera video setting");
    } finally {
      setSavingVideo(false);
    }
  }

  return <div className="camera-card-heading">
    <div className="camera-card-title">
      <h3>{label}</h3>
      {(onRename || onToggleVideo || onEditMask || onProfile) && !editing && <details className="camera-actions"><summary aria-label={`Actions for ${label}`}>Actions</summary>{onRename && <button aria-label={`Rename ${label}`} onClick={() => {
        setName(camera.name || ""); setError(""); setEditing(true);
      }}>Rename</button>}
      {onToggleVideo && <label className="camera-video-toggle">
        <input type="checkbox" checked={camera.build_video ?? false} disabled={savingVideo}
          aria-label={`Build snapshot videos for ${label}`}
          onChange={event => void toggleVideo(event.target.checked)} />
        {savingVideo ? "Saving…" : "Build snapshot videos"}
      </label>}
      {onEditMask && source && <div className="activity-mask">
        <span>{camera.has_mask ? "Mask saved" : "No mask"}</span>
        <button onClick={() => onEditMask(camera.camera_id, source)}>
          Edit mask<span className="sr-only"> for camera {camera.camera_id}</span>
        </button>
      </div>}
      {onProfile && <button onClick={() => onProfile(camera.camera_id)}>Edit camera profile</button>}
      </details>}
    </div>
    {camera.name && <small>Camera {camera.camera_id}</small>}
    {editing && <form className="camera-rename" onSubmit={event => void save(event)}>
      <label htmlFor={`camera-name-${camera.camera_id}`}>Friendly name</label>
      <input id={`camera-name-${camera.camera_id}`} value={name}
        onChange={event => setName(event.target.value)} maxLength={80}
        placeholder={`Camera ${camera.camera_id}`} disabled={saving} autoFocus />
      <small>Leave blank to restore Camera {camera.camera_id}.</small>
      <div>
        <button type="submit" disabled={saving}>{saving ? "Saving..." : "Save name"}</button>
        <button type="button" disabled={saving} onClick={() => setEditing(false)}>Cancel</button>
      </div>
    </form>}
    {error && <p role="alert" className="error">{error}</p>}
  </div>;
}

export function CameraDashboard({
  onSelect, cameras = [], onEditMask, onRename, onToggleVideo, onHistory, cameraError, onProfile, onSetup,
}: {
  onSelect: (job: Job, source?: string) => void; cameras?: Camera[];
  onEditMask?: (camera: string, source: string) => void;
  onRename?: (camera: string, name: string) => Promise<void>; cameraError?: string;
  onToggleVideo?: (camera: string, enabled: boolean) => Promise<void>;
  onHistory?: (camera: string) => void;
  onProfile?: (camera: string) => void; onSetup?: () => void;
}) {
  const { query, update } = useUrlState();
  const category = (categories.find(item => item.value === query.get("category"))?.value ?? "all");
  const setCategory = (value: ActivityCategory) => update({ category: value });
  const [events, setEvents] = useState<CameraDetection[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<CameraDetection | null>(null);
  const [openError, setOpenError] = useState("");

  useEffect(() => {
    setLoading(true);
    setEvents([]);
    setError("");
  }, [category]);
  const load = useCallback(async (signal: AbortSignal) => {
      try {
        const data = await api<CameraDetection[]>(
          `/api/detections?${new URLSearchParams({ category })}`,
          { signal },
        );
        if (!signal.aborted) { setEvents(data); setError(""); }
      } catch (cause) {
        if (!signal.aborted) {
          setError(cause instanceof Error ? cause.message : "Camera detections unavailable");
        }
      } finally {
        if (!signal.aborted) setLoading(false);
      }
  }, [category]);
  usePolling(load, 5000);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    setOpenError("");
    api<Job>(`/api/jobs/${encodeURIComponent(selected.job_id)}`, { signal: controller.signal })
      .then(job => {
        if (!controller.signal.aborted) {
          if (job.result?.investigation) onSelect(job, selected.source);
          else onSelect(job);
        }
      })
      .catch(cause => {
        if (!controller.signal.aborted) {
          setOpenError(cause instanceof Error ? cause.message : "Unable to open analysis");
        }
      })
      .finally(() => { if (!controller.signal.aborted) setSelected(null); });
    return () => controller.abort();
  }, [selected, onSelect]);

  const latestByCamera = new Map<string, CameraDetection>();
  for (const event of events) {
    if (!latestByCamera.has(event.camera_id)) latestByCamera.set(event.camera_id, event);
  }
  const sections: Camera[] = [
    ...Array.from(latestByCamera.values(), event =>
      cameras.find(camera => camera.camera_id === event.camera_id)
      ?? { camera_id: event.camera_id, source: event.source, has_mask: false }),
    ...cameras.filter(camera => !latestByCamera.has(camera.camera_id)),
  ];
  const latestEvent = events[0];

  return <section className="camera-dashboard" aria-labelledby="camera-activity-title">
    <div className="activity-heading">
      <div>
        <span className="eyebrow">FTP CAMERA ACTIVITY</span>
        <h2 id="camera-activity-title">Latest detections</h2>
      </div>
      <div className="activity-filters" role="group" aria-label="Filter camera activity">
        {categories.map(item => <button key={item.value} aria-pressed={category === item.value}
          onClick={() => setCategory(item.value)}>{item.label}</button>)}
      </div>
    </div>
    <p className="hint">One section per camera. Latest picture with detected objects matching
      your filter, including single pictures and static scenes.</p>
    {loading && <p role="status" className="hint">Loading camera detections...</p>}
    {error && <p role="alert" className="error">Camera activity could not be refreshed: {error}</p>}
    {cameraError && <p role="alert" className="error">Camera details unavailable: {cameraError}</p>}
    {openError && <p role="alert" className="error">{openError}</p>}
    {selected && <p role="status" className="hint">Opening analysis...</p>}
    {!loading && !error && !cameraError && !sections.length && <div className="activity-empty">
      <strong>No matching detections yet.</strong>
      <p>Completed NVR picture analyses with detected objects appear here. A comparison is
        not required. Gmail attachments and uploaded videos are excluded.</p>
      {onSetup && <button onClick={onSetup}>Set up source folder</button>}
    </div>}
    <div className="activity-grid">
      {sections.map(camera => {
        const event = latestByCamera.get(camera.camera_id);
        const latest = event !== undefined && event === latestEvent;
        const source = event?.source || camera.source;
        return <article key={camera.camera_id} aria-label={camera.name || `Camera ${camera.camera_id}`}
          className={`activity-card${latest ? " latest" : ""}${query.get("camera") === camera.camera_id ? " selected-camera" : ""}`}>
        <CameraHeading camera={camera} onRename={onRename} onToggleVideo={onToggleVideo}
          source={source} onEditMask={onEditMask} onProfile={onProfile} />
        <div className="camera-freshness">
          <span>Camera status: {camera.status ?? "unknown"}</span>
          <Freshness label="Last received" value={camera.last_received_at} stale={camera.status === "stale" || camera.status === "offline"} />
          <Freshness label="Last analyzed" value={camera.last_analyzed_at} />
          <Freshness label="Last matching" value={camera.last_matching_at || event?.captured_at}
            timezone={camera.timezone || event?.timezone} />
          {camera.error && <p role="alert" className="error">{camera.error}</p>}
        </div>
        {event ? <button className="activity-event"
        disabled={selected?.job_id === event.job_id}
        aria-label={`Open ${camera.name || `camera ${event.camera_id}`} detection in ${
          event.folder === "." ? "FTP root" : event.folder} at ${captureTime(event.captured_at)}`}
        onClick={() => { update({ camera: camera.camera_id }); setSelected(event); }}>
        <div className="activity-preview"><Thumbnail key={event.job_id} event={event} />
          {latest && <span className="activity-latest">LATEST MATCH</span>}
        </div>
        <div className="activity-details">
          <span className="activity-folder">{event.folder === "." ? "FTP root" : event.folder}</span>
          <time dateTime={captureTime(event.captured_at).replace(" ", "T")}>
            {captureTime(event.captured_at)}
          </time>
          <small>{event.capture_time_source === "file_mtime" ? "File modification time" : "Camera clock"} · {
            event.timezone || camera.timezone || "camera-local timezone"}</small>
          <div className="activity-changes">{event.detections.map(detection =>
            <span key={detection.label} className="badge">
              {detection.count} {detection.label}
            </span>)}</div>
          <span className="activity-open">Open image &amp; analysis</span>
        </div>
        </button> : <div className="activity-details">
          <p className="hint">{loading ? "Loading camera detections..."
            : error ? "Camera activity unavailable."
            : "No matching detections yet."}</p>
        </div>}
        {onHistory && <button className="activity-history"
          aria-label={`All analyses for ${camera.name || `Camera ${camera.camera_id}`}`}
          onClick={() => onHistory(camera.camera_id)}>All analyses</button>}
      </article>;
      })}
    </div>
    <p className="activity-caveat">Detections are model estimates, not confirmed identities.
      Lighting and missed detections can affect results. Counts are for the displayed
      picture, not unique individuals across an investigation.</p>
  </section>;
}
