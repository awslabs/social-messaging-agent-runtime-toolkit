// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { act, renderHook } from "@testing-library/react";
import { expect, it } from "vitest";
import { useApi } from "@/hooks/use-api";

function pendingRequest() {
  let resolve!: (data: string) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<string>((succeed, fail) => {
    resolve = succeed;
    reject = fail;
  });
  return { promise, resolve, reject };
}

it("keeps the result for the current filter when the previous request resolves later", async () => {
  const all = pendingRequest();
  const filtered = pendingRequest();
  const { result, rerender } = renderHook(
    ({ stack }) => useApi(() => stack === "all" ? all.promise : filtered.promise, [stack]),
    { initialProps: { stack: "all" } },
  );
  rerender({ stack: "test" });

  await act(async () => { filtered.resolve("filtered templates"); });
  await act(async () => { all.resolve("all templates"); });

  expect(result.current.data).toBe("filtered templates");
  expect(result.current.loading).toBe(false);
});

it("ignores a superseded error while a refresh is still loading", async () => {
  const initial = pendingRequest();
  const refreshed = pendingRequest();
  let request = initial.promise;
  const { result } = renderHook(() => useApi(() => request));

  request = refreshed.promise;
  act(() => { result.current.refresh(); });
  await act(async () => { initial.reject(new Error("obsolete error")); });

  expect(result.current.loading).toBe(true);
  expect(result.current.error).toBeNull();

  await act(async () => { refreshed.reject(new Error("refresh error")); });

  expect(result.current.loading).toBe(false);
  expect(result.current.error).toBe("refresh error");
});
