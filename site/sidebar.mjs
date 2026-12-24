// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// The site's sidebar. Every page in docs/ must be in it, or readers can only reach the
// page from a link; scripts/sidebar.test.mjs checks that.
export const sidebar = [
  {
    label: "Start here",
    items: ["getting-started", "architecture", "building-with-socialagent", "local-dev"],
  },
  {
    label: "Guides",
    items: [
      "agent-integration",
      "notifications",
      "templates",
      "events-scheduling",
      "media",
      "state",
      "message-buffering",
      "admin-console",
    ],
  },
  { label: "Reference", items: ["configuration", { label: "Cost calculator", link: "/cost-calculator/" }, "c4-diagrams"] },
  { label: "Security", items: ["threat-model", "data-flows"] },
  {
    label: "Decisions",
    items: ["architecture-decisions", { label: "Architecture Decision Records", items: [{ autogenerate: { directory: "adr" } }] }],
  },
];
