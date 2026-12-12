import { useEffect, useState } from "react";
import { api } from "./api";

interface Status {
  enabled: boolean;
  label?: string;
  state?: string;
  permanent_delete?: boolean;
  error?: string | null;
  messages?: Record<string, number>;
}

export function GmailStatus() {
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    const load = () => api<Status>("/api/gmail", { signal: controller.signal })
      .then(data => {
        if (!controller.signal.aborted) { setStatus(data); setError(""); }
      })
      .catch(cause => {
        if (!controller.signal.aborted) {
          setError(cause instanceof Error ? cause.message : "Gmail status unavailable");
        }
      });
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);
  if (error) return <p role="alert" className="error">Gmail status: {error}</p>;
  if (!status?.enabled) return null;
  return <section className="gmail-status" aria-label="Gmail intake">
    <strong>Gmail · {status.label}</strong>
    <small>{status.state} · {status.permanent_delete ? "Permanent deletion ON" : "Keeping emails"}</small>
    <small>{status.messages?.processed ?? 0} processed · {status.messages?.deleted ?? 0} deleted
      {" · "}{status.messages?.failed ?? 0} failed</small>
    {Boolean(status.messages?.skipped_videos) &&
      <small>{status.messages?.skipped_videos} emails waiting for video analysis to be enabled</small>}
    {status.error && <p role="alert" className="error">{status.error}</p>}
  </section>;
}
