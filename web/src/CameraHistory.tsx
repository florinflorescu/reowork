import { useEffect, useState } from "react";
import { api, formatCaptureTime } from "./api";
import type { Camera, CameraAnalysis, CameraAnalysisPage, Job } from "./types";

const kinds = { image: "Image analysis", compare: "Image comparison", video: "Video analysis" };

function AnalysisList({ camera, onSelect }: {
  camera: string; onSelect: (job: Job) => void;
}) {
  const [items, setItems] = useState<CameraAnalysis[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [openError, setOpenError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    if (cursor === null) { setItems([]); setNextCursor(null); }
    const query = new URLSearchParams({ limit: "20" });
    if (cursor !== null) query.set("cursor", cursor);
    api<CameraAnalysisPage>(`/api/cameras/${encodeURIComponent(camera)}/analyses?${query}`,
      { signal: controller.signal })
      .then(page => {
        if (!controller.signal.aborted) {
          setItems(previous => cursor === null ? page.items : [...previous, ...page.items]);
          setNextCursor(page.next_cursor);
        }
      })
      .catch(cause => {
        if (!controller.signal.aborted) {
          setError(cause instanceof Error ? cause.message : "Unable to load camera analyses");
        }
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [camera, cursor, revision]);

  useEffect(() => {
    if (!selected) return;
    const controller = new AbortController();
    setOpenError("");
    api<Job>(`/api/jobs/${encodeURIComponent(selected)}`, { signal: controller.signal })
      .then(job => { if (!controller.signal.aborted) onSelect(job); })
      .catch(cause => {
        if (!controller.signal.aborted) {
          setOpenError(cause instanceof Error ? cause.message : "Unable to open analysis");
        }
      })
      .finally(() => { if (!controller.signal.aborted) setSelected(null); });
    return () => controller.abort();
  }, [selected, onSelect]);

  return <>
    <div className="camera-history-toolbar">
      <p className="hint">Newest capture first. Refresh to see new analyses and updated status.</p>
      <button disabled={loading} onClick={() => {
        setCursor(null); setRevision(value => value + 1); setOpenError("");
      }}>Refresh analyses</button>
    </div>
    {loading && <p role="status" className="hint">Loading camera analyses...</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {openError && <p role="alert" className="error">{openError}</p>}
    {selected && <p role="status" className="hint">Opening analysis...</p>}
    {!loading && !error && !items.length && <p className="hint">
      No retained analyses for this camera.</p>}
    <div className="camera-analysis-list">
      {items.map(item => <button key={item.id} className="camera-analysis-row"
        disabled={selected === item.id}
        aria-label={`Open ${kinds[item.kind].toLowerCase()} at ${
          formatCaptureTime(item.captured_at)} (${item.status})`}
        onClick={() => setSelected(item.id)}>
        <div className="camera-analysis-title">
          <time dateTime={formatCaptureTime(item.captured_at).replace(" ", "T")}>
            {formatCaptureTime(item.captured_at)}</time>
          <span className="camera-analysis-status">
            <i className={`status-dot ${item.status}`} />{item.status}
          </span>
        </div>
        <div className="camera-analysis-tags">
          <span>{kinds[item.kind]}</span>
          {item.snapshots > 0 && <span>{item.snapshots} {
            item.snapshots === 1 ? "snapshot" : "snapshots"}</span>}
          {item.has_video && <span className="badge appeared">Video available</span>}
        </div>
        <small>{item.folder === "." ? "FTP root" : item.folder} · {
          item.source.split("/").at(-1)}</small>
        <small title="Analysis creation time in your device's timezone">
          Created {new Date(item.created_at).toLocaleString()}</small>
        {["queued", "running"].includes(item.status) && <small>
          {item.stage} · {Math.round(item.progress * 100)}%</small>}
        {item.error && <p className="error">{item.error}</p>}
      </button>)}
    </div>
    {items.length > 0 && <p className="hint">{items.length} {
      items.length === 1 ? "analysis" : "analyses"} shown{
      !nextCursor && !loading && !error ? " · All retained analyses loaded" : ""}</p>}
    {nextCursor && <button className="camera-history-more" disabled={loading}
      onClick={() => { setCursor(nextCursor); setRevision(value => value + 1); }}>
      Load more analyses</button>}
    {error && !nextCursor && <button className="camera-history-more" disabled={loading}
      onClick={() => setRevision(value => value + 1)}>Retry loading analyses</button>}
  </>;
}

export function CameraHistory({ cameras, camera, onCameraChange, onSelect, retentionEnabled }: {
  cameras: Camera[]; camera: string; onCameraChange: (camera: string) => void;
  onSelect: (job: Job) => void; retentionEnabled?: boolean;
}) {
  const choices = !camera || cameras.some(item => item.camera_id === camera)
    ? cameras : [...cameras, { camera_id: camera, source: null, has_mask: false }];
  const name = choices.find(item => item.camera_id === camera)?.name || `Camera ${camera}`;
  return <section className="camera-history" aria-labelledby="camera-history-title">
    <h2 id="camera-history-title">Camera analyses</h2>
    <p className="hint">All retained FTP/NVR analyses, including static scenes and failed jobs.
      Capture timestamps are camera-local.
      {retentionEnabled && " Daily cleanup removes analyses older than 48 hours."}</p>
    <label className="camera-history-picker">
      <span>Camera</span>
      <select value={camera} onChange={event => onCameraChange(event.target.value)}>
        <option value="">Choose a camera</option>
        {choices.map(item => <option key={item.camera_id} value={item.camera_id}>
          {item.name ? `${item.name} (Camera ${item.camera_id})` : `Camera ${item.camera_id}`}
        </option>)}
      </select>
    </label>
    {camera ? <>
      <h3>{name} analyses</h3>
      <AnalysisList key={camera} camera={camera} onSelect={onSelect} />
    </> : <p className="hint">Choose a camera or tap All analyses on a camera card.</p>}
  </section>;
}
