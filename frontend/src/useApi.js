import { useCallback, useEffect, useRef, useState } from "react";

// Loads data from one API function and keeps it fresh.
//
//   const { data, error, loading, reload } = useApi(api.runs);
//   const cluster = useApi(api.cluster, { interval: 2000 });
//
// `deps` re-runs the load when they change (e.g. a selected role). With
// `interval`, the data is re-fetched in the background; earlier data stays
// on screen while a refresh is in flight, so the page does not flicker.
export function useApi(load, { interval, deps = [] } = {}) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const loadRef = useRef(load);
  loadRef.current = load;

  const reload = useCallback(async () => {
    try {
      const data = await loadRef.current();
      setState({ data, error: null, loading: false });
      return data;
    } catch (error) {
      setState((s) => ({ data: s.data, error, loading: false }));
      return null;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    setState((s) => ({ ...s, loading: true }));
    reload();
    if (!interval) return undefined;
    const timer = setInterval(reload, interval);
    return () => clearInterval(timer);
  }, [reload, interval]);

  return { ...state, reload };
}
