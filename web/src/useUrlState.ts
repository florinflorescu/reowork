import { useCallback, useEffect, useState } from "react";

export function useUrlState() {
  const [query, setQuery] = useState(() => new URLSearchParams(window.location.search));
  useEffect(() => {
    const update = () => setQuery(new URLSearchParams(window.location.search));
    window.addEventListener("popstate", update);
    return () => window.removeEventListener("popstate", update);
  }, []);
  const update = useCallback((values: Record<string, string>) => {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value); else next.delete(key);
    }
    window.history.pushState(null, "", `${window.location.pathname}?${next}${window.location.hash}`);
    setQuery(next);
    window.dispatchEvent(new PopStateEvent("popstate"));
  }, []);
  return { query, update };
}
