// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import test from "node:test";
import { sidebar } from "../sidebar.mjs";

const DOCS = new URL("../../docs/", import.meta.url);

function collect(items, slugs = new Set(), dirs = new Set()) {
  for (const item of items) {
    if (typeof item === "string") slugs.add(item);
    else if (item.slug) slugs.add(item.slug);
    else if (item.autogenerate) dirs.add(item.autogenerate.directory);
    if (item.items) collect(item.items, slugs, dirs);
  }
  return { slugs, dirs };
}

test("every page in docs/ is in the sidebar", () => {
  const { slugs, dirs } = collect(sidebar);
  const entries = readdirSync(DOCS, { withFileTypes: true });
  const pages = entries.filter((e) => e.isFile() && e.name.endsWith(".md")).map((e) => e.name.replace(/\.md$/, ""));
  const sections = entries
    .filter((e) => e.isDirectory() && readdirSync(new URL(`${e.name}/`, DOCS)).some((n) => n.endsWith(".md")))
    .map((e) => e.name);
  assert.deepEqual(pages.filter((p) => !slugs.has(p)), [], "add these docs/ pages to site/sidebar.mjs");
  assert.deepEqual(sections.filter((d) => !dirs.has(d)), [], "add an autogenerate entry for these docs/ directories to site/sidebar.mjs");
});

test("the check finds a page the sidebar leaves out", () => {
  const { slugs } = collect([{ label: "x", items: ["state"] }]);
  assert.ok(!slugs.has("templates"));
});
