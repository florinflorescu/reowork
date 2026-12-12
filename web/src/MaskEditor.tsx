import { useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { checkedFetch, maskUrl, mediaUrl } from "./api";

type Point = { x: number; y: number };
const maxSide = 1280;
const brushSizes = [
  { label: "Small", ratio: 0.015 }, { label: "Medium", ratio: 0.04 },
  { label: "Large", ratio: 0.09 }, { label: "Extra large", ratio: 0.18 },
];
const errorMessage = (cause: unknown) => cause instanceof Error ? cause.message : String(cause);

function loadImage(url: string, signal: AbortSignal): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    const abort = () => { image.src = ""; reject(new DOMException("Aborted", "AbortError")); };
    image.onload = () => { signal.removeEventListener("abort", abort); resolve(image); };
    image.onerror = () => {
      signal.removeEventListener("abort", abort);
      reject(new Error("Unable to load the image for mask editing. Choose an available image."));
    };
    signal.addEventListener("abort", abort, { once: true });
    image.src = url;
  });
}

export function MaskEditor({ camera, source, onClose, onSaved }: {
  camera: string; source: string; onClose: () => void; onSaved: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const overlay = useRef<HTMLCanvasElement>(null);
  const mask = useRef<HTMLCanvasElement | null>(null);
  const undo = useRef<Uint8Array[]>([]);
  const redo = useRef<Uint8Array[]>([]);
  const stroke = useRef<{ pointer: number; point: Point } | null>(null);
  const [revision, setRevision] = useState(0);
  const [tool, setTool] = useState<"paint" | "erase">("paint");
  const [brush, setBrush] = useState(1);
  const [visible, setVisible] = useState(true);
  const [ready, setReady] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [exists, setExists] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [dimensions, setDimensions] = useState("");
  const [retry, setRetry] = useState(0);

  function redraw() {
    const canvas = mask.current;
    const target = overlay.current;
    if (!canvas || !target) return;
    const pixels = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height);
    for (let i = 0; i < pixels.data.length; i += 4) {
      const painted = pixels.data[i] >= 128;
      pixels.data[i] = 245; pixels.data[i + 1] = 80; pixels.data[i + 2] = 90;
      pixels.data[i + 3] = painted ? 130 : 0;
    }
    target.getContext("2d")!.putImageData(pixels, 0, 0);
    setRevision(value => value + 1);
  }

  function snapshot() {
    const canvas = mask.current!;
    const data = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height).data;
    return Uint8Array.from({ length: data.length / 4 }, (_, i) => data[i * 4]);
  }

  function restore(data: Uint8Array) {
    const canvas = mask.current!;
    const context = canvas.getContext("2d")!;
    const image = context.createImageData(canvas.width, canvas.height);
    for (let i = 0; i < data.length; i++) {
      image.data[i * 4] = image.data[i * 4 + 1] = image.data[i * 4 + 2] = data[i];
      image.data[i * 4 + 3] = 255;
    }
    context.putImageData(image, 0, 0);
    setDirty(true);
    redraw();
  }

  function remember() {
    undo.current = [...undo.current.slice(-9), snapshot()];
    redo.current = [];
    setDirty(true);
  }

  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;
    const load = async () => {
      setReady(false); setError("");
      try {
        const [image, response] = await Promise.all([
          loadImage(mediaUrl(source), controller.signal),
          fetch(maskUrl(camera), { signal: controller.signal, cache: "no-store" }),
        ]);
        if (!response.ok && response.status !== 404) {
          throw new Error(`Unable to load saved mask (${response.status}). Retry before editing.`);
        }
        let saved: HTMLImageElement | null = null;
        if (response.ok) {
          objectUrl = URL.createObjectURL(await response.blob());
          saved = await loadImage(objectUrl, controller.signal);
        }
        if (controller.signal.aborted) return;
        const canvas = document.createElement("canvas");
        const scale = Math.min(1, maxSide / Math.max(image.naturalWidth, image.naturalHeight));
        canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
        canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
        const context = canvas.getContext("2d");
        if (!context || !overlay.current?.getContext("2d")) {
          throw new Error("This browser does not support canvas editing.");
        }
        context.fillStyle = "black"; context.fillRect(0, 0, canvas.width, canvas.height);
        if (saved) {
          context.imageSmoothingEnabled = false;
          context.drawImage(saved, 0, 0, canvas.width, canvas.height);
        }
        mask.current = canvas;
        overlay.current.width = canvas.width; overlay.current.height = canvas.height;
        undo.current = []; redo.current = [];
        setExists(response.ok); setDirty(false);
        setDimensions(`${image.naturalWidth} × ${image.naturalHeight}`);
        redraw(); setReady(true);
      } catch (cause) {
        if (!controller.signal.aborted) setError(errorMessage(cause));
      } finally {
        if (objectUrl) { URL.revokeObjectURL(objectUrl); objectUrl = undefined; }
      }
    };
    void load();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [camera, source, retry]);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function close() {
    if (!busy && (!dirty || window.confirm("Discard your unsaved mask changes?"))) onClose();
  }

  function point(event: ReactPointerEvent<HTMLCanvasElement>): Point {
    const bounds = event.currentTarget.getBoundingClientRect();
    return {
      x: (event.clientX - bounds.left) * event.currentTarget.width / bounds.width,
      y: (event.clientY - bounds.top) * event.currentTarget.height / bounds.height,
    };
  }

  function paint(from: Point, to: Point) {
    const canvas = mask.current!;
    const context = canvas.getContext("2d")!;
    const radius = canvas.width * brushSizes[brush].ratio / 2;
    context.fillStyle = context.strokeStyle = tool === "paint" ? "white" : "black";
    context.lineWidth = radius * 2; context.lineCap = "round"; context.lineJoin = "round";
    context.beginPath(); context.moveTo(from.x, from.y); context.lineTo(to.x, to.y); context.stroke();
    context.beginPath(); context.arc(to.x, to.y, radius, 0, Math.PI * 2); context.fill();
    redraw();
  }

  function startStroke(event: ReactPointerEvent<HTMLCanvasElement>) {
    if (!ready || busy || stroke.current || event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    remember(); setVisible(true);
    const location = point(event);
    stroke.current = { pointer: event.pointerId, point: location };
    paint(location, location);
  }

  function moveStroke(event: ReactPointerEvent<HTMLCanvasElement>) {
    if (stroke.current?.pointer !== event.pointerId) return;
    const location = point(event);
    paint(stroke.current.point, location);
    stroke.current.point = location;
  }

  function endStroke(event: ReactPointerEvent<HTMLCanvasElement>) {
    if (stroke.current?.pointer === event.pointerId) stroke.current = null;
  }

  function travel(backwards: boolean) {
    const from = backwards ? undo.current : redo.current;
    const to = backwards ? redo.current : undo.current;
    const previous = from.pop();
    if (previous) { to.push(snapshot()); restore(previous); }
  }

  async function save() {
    setBusy(true); setError("");
    try {
      const canvas = mask.current!;
      const normalized = snapshot();
      if (!normalized.some(value => value >= 128)) {
        throw new Error("No zones are masked. Paint a zone, or use Delete mask to remove the saved mask.");
      }
      const blob = await new Promise<Blob>((resolve, reject) => canvas.toBlob(
        value => value ? resolve(value) : reject(new Error("Could not export mask PNG.")), "image/png",
      ));
      await checkedFetch(maskUrl(camera), {
        method: "PUT", headers: { "Content-Type": "image/png" }, body: blob,
      });
      onSaved();
    } catch (cause) { setError(errorMessage(cause)); }
    finally { setBusy(false); }
  }

  async function remove() {
    if (!window.confirm(`Delete the mask for camera ${camera} in every folder?`)) return;
    setBusy(true); setError("");
    try {
      await checkedFetch(maskUrl(camera), { method: "DELETE" });
      onSaved();
    } catch (cause) { setError(errorMessage(cause)); }
    finally { setBusy(false); }
  }

  return <dialog className="mask-editor" ref={dialog} aria-labelledby="mask-editor-title"
    onCancel={event => { event.preventDefault(); close(); }} data-revision={revision}>
    <div className="mask-editor-heading">
      <div><h2 id="mask-editor-title">Mask camera {camera}</h2>
        <p>Shared across all folders · {dimensions || "Loading image"}</p></div>
      <button onClick={close} disabled={busy}>Cancel</button>
    </div>
    <p className="hint" id="mask-instructions">Paint the zones to ignore. Red zones exclude objects
      whose box center is inside. New FTP image analyses only; history is unchanged.</p>
    {error && <p className="error" role="alert">{error}
      {!ready && <button onClick={() => setRetry(value => value + 1)}>Retry loading</button>}
    </p>}
    {!ready && !error && <p role="status">Loading image and saved mask...</p>}
    <fieldset className="mask-tools" disabled={!ready || busy}>
      <legend>Drawing tools</legend>
      <div className="mask-tool-row" role="group" aria-label="Mask tool">
        <button aria-pressed={tool === "paint"} onClick={() => setTool("paint")}>Paint</button>
        <button aria-pressed={tool === "erase"} onClick={() => setTool("erase")}>Erase</button>
      </div>
      <div className="mask-tool-row" role="group" aria-label="Brush size">
        {brushSizes.map((size, index) => <button key={size.label} aria-pressed={brush === index}
          onClick={() => setBrush(index)}>{size.label}</button>)}
      </div>
      <div className="mask-tool-row">
        <button disabled={!ready || busy || !undo.current.length} onClick={() => travel(true)}>Undo</button>
        <button disabled={!ready || busy || !redo.current.length} onClick={() => travel(false)}>Redo</button>
        <button onClick={() => {
          remember();
          const canvas = mask.current!;
          const context = canvas.getContext("2d")!;
          context.fillStyle = "black"; context.fillRect(0, 0, canvas.width, canvas.height);
          redraw();
        }}>Clear drawing</button>
        <button aria-pressed={visible} onClick={() => setVisible(value => !value)}>
          {visible ? "Hide overlay" : "Show overlay"}</button>
      </div>
    </fieldset>
    <div className="mask-stage" hidden={!ready}>
      <img src={mediaUrl(source)} alt={`Camera ${camera} mask background`} draggable={false} />
      <canvas ref={overlay} aria-label="Draw camera exclusion mask" aria-describedby="mask-instructions"
        style={{ opacity: visible ? 1 : 0 }}
        onPointerDown={startStroke} onPointerMove={moveStroke}
        onPointerUp={endStroke} onPointerCancel={endStroke} onLostPointerCapture={endStroke} />
    </div>
    <p className="hint">Use one finger or a mouse to draw; scroll outside the image.
      Brush sizes scale with the image. Undo retains the last 10 strokes.
      Check alignment after moving the camera or changing its aspect ratio.</p>
    <div className="mask-actions">
      <button className="mask-save" disabled={!ready || busy || !dirty} onClick={() => void save()}>
        {busy ? "Working..." : "Save mask"}</button>
      <button disabled={!ready || busy || !exists} onClick={() => void remove()}>Delete mask</button>
      <span role="status">{dirty ? "Unsaved changes" : exists ? "Saved mask loaded" : "No saved mask"}</span>
    </div>
  </dialog>;
}
