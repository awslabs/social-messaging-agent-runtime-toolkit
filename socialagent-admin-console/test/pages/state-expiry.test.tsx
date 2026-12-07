// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { api } from "@/api/client";
import StatePage from "@/pages/state";
import StackDetailPage from "@/pages/stack-detail";

const NOW = 1_800_000_000;
const entries = [
  { key: "no-expiry", ttl: null },
  { key: "epoch-expiry", ttl: 0 },
  { key: "past-expiry", ttl: NOW - 1 },
  { key: "boundary-expiry", ttl: NOW },
  { key: "future-expiry", ttl: NOW + 60 },
].map((entry) => ({ ...entry, phone: "+15555550100", value: "value" }));

describe("State expiry", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.mocked(api.listAllState).mockResolvedValue([]);
    vi.mocked(api.getState).mockResolvedValue([]);
  });

  it.each(["State page", "Stack State tab"])("shows actual expiry in the %s", async (view) => {
    vi.spyOn(Date, "now").mockReturnValue(NOW * 1000);
    // The backend contract after #223 is number or null.
    vi.mocked(api.listAllState).mockResolvedValue(
      entries.map((entry) => ({ ...entry, stack: "test-dev" })),
    );
    vi.mocked(api.getState).mockResolvedValue(entries);

    if (view === "State page") {
      render(<StatePage navigate={() => {}} />);
    } else {
      render(<StackDetailPage stackId="test-dev" navigate={() => {}} />);
      await screen.findByText("Stack summary");
      fireEvent.click(screen.getByRole("tab", { name: "State" }));
    }

    await screen.findByText("no-expiry");
    const row = (key: string) => within(screen.getByRole("row", { name: new RegExp(key) }));
    expect(row("no-expiry").getByText("Never")).toBeInTheDocument();
    expect(row("epoch-expiry").getByText("Expired")).toHaveAttribute("title", new Date(0).toLocaleString());
    expect(row("past-expiry").getByText("Expired")).toHaveAttribute("title", new Date((NOW - 1) * 1000).toLocaleString());
    expect(row("boundary-expiry").getByText(new Date(NOW * 1000).toLocaleString())).toBeInTheDocument();
    expect(row("future-expiry").getByText(new Date((NOW + 60) * 1000).toLocaleString())).toBeInTheDocument();
  });
});
