export async function checkedFetch(url: string, options?: RequestInit): Promise<Response> {
  const response = await fetch(url, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(
      typeof body?.detail === "string" ? body.detail : `Request failed (${response.status})`,
    );
  }
  return response;
}

export async function api<T>(url: string, options?: RequestInit): Promise<T> {
  return (await checkedFetch(url, options)).json() as Promise<T>;
}

export function mediaUrl(path: string) {
  return `/api/file?${new URLSearchParams({ path })}`;
}

export function artifactUrl(id: string, name: string) {
  return `/api/jobs/${encodeURIComponent(id)}/artifacts/${encodeURIComponent(name)}`;
}

export function formatCaptureTime(value: string) {
  return `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)} ${
    value.slice(8, 10)}:${value.slice(10, 12)}:${value.slice(12, 14)}`;
}

export function maskUrl(camera: string) {
  return `/api/masks/${encodeURIComponent(camera)}`;
}

export function maskCamera(path: string): string | null {
  if (path.split("/")[0].toLowerCase() === "gmail") return null;
  return /(?:^|\/)NVR_([A-Za-z0-9-]{1,64})_[0-9]{14}\.(?:jpe?g|png|webp|bmp)$/i
    .exec(path)?.[1] ?? null;
}
