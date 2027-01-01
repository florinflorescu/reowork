import { useEffect, useRef, useState } from "react";
import { api, mediaUrl } from "./api";
import type { Config, Entry } from "./types";

interface Folders { path: string; parent: string | null; folders: { name: string; path: string }[];
  roots?: { name: string; path: string }[] }
interface Preview { pictures: number; jobs: number; artifacts: number; sample_paths: string[];
  source_enabled: boolean; source_days: number; artifact_days: number }

export function SourceSettings({ onSaved, firstRun = false }: {
  onSaved: (config: Config) => void; firstRun?: boolean;
}) {
  const [config, setConfig] = useState<Config | null>(null);
  const [path, setPath] = useState("");
  const [browsePath, setBrowsePath] = useState<string | null>(null);
  const [folders, setFolders] = useState<Folders | null>(null);
  const [samples, setSamples] = useState<Entry[]>([]);
  const [sampleFolders, setSampleFolders] = useState<Entry[]>([]);
  const [sampleFolder, setSampleFolder] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [inspected, setInspected] = useState(!firstRun);
  const [revision, setRevision] = useState(0);
  const action = useRef<AbortController | null>(null);
  useEffect(() => () => action.current?.abort(), []);
  const validDays = (value?: number) => Number.isInteger(value) && value! >= 1 && value! <= 3650;
  useEffect(() => {
    const controller = new AbortController();
    api<Config>("/api/config", { signal: controller.signal }).then(data => {
      if (controller.signal.aborted) return;
      setConfig({ ...data, retention_enabled: data.retention_enabled ?? false,
        source_retention_enabled: data.source_retention_enabled ?? false,
        retention_days: data.retention_days ?? 2, source_retention_days: data.source_retention_days ?? 2 });
      setPath(data.workspace_path || data.workspace);
    }).catch(cause => { if (!controller.signal.aborted) setError(String(cause)); });
    return () => controller.abort();
  }, [revision]);
  useEffect(() => {
    if (browsePath === null) return;
    const controller = new AbortController();
    api<Folders>(`/api/source-folders?${new URLSearchParams({ path: browsePath })}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) { setFolders(data); setError(""); } })
      .catch(cause => { if (!controller.signal.aborted) setError(String(cause)); });
    return () => controller.abort();
  }, [browsePath]);
  function change(values: Partial<Config>) {
    setConfig(current => current && { ...current, ...values });
    setPreview(null); setConfirmed(false); setNotice("");
  }
  async function inspect() {
    if (!config || busy) return;
    setBusy(true); setError(""); setSamples([]); setPreview(null); setConfirmed(false);
    const controller = new AbortController();
    action.current = controller;
    try {
      // Persist the selected source before inspecting it; never enable watching or deletion here.
      const saved = await api<Config>("/api/config", { method: "PATCH",
        headers: { "Content-Type": "application/json" }, signal: controller.signal,
        body: JSON.stringify({ workspace: path, watch_enabled: false, source_retention_enabled: false }) });
      if (controller.signal.aborted) return;
      onSaved(saved);
      setConfig(current => current && { ...current, workspace: saved.workspace,
        workspace_path: saved.workspace_path || path,
        source_retention_enabled: saved.source_retention_enabled ?? false,
        watch_enabled: saved.watch_enabled });
      const tree = await api<{ entries: Entry[] }>("/api/tree?limit=10&sort=newest", { signal: controller.signal });
      if (controller.signal.aborted) return;
      setSamples(tree.entries.filter(entry => entry.kind !== "directory"));
      setSampleFolders(tree.entries.filter(entry => entry.kind === "directory")); setSampleFolder("");
      setInspected(true);
      setNotice(tree.entries.length ? "Folder connected. Inspect sample media or browse its subfolders below, then enable watching."
        : "Folder connected, but no media yet. Check camera uploads or select a subfolder.");
    } catch (cause) { if (!controller.signal.aborted) setError(String(cause)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function browseSamples(folder: string) {
    if (busy) return;
    const controller = new AbortController(); action.current = controller;
    setBusy(true); setError("");
    try {
      const tree = await api<{ entries: Entry[] }>(`/api/tree?${new URLSearchParams({
        path: folder, limit: "10", sort: "newest",
      })}`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setSamples(tree.entries.filter(entry => entry.kind !== "directory"));
      setSampleFolders(tree.entries.filter(entry => entry.kind === "directory")); setSampleFolder(folder);
    } catch (cause) { if (!controller.signal.aborted) setError(String(cause)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function dryRun() {
    if (!validDays(config?.retention_days) || !validDays(config?.source_retention_days)) {
      setError("Retention days must be whole numbers from 1 to 3650."); return;
    }
    if (path !== (config?.workspace_path || config?.workspace)) {
      setError("Connect & inspect the new source folder before previewing its retention.");
      return;
    }
    setBusy(true); setError("");
    const controller = new AbortController(); action.current = controller;
    try {
      const query = new URLSearchParams({ source_enabled: String(config?.source_retention_enabled ?? false),
        source_days: String(config?.source_retention_days ?? 2), artifact_days: String(config?.retention_days ?? 2) });
      const data = await api<Preview>(`/api/retention/preview?${query}`, { signal: controller.signal });
      if (controller.signal.aborted) return;
      if (config?.source_retention_enabled && (!data.source_enabled ||
        data.source_days !== config.source_retention_days)) {
        throw new Error("Server preview did not use the requested source-deletion settings. Source deletion remains blocked.");
      }
      setPreview(data);
      setConfirmed(false);
    } catch (cause) { if (!controller.signal.aborted) setError(String(cause)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  async function save() {
    if (!config || busy || !validDays(config.retention_days) || !validDays(config.source_retention_days) ||
      ((firstRun || config.watch_enabled) && !inspected) ||
      (config.source_retention_enabled && (!preview || !confirmed))) return;
    setBusy(true); setError(""); setNotice("");
    const controller = new AbortController(); action.current = controller;
    try {
      const saved = await api<Config>("/api/config", { method: "PATCH",
        headers: { "Content-Type": "application/json" }, signal: controller.signal, body: JSON.stringify({
          workspace: path, watch_enabled: config.watch_enabled,
          retention_enabled: config.retention_enabled, source_retention_enabled: config.source_retention_enabled,
          retention_days: config.retention_days, source_retention_days: config.source_retention_days,
          setup_complete: true, ...(config.source_retention_enabled ? { confirm_source_deletion: true } : {}),
        }) });
      if (controller.signal.aborted) return;
      onSaved(saved); setNotice("Source settings saved. Original files are kept unless you explicitly enabled source deletion.");
      setPreview(null); setConfirmed(false);
    } catch (cause) { if (!controller.signal.aborted) setError(String(cause)); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  return <section className="source-settings" aria-labelledby="source-settings-title">
    <h2 id="source-settings-title">{firstRun ? "Welcome · Connect your camera source" : "Source setup & retention"}</h2>
    <p>Choose a folder on the server running ReoWork, not a folder on this browser&apos;s device.
      Original files and outputs are kept by default. No cloud upload is required.</p>
    {firstRun && <ol><li>Choose a server source folder.</li><li>Connect and inspect sample media.</li>
      <li>Enable watching, then save. Source deletion stays off unless you explicitly opt in.</li></ol>}
    {error && <p role="alert" className="error">{error}<button onClick={() => setRevision(value => value + 1)}>Retry source settings</button></p>}
    {!config ? <p role="status">Loading source settings…</p> : <>
      <label>Server source folder<input value={path} onChange={event => {
        setPath(event.target.value); setPreview(null); setConfirmed(false); setInspected(false);
        setSamples([]); setSampleFolders([]); setSampleFolder("");
      }} placeholder="C:\CameraUploads or /srv/cameras" /></label>
      <div className="control-row">
        <button disabled={busy} onClick={() => setBrowsePath(path)}>Browse server folders</button>
        <button disabled={busy || !path.trim()} onClick={() => void inspect()}>Connect & inspect samples</button>
      </div>
      {folders && <nav aria-label="Server folders">
        <p>{folders.path}</p>
        {folders.parent !== null && <button onClick={() => setBrowsePath(folders.parent)}>Parent server folder</button>}
        {[...(folders.roots ?? []), ...folders.folders].map(folder =>
          <button key={folder.path} onClick={() => setBrowsePath(folder.path)}>{folder.name}</button>)}
        <button onClick={() => {
          setPath(folders.path); setFolders(null); setPreview(null); setConfirmed(false); setInspected(false);
          setSamples([]); setSampleFolders([]); setSampleFolder("");
        }}>Use this server folder</button>
      </nav>}
      {(sampleFolders.length > 0 || sampleFolder) && <nav aria-label="Inspect sample subfolders">
        {sampleFolder && <button disabled={busy} onClick={() => void browseSamples("")}>Samples in source root</button>}
        {sampleFolders.map(folder => <button key={folder.path} disabled={busy}
          onClick={() => void browseSamples(folder.path)}>Inspect samples in {folder.name}</button>)}
      </nav>}
      <div className="sample-grid">{samples.map(sample => <figure key={sample.path}>
        {sample.kind === "image" ? <img src={mediaUrl(sample.path)} alt={`Sample ${sample.name}`} loading="lazy" />
          : <video src={mediaUrl(sample.path)} controls preload="none" playsInline />}
        <figcaption>{sample.name}</figcaption></figure>)}</div>
      <label><input type="checkbox" checked={config.watch_enabled} disabled={!inspected}
        onChange={event => change({ watch_enabled: event.target.checked })} />Watch source folder</label>
      <fieldset><legend>Retention · deletion is permanent</legend>
        <label><input type="checkbox" checked={config.retention_enabled}
          onChange={event => change({ retention_enabled: event.target.checked })} />Delete old analysis outputs</label>
        <label>Keep outputs for days<input type="number" min="1" max="3650" value={config.retention_days}
          onChange={event => change({ retention_days: Number(event.target.value) })} /></label>
        <label><input type="checkbox" checked={config.source_retention_enabled}
          onChange={event => change({ source_retention_enabled: event.target.checked })} />Permanently delete old source pictures (opt in)</label>
        <label>Keep source pictures for days<input type="number" min="1" max="3650" value={config.source_retention_days}
          onChange={event => change({ source_retention_days: Number(event.target.value) })} /></label>
        <p>Source deletion requires a dry-run preview and explicit confirmation. Back up originals first.</p>
        <button disabled={busy} onClick={() => void dryRun()}>Preview retention (dry run)</button>
        {preview && <div role="status">
          <p>{preview.pictures} source pictures · {preview.jobs} jobs · {preview.artifacts} artifacts eligible</p>
          <ul>{preview.sample_paths.map(sample => <li key={sample}>{sample}</li>)}</ul>
          {config.source_retention_enabled && <label><input type="checkbox" checked={confirmed}
            onChange={event => setConfirmed(event.target.checked)} />I understand source pictures will be permanently deleted</label>}
        </div>}
      </fieldset>
      {(!validDays(config.retention_days) || !validDays(config.source_retention_days)) &&
        <p role="alert">Retention days must be whole numbers from 1 to 3650.</p>}
      <button disabled={busy || !path.trim() || ((firstRun || config.watch_enabled) && !inspected) || !validDays(config.retention_days) ||
        !validDays(config.source_retention_days) || (config.source_retention_enabled && (!preview || !confirmed))}
        onClick={() => void save()}>{busy ? "Saving…" : "Save source settings"}</button>
    </>}
    {notice && <p role="status">{notice}</p>}
  </section>;
}
