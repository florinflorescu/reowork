import { useCallback, useState } from "react";
import { api, formatCaptureTime } from "./api";
import type { Health } from "./types";
import { usePolling } from "./usePolling";

function captureMilliseconds(value: string, timezone?: string) {
  if (/(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return Date.parse(value);
  if (!timezone) return NaN;
  const fields = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})/.exec(value);
  if (!fields) return NaN;
  const wall = Date.UTC(+fields[1], +fields[2] - 1, +fields[3], +fields[4], +fields[5], +fields[6]);
  try {
    const formatter = new Intl.DateTimeFormat("en-US", { timeZone: timezone, hourCycle: "h23",
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    let instant = wall;
    for (let index = 0; index < 2; index++) {
      const parts = Object.fromEntries(formatter.formatToParts(instant).map(part => [part.type, part.value]));
      const inZone = Date.UTC(+parts.year, +parts.month - 1, +parts.day, +parts.hour, +parts.minute, +parts.second);
      instant += wall - inZone;
    }
    return instant;
  } catch { return NaN; }
}

export function Freshness({ label, value, stale = false, timezone }: {
  label: string; value?: string | null; stale?: boolean; timezone?: string;
}) {
  const capture = value && (/^\d{14}$/.test(value) ? formatCaptureTime(value) : value);
  const minutes = capture ? Math.max(0, Math.floor((Date.now() - captureMilliseconds(capture, timezone)) / 60000)) : NaN;
  const age = Number.isFinite(minutes) ? minutes < 1 ? "just now" : minutes < 60
    ? `${minutes}m ago` : minutes < 1440 ? `${Math.floor(minutes / 60)}h ago`
    : `${Math.floor(minutes / 1440)}d ago` : "age unknown";
  return <small className={stale ? "freshness stale" : "freshness"}>
    {label}: {capture ? <><time dateTime={capture} title={capture}>{capture}</time> · {age}</> : "Not yet"}
    {stale && " · Stale"}
  </small>;
}

export function HealthStatus({ onSetup }: { onSetup: () => void }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(async (signal: AbortSignal) => {
    try {
      const data = await api<Health>("/api/health", { signal });
      if (!signal.aborted && data.source && data.queue && data.device) { setHealth(data); setError(""); }
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Health unavailable");
    }
  }, []);
  usePolling(load, 5000);
  return <section className="health-strip" aria-label="Live system health">
    {error ? <p role="alert">Health unavailable: {error} · Retrying automatically
      <button onClick={onSetup}>Check source setup</button></p> : !health ? <span>Checking system health…</span> : <>
      <span>Source: {health.source.accessible ? "Accessible" : "Unavailable"} · {
        health.source.watch_enabled ? "Watching" : "Watch off"} · {health.source.pending} uploads pending</span>
      <span>Compute: {health.device.gpu_name || health.device.active} ({health.device.configured})</span>
      <span>Queue: {health.queue.queued} queued · {health.queue.running} running / {health.queue.capacity}</span>
      <span>Encoder: {health.encoder?.available === false ? "Unavailable" : health.encoder?.active || health.encoder?.configured || "Unknown"}</span>
      <Freshness label="Last received" value={health.source.last_received_at} />
      {health.source.last_received_at_source === "file_mtime" && <small>Receipt age uses file modification time, not confirmed upload time.</small>}
      <Freshness label="Last analyzed" value={health.source.last_analyzed_at} />
      <Freshness label="Health checked" value={health.checked_at} />
      {(health.source.error || !health.source.accessible) && <p role="alert">
        {health.source.error || "The server cannot access the source folder."}
        <button onClick={onSetup}>Check source setup</button></p>}
      {health.encoder?.error && <p role="alert">Encoder: {health.encoder.error}</p>}
    </>}
  </section>;
}
