// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api } from "@/api/client";
import ConversationsPage from "@/pages/conversations";
import StackDetailPage from "@/pages/stack-detail";
import type { Conversation } from "@/types";

const conversation: Conversation = {
  phoneHash: "+155...0100",
  fullPhone: "+15555550100",
  stack: "test-dev",
  region: "us-east-1",
  messageCount: 0,
  lastActivity: "2024-07-01",
  sessionStatus: "active",
  memoryId: "mem-1",
};

it.each(["all stacks", "a single stack"])("shows only supported conversation columns for %s", async (scope) => {
  if (scope === "all stacks") {
    vi.mocked(api.getConversations).mockResolvedValueOnce([conversation]);
    render(<ConversationsPage navigate={() => {}} />);
  } else {
    vi.mocked(api.getConversationsPage).mockResolvedValueOnce({ conversations: [conversation] });
    render(<StackDetailPage stackId={conversation.stack} navigate={() => {}} />);
    fireEvent.click(await screen.findByRole("tab", { name: "Conversations" }));
  }

  expect(await screen.findByText(conversation.phoneHash)).toBeInTheDocument();
  expect(screen.getByRole("columnheader", { name: "Masked phone" })).toBeInTheDocument();
  expect(screen.queryByText(conversation.fullPhone)).not.toBeInTheDocument();
  expect(screen.queryByRole("columnheader", { name: "Messages" })).not.toBeInTheDocument();
  expect(screen.queryByRole("columnheader", { name: /^(Session )?Status$/ })).not.toBeInTheDocument();
});
