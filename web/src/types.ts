export interface Entry {
  name: string;
  path: string;
  kind: "directory" | "image" | "video";
  size: number;
}

export interface Detection {
  label: string;
  confidence: number;
  bbox: [number, number, number, number];
  track_id: number | null;
}

export interface Change {
  kind: "appeared" | "disappeared" | "moved" | "unchanged";
  label: string;
  before: Detection | null;
  after: Detection | null;
  displacement: [number, number] | null;
}

export interface Track {
  track_id: number;
  label: string;
  first_frame: number;
  last_frame: number;
  trajectory: [number, number, number][];
  displacement: [number, number];
}

export interface Analysis {
  id: string;
  kind: "image" | "compare" | "video";
  source: string;
  reference: string | null;
  detections: Detection[];
  comparison: {
    changes: Change[];
    motion_regions: number[][];
    reference_size: [number, number];
    current_size: [number, number];
  } | null;
  tracks: Track[];
  frame_count: number | null;
  fps: number | null;
  artifacts: Record<string, string>;
  masks?: Record<string, string>;
  investigation?: {
    window_seconds: number;
    window_start: string;
    captured_at: string;
    snapshots: { source: string; captured_at: string; detections: Detection[] }[];
    steps: {
      source: string;
      reference: string;
      captured_at: string;
      comparison: NonNullable<Analysis["comparison"]>;
      artifact: string;
    }[];
    video?: {
      artifact: string;
      hold_seconds: number;
      duration_seconds: number;
      width: number;
      height: number;
      size_bytes: number;
    } | null;
  } | null;
}

export interface Camera {
  camera_id: string;
  name?: string | null;
  build_video?: boolean;
  source: string | null;
  has_mask: boolean;
  last_received_at?: string | null;
  last_received_at_source?: "file_mtime";
  last_analyzed_at?: string | null;
  last_matching_at?: string | null;
  error?: string | null;
  status?: "healthy" | "stale" | "offline" | "unknown";
  timezone?: string;
  source_folder?: string | null;
  profile?: string;
  confidence?: number;
  inference_size?: number;
  categories?: string[];
  tile_size?: number | null;
}

export interface Job {
  id: string;
  kind: Analysis["kind"];
  source: string;
  reference: string | null;
  status: "queued" | "running" | "cancelling" | "cancelled" | "completed" | "failed";
  progress: number;
  stage: string;
  error: string | null;
  result: Analysis | null;
  created_at: string;
}

export type JobSummary = Omit<Job, "result">;

export interface CameraAnalysis {
  id: string;
  kind: Analysis["kind"];
  source: string;
  folder: string;
  captured_at: string;
  created_at: string;
  status: Job["status"];
  progress: number;
  stage: string;
  error: string | null;
  snapshots: number;
  has_video: boolean;
  artifact?: string | null;
  capture_time_source?: "camera_clock" | "file_mtime";
  timezone?: string;
}

export interface Config {
  workspace: string;
  workspace_path?: string;
  output_path?: string;
  watch_enabled: boolean;
  analyze_videos: boolean;
  setup_complete?: boolean;
  retention_enabled?: boolean;
  source_retention_enabled?: boolean;
  retention_days?: number;
  source_retention_days?: number;
}

export interface Health {
  checked_at: string;
  source: { path: string; accessible: boolean; watch_enabled: boolean; pending: number;
    last_received_at?: string | null; last_received_at_source?: "file_mtime";
    last_analyzed_at?: string | null; error?: string | null };
  device: { configured: string; active: string; cuda_available: boolean; gpu_name?: string | null };
  queue: { queued: number; running: number; capacity: number };
  encoder: { configured: string; active?: string; available?: boolean; error?: string | null };
}

export interface CameraAnalysisPage {
  items: CameraAnalysis[];
  next_cursor: string | null;
}

export type AnalysisRequest =
  | { kind: "image" | "video"; path: string }
  | { kind: "compare"; a: string; b: string };

export type ActivityCategory = "all" | "people" | "vehicles" | "animals";

export interface CameraActivity {
  job_id: string;
  camera_id: string;
  folder: string;
  source: string;
  captured_at: string;
  created_at: string;
  artifact?: string;
  changes: {
    kind: Exclude<Change["kind"], "unchanged">;
    label: string;
    count: number;
  }[];
}

export interface CameraDetection {
  job_id: string;
  camera_id: string;
  folder: string;
  source: string;
  captured_at: string;
  created_at: string;
  artifact?: string;
  capture_time_source?: "camera_clock" | "file_mtime";
  timezone?: string;
  detections: { label: string; count: number }[];
}

export interface ObjectSearchItem {
  job_id: string;
  source: string;
  kind: "image" | "video";
  camera_id: string | null;
  captured_at: string;
  timezone: string;
  capture_time_source: string;
  artifact: string | null;
  artifact_available: boolean;
  detections: { label: string; count: number }[];
  offsets: { label: string; start_seconds: number | null; end_seconds: number | null;
    track_id: number | null }[];
}

export interface ObjectSearchPage {
  items: ObjectSearchItem[];
  next_cursor: string | null;
  coverage: { indexed_sources: number; unsearchable_sources: number; notes: string[] };
}
