import { readFileSync } from "node:fs";
import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import starlightLinksValidator from "starlight-links-validator";
import mermaid from "astro-mermaid";
import { sidebar } from "./sidebar.mjs";

// SITE_URL and SITE_BASE build a preview hosted elsewhere; scripts/prepare-content.mjs
// reads SITE_BASE too, so the page links match.
export default defineConfig({
  site: process.env.SITE_URL || "https://awslabs.github.io",
  base: process.env.SITE_BASE || "/social-messaging-agent-runtime-toolkit",
  integrations: [
    // Client-side Mermaid: renders the ```mermaid fences in docs/ unchanged, with no
    // headless browser at build time. Must come before Starlight so it sees the fences first.
    // useMaxWidth off: a large diagram keeps its size and scrolls, rather than
    // shrinking its text until it cannot be read.
    mermaid({ autoTheme: true, mermaidConfig: { flowchart: { useMaxWidth: false } } }),
    starlight({
      title: "SMART",
      customCss: ["./src/styles/custom.css"],
      head: [
        {
          // See src/scrolling-regions.js.
          tag: "script",
          content: readFileSync(new URL("./src/scrolling-regions.js", import.meta.url), "utf8"),
        },
      ],
      description: "Social Messaging Agent Runtime Toolkit: build WhatsApp chatbots on AWS.",
      social: [
        { icon: "github", label: "GitHub", href: "https://github.com/awslabs/social-messaging-agent-runtime-toolkit" },
      ],
      // Fails the build on a broken internal link or anchor.
      plugins: [starlightLinksValidator()],
      sidebar,
    }),
  ],
});
