import { useState } from "react";
import { api } from "./api";
import type { Camera } from "./types";

function validFolder(folder: string) {
  return !/^(?:[/\\]|[A-Za-z]:)/.test(folder) && !folder.split(/[/\\]/).includes("..");
}

function Profile({ camera, onSaved }: { camera: Camera; onSaved: () => void }) {
  const [values, setValues] = useState({ source_folder: camera.source_folder ?? "",
    timezone: camera.timezone ?? "UTC", profile: camera.profile ?? "balanced",
    confidence: camera.confidence ?? 0.25, inference_size: camera.inference_size ?? 640,
    categories: camera.categories ?? [], tile_size: camera.tile_size ?? null });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [mapping, setMapping] = useState(camera.source_folder != null);
  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (mapping && !validFolder(values.source_folder)) {
      setError("Source folder must stay inside the workspace, without '..' or an absolute path."); return;
    }
    setBusy(true); setError(""); setSaved(false);
    try {
      const { source_folder, ...profile } = values;
      await api(`/api/cameras/${encodeURIComponent(camera.camera_id)}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({
          ...profile, ...(mapping ? { source_folder } : camera.source_folder != null ? { source_folder: null } : {}),
        }) });
      setSaved(true); onSaved();
    } catch (cause) { setError(String(cause)); } finally { setBusy(false); }
  }
  return <details className="camera-profile"><summary>{camera.name || `Camera ${camera.camera_id}`} profile</summary>
    <form onSubmit={event => void save(event)}>
      <label><input type="checkbox" checked={mapping} onChange={event => setMapping(event.target.checked)} />
        Map generic files from a source folder</label>
      <label>Source subfolder (blank means workspace root)<input value={values.source_folder} disabled={!mapping}
        onChange={event => setValues({ ...values, source_folder: event.target.value })} /></label>
      <label>Camera timezone<input value={values.timezone} placeholder="Europe/Bucharest"
        onChange={event => setValues({ ...values, timezone: event.target.value })} /></label>
      <label>Inference profile<select value={values.profile}
        onChange={event => setValues({ ...values, profile: event.target.value })}>
        <option value="fast">Fast</option><option value="balanced">Balanced</option><option value="quality">Quality</option>
      </select></label>
      <label>Confidence threshold<input type="number" min="0.01" max="1" step="0.01" value={values.confidence}
        onChange={event => setValues({ ...values, confidence: Number(event.target.value) })} /></label>
      <label>Inference size<input type="number" min="32" max="4096" step="32" value={values.inference_size}
        onChange={event => setValues({ ...values, inference_size: Number(event.target.value) })} /></label>
      <fieldset><legend>Preferred categories (none means all)</legend>
        {["people", "vehicles", "animals"].map(category => <label key={category}>
          <input type="checkbox" checked={values.categories.includes(category)} onChange={event =>
            setValues({ ...values, categories: event.target.checked ? [...values.categories, category]
              : values.categories.filter(value => value !== category) })} />{category}</label>)}
      </fieldset>
      <label>Tile size (optional)<input type="number" min="32" max="4096" step="32" value={values.tile_size ?? ""}
        onChange={event => setValues({ ...values, tile_size: event.target.value ? Number(event.target.value) : null })} /></label>
      <button disabled={busy}>{busy ? "Saving…" : "Save camera profile"}</button>
      {error && <p role="alert" className="error">{error}</p>}
      {saved && <p role="status">Camera profile saved for future analyses.</p>}
    </form>
  </details>;
}

export function CameraProfiles({ cameras, onSaved }: { cameras: Camera[]; onSaved: () => void }) {
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function add(event: React.FormEvent) {
    event.preventDefault();
    if (!validFolder(folder)) {
      setError("Source folder must stay inside the workspace, without '..' or an absolute path."); return;
    }
    if (cameras.some(camera => camera.camera_id === id)) {
      setError("That camera already exists. Edit its profile instead."); return;
    }
    setBusy(true); setError("");
    try {
      await api(`/api/cameras/${encodeURIComponent(id)}`, { method: "PATCH",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({
          name, source_folder: folder, profile: "balanced",
        }) });
      setId(""); setName(""); setFolder(""); onSaved();
    } catch (cause) { setError(String(cause)); } finally { setBusy(false); }
  }
  return <section aria-label="Per-camera profiles"><h2>Camera profiles</h2>
    <p>Camera-local capture timestamps are preserved. Profile changes apply to future analyses.</p>
    {!cameras.length && <p>No cameras yet. Connect a source folder above.</p>}
    <details><summary>Add camera/source</summary><form onSubmit={event => void add(event)}>
      <p>Map generic filenames to a camera. Folders are relative to the workspace; blank means its root.
        Avoid overlapping mappings. NVR filenames keep their own camera ID.</p>
      <label>Camera ID<input required pattern="[A-Za-z0-9-]{1,64}" value={id}
        onChange={event => setId(event.target.value)} /></label>
      <label>Friendly name<input maxLength={80} value={name} onChange={event => setName(event.target.value)} /></label>
      <label>Source folder relative to workspace<input value={folder} placeholder="yard"
        onChange={event => setFolder(event.target.value)} /></label>
      <button disabled={busy || !id}>Add camera</button>
      {error && <p role="alert" className="error">{error}</p>}
    </form></details>
    {cameras.map(camera => <Profile key={camera.camera_id} camera={camera} onSaved={onSaved} />)}
  </section>;
}
