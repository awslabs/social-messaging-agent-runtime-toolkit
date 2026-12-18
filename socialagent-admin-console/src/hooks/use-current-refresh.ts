// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useLayoutEffect, useRef } from "react";

// An action can finish after a filter change. Use the latest committed
// refresh even when the action started under a different filter.
export function useCurrentRefresh(refresh: () => void) {
  const current = useRef(refresh);
  useLayoutEffect(() => { current.current = refresh; }, [refresh]);
  return useCallback(() => current.current(), []);
}
