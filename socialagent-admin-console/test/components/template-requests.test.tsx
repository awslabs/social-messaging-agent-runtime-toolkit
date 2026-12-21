// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { expect, it, vi } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { TemplatePreviewModal } from "@/components/template-preview-modal";
import { SendMessageModal } from "@/components/send-message-modal";
import { api } from "@/api/client";

function detail(name: string) {
  return { name, language: "en", category: "UTILITY", status: "approved", components: [{ type: "BODY", text: name + " body" }] };
}

it("keeps the selected preview when the previous request fails late", async () => {
  let fail!: () => void;
  vi.mocked(api.getTemplateDetail)
    .mockImplementationOnce(() => new Promise((_, reject) => {
      fail = () => reject(new Error("old failure"));
    }))
    .mockResolvedValueOnce(detail("current"));
  const props = { visible: true, onDismiss: vi.fn(), stackId: "test-dev" };
  const view = render(<TemplatePreviewModal {...props} templateName="old" />);
  view.rerender(<TemplatePreviewModal {...props} templateName="current" />);
  await screen.findByText("current body");
  await act(async () => fail());
  expect(screen.queryByText("old failure")).toBeNull();
  expect(screen.getByText("current body")).toBeInTheDocument();
});

it("only enables sending with the selected template's own details", async () => {
  let finish!: () => void;
  vi.mocked(api.getTemplates).mockResolvedValueOnce(["first", "second"].map((name) => ({
    name, stack: "test-dev", language: "en", category: "UTILITY", approvalStatus: "approved", lastSynced: "",
  })));
  vi.mocked(api.getTemplateDetail)
    .mockImplementationOnce(() => new Promise((resolve) => {
      finish = () => resolve(detail("first"));
    }))
    .mockResolvedValueOnce(detail("second"));
  render(<SendMessageModal visible onDismiss={() => {}} defaultStackId="test-dev" />);
  fireEvent.change(screen.getByPlaceholderText("+525555550100"), { target: { value: "+15555550100" } });
  fireEvent.click(screen.getByRole("tab", { name: "Template" }));
  const templates = createWrapper().findModal()!.findContent().findAllSelects()[1];
  templates.openDropdown();
  await screen.findByText("first");
  templates.selectOption(1);
  const send = screen.getByRole("button", { name: "Send message" });
  expect(send).toBeDisabled();
  templates.openDropdown();
  templates.selectOption(2);
  await screen.findByText("second body");
  await act(async () => finish());
  expect(screen.queryByText("first body")).toBeNull();
  expect(screen.getByText("second body")).toBeInTheDocument();
  expect(send).toBeEnabled();
});
