import { useEffect } from "react";

// Schedule after completion, never concurrently; hidden tabs resume immediately.
export function usePolling(load: (signal: AbortSignal) => Promise<void>, delay: number, enabled = true, refreshKey = 0) {
  useEffect(() => {
    if (!enabled) return;
    let controller: AbortController | undefined;
    let timer: number | undefined;
    let stopped = false;
    let loading = false;
    const run = async () => {
      if (stopped || loading || document.hidden) return;
      loading = true;
      controller = new AbortController();
      try { await load(controller.signal); } finally {
        loading = false;
        if (!stopped && !document.hidden) timer = window.setTimeout(() => void run(), delay);
      }
    };
    const visibility = () => {
      window.clearTimeout(timer);
      if (document.hidden) controller?.abort();
      else void run();
    };
    void run();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      stopped = true;
      controller?.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [load, delay, enabled, refreshKey]);
}
