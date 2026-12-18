// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { expect, it, vi } from "vitest";
import { renderHook } from "@testing-library/react";
import { useCurrentRefresh } from "@/hooks/use-current-refresh";

it("refreshes the current filter when an earlier action finishes", () => {
  const load = vi.fn();
  const { result, rerender } = renderHook(
    (stack) => useCurrentRefresh(() => load(stack)),
    { initialProps: "first" },
  );
  const afterAction = result.current;
  rerender("second");
  afterAction();
  expect(load.mock.calls).toEqual([["second"]]);
});
