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
}

export interface Job {
  id: string;
  kind: Analysis["kind"];
  source: string;
  reference: string | null;
  status: "queued" | "running" | "completed" | "failed";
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
  detections: { label: string; count: number }[];
}
