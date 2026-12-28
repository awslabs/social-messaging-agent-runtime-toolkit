// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { describe, it, expect, vi } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import SettingsPage from "@/pages/settings";
import { GroupsContext } from "@/hooks/use-groups";
import { api } from "@/api/client";

describe("Settings", () => {
  it("renders AWS configuration", async () => {
    render(<SettingsPage />);
    await waitFor(() => { expect(screen.getByText("AWS configuration")).toBeInTheDocument(); });
  });

  it("renders notification preferences", async () => {
    render(<SettingsPage />);
    await waitFor(() => { expect(screen.getByText("Notification preferences")).toBeInTheDocument(); });
  });

  it("says a saved Slack webhook URL is shown masked", async () => {
    render(<SettingsPage />);
    await waitFor(() => { expect(screen.getByText(/A saved URL shows as \*{8}, and saving keeps it/)).toBeInTheDocument(); });
  });

  it("sends the Slack webhook mask back unchanged, so the backend keeps the stored URL", async () => {
    vi.mocked(api.getSettings).mockResolvedValueOnce({
      awsProfile: "default", defaultRegion: "us-east-1", slackWebhookUrl: "********",
      notificationEmail: "", degradationAlerts: true, deploymentFailureAlerts: true,
    });
    vi.mocked(api.updateSettings).mockClear();
    render(<GroupsContext.Provider value={["admin"]}><SettingsPage /></GroupsContext.Provider>);

    fireEvent.change(await screen.findByPlaceholderText("ops-team@example.com"), { target: { value: "ops@example.com" } });
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));

    await waitFor(() => { expect(api.updateSettings).toHaveBeenCalledTimes(1); });
    expect(vi.mocked(api.updateSettings).mock.calls[0][0]).toMatchObject({
      slackWebhookUrl: "********", notificationEmail: "ops@example.com",
    });
  });

  it("renders console links", async () => {
    render(<SettingsPage />);
    await waitFor(() => { expect(screen.getByText("Open CloudWatch Logs")).toBeInTheDocument(); });
  });
});
