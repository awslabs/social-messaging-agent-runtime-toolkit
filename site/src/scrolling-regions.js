// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

// Inlined into every page's <head> by astro.config.mjs.
// A region that scrolls sideways (a wide code block, table or Mermaid diagram)
// has to be reachable from the keyboard (WCAG 2.1.1) and, as a region, needs a
// name of its own: Expressive Code marks a scrolling code block as a region
// without one, and unnamed regions all read the same to a screen reader. So
// every element that overflows gets tabindex="0", a region role where its own
// role allows no label, and a numbered name. It runs again on resize, since
// what overflows depends on the width.
(() => {
  const SELECTOR = ".sl-markdown-content pre, .sl-markdown-content table, .sl-markdown-content .mermaid";
  const kind = (el) => (el.tagName === "TABLE" ? "Table" : el.tagName === "PRE" ? "Code block" : "Diagram");
  function mark() {
    const counts = {};
    for (const el of document.querySelectorAll(SELECTOR)) {
      if (el.scrollWidth <= el.clientWidth + 1) continue;
      const k = kind(el);
      counts[k] = (counts[k] ?? 0) + 1;
      el.tabIndex = 0;
      if (el.tagName !== "TABLE") el.setAttribute("role", "region");
      if (!el.dataset.regionLabel) {
        const lang = el.dataset.language && el.dataset.language !== "plaintext" ? ` (${el.dataset.language})` : "";
        el.dataset.regionLabel = `${k} ${counts[k]}${lang}, scrolls sideways`;
      }
      el.setAttribute("aria-label", el.dataset.regionLabel);
    }
  }
  let timer;
  addEventListener("load", () => {
    mark();
    setTimeout(mark, 300);
  });
  addEventListener("resize", () => {
    clearTimeout(timer);
    timer = setTimeout(mark, 200);
  });
})();
