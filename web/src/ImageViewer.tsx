import { useEffect, useRef, useState } from "react";
import type { Detection } from "./types";

export function ImageViewer({ original, annotated, before, detections = [] }: {
  original: string; annotated?: string; before?: string; detections?: Detection[];
}) {
  const [showAnnotations, setShowAnnotations] = useState(true);
  const [zoom, setZoom] = useState(1);
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const [split, setSplit] = useState(50);
  const [compare, setCompare] = useState(false);
  const [selected, setSelected] = useState<number | null>(null);
  const [size, setSize] = useState({ width: 1, height: 1 });
  const [failed, setFailed] = useState(false);
  const drag = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    setZoom(1); setPosition({ x: 0, y: 0 }); setSelected(null); setFailed(false);
    setCompare(false); setShowAnnotations(true);
    const source = new Image();
    source.onload = () => setSize({ width: source.naturalWidth || 1, height: source.naturalHeight || 1 });
    source.src = original;
    return () => { source.onload = null; };
  }, [original]);
  useEffect(() => setFailed(false), [annotated]);
  function clamp(value: { x: number; y: number }, scale = zoom) {
    const maxX = (image.current?.clientWidth || size.width) * (scale - 1) / 2;
    const maxY = (image.current?.clientHeight || size.height) * (scale - 1) / 2;
    return { x: Math.max(-maxX, Math.min(maxX, value.x)), y: Math.max(-maxY, Math.min(maxY, value.y)) };
  }
  function changeZoom(scale: number) {
    setZoom(scale); setPosition(current => clamp(current, scale));
  }
  const box = selected === null ? null : detections[selected]?.bbox;
  return <section className="image-viewer" aria-label="Interactive image viewer">
    <div className="control-row">
      {annotated && <button aria-pressed={showAnnotations} onClick={() => {
        setShowAnnotations(value => !value); setFailed(false);
      }}>{showAnnotations ? "Show original" : "Show annotated"}</button>}
      <button aria-label="Zoom in" disabled={zoom >= 5} onClick={() => changeZoom(Math.min(5, zoom + .5))}>＋</button>
      <button aria-label="Zoom out" disabled={zoom <= 1} onClick={() => changeZoom(Math.max(1, zoom - .5))}>−</button>
      <button onClick={() => { setZoom(1); setPosition({ x: 0, y: 0 }); }}>Reset view</button>
      {(["left", "right", "up", "down"] as const).map(direction =>
        <button key={direction} aria-label={`Pan ${direction}`} disabled={zoom <= 1}
          onClick={() => setPosition(current => clamp({ x: current.x + (direction === "left" ? 50 : direction === "right" ? -50 : 0),
            y: current.y + (direction === "up" ? 50 : direction === "down" ? -50 : 0) }))}>
          {direction === "left" ? "←" : direction === "right" ? "→" : direction === "up" ? "↑" : "↓"}</button>)}
      <span aria-live="polite">{Math.round(zoom * 100)}%</span>
      {before && <button aria-pressed={compare} onClick={() => setCompare(value => !value)}>Before / after comparison</button>}
    </div>
    {compare && before && <label>Before / after slider<input aria-label="Before / after slider"
      type="range" min="0" max="100" value={split} onChange={event => setSplit(Number(event.target.value))} /></label>}
    <p className="hint">Zoom, then drag to pan. Use detection buttons to highlight a box.</p>
    {failed && <p role="alert">Image unavailable. Try the original or check the source folder and retention settings.</p>}
    <div className="zoom-viewport" onPointerDown={event => {
      if (zoom <= 1) return;
      event.currentTarget.setPointerCapture?.(event.pointerId);
      drag.current = { x: event.clientX, y: event.clientY, px: position.x, py: position.y };
    }} onPointerMove={event => {
      if (drag.current) setPosition(clamp({ x: drag.current.px + event.clientX - drag.current.x,
        y: drag.current.py + event.clientY - drag.current.y }));
    }} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}
      style={{ touchAction: zoom > 1 ? "none" : "pan-y" }}>
      <div className="zoom-image" style={{ transform: `translate(${position.x}px, ${position.y}px) scale(${zoom})` }}>
        <img ref={image} src={showAnnotations && annotated ? annotated : original} alt={showAnnotations && annotated
          ? "Analysis with object annotations" : "Selected source"} draggable={false}
          onError={() => setFailed(true)} onLoad={event => {
            if (!showAnnotations || !annotated) setSize({
              width: event.currentTarget.naturalWidth || 1, height: event.currentTarget.naturalHeight || 1 });
          }} />
        {compare && before && <img className="before-overlay" src={before} alt="Before image"
          draggable={false} style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }} />}
        {box && <div role="img" aria-label={`Highlighted ${detections[selected!].label} detection`}
          className="detection-box" style={{ left: `${box[0] / size.width * 100}%`,
            top: `${box[1] / size.height * 100}%`, width: `${(box[2] - box[0]) / size.width * 100}%`,
            height: `${(box[3] - box[1]) / size.height * 100}%` }} />}
      </div>
    </div>
    {!!detections.length && <div className="detections" aria-label="Highlight detections">
      {detections.map((detection, index) => <button key={index} className="detection"
        aria-pressed={selected === index} onClick={() => setSelected(index)}>
        {detection.label} {Math.round(detection.confidence * 100)}%</button>)}
    </div>}
  </section>;
}
