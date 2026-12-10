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
  const pendingRef = useRef(null);
  const generationRef = useRef(0);
  loadRef.current = load;

  const reload = useCallback(async () => {
    const generation = generationRef.current;
    if (pendingRef.current?.generation === generation) return pendingRef.current.promise;
    const pending = { generation };
    pending.promise = Promise.resolve().then(async () => {
      try {
        const data = await loadRef.current();
        if (generationRef.current === generation) setState({ data, error: null, loading: false });
        return data;
      } catch (error) {
        if (generationRef.current === generation) {
          setState((s) => ({ data: s.data, error, loading: false }));
        }
        return null;
      } finally {
        if (pendingRef.current === pending) pendingRef.current = null;
      }
    });
    pendingRef.current = pending;
    return pending.promise;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    generationRef.current += 1;
    let disposed = false, timer;
    setState((s) => ({ ...s, loading: true }));
    async function poll() {
      await reload();
      if (!disposed && interval) timer = setTimeout(poll, interval);
    }
    poll();
    return () => {
      disposed = true;
      generationRef.current += 1;
      clearTimeout(timer);
    };
  }, [reload, interval]);

  return { ...state, reload };
}
