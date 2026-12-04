// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState, useEffect, useCallback, useRef } from "react";

interface UseApiResult<T> {
  data: T | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
}

export function useApi<T>(fetcher: () => Promise<T>, deps: unknown[] = []): UseApiResult<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const latestRequest = useRef(0);

  const load = useCallback(() => {
    const request = ++latestRequest.current;
    setLoading(true);
    setError(null);
    fetcher()
      .then((result) => {
        if (request === latestRequest.current) setData(result);
      })
      .catch((e) => {
        if (request === latestRequest.current) setError(e.message ?? "Failed to load data");
      })
      .finally(() => {
        if (request === latestRequest.current) setLoading(false);
      });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    load();
    return () => { latestRequest.current += 1; };
  }, [load]);

  return { data, loading, error, refresh: load };
}
