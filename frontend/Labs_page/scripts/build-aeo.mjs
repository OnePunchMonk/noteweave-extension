#!/usr/bin/env node
/*
 * build-aeo.mjs — generate AEO Spec v1.0 artifacts for the Labs site.
 *
 * For each <page>.html that contains a <div class="machine-doc">, write:
 *   - <page>.md       — Markdown twin (same serializer logic as js/machine.js)
 * Also writes:
 *   - llms.txt        — site index for AI agents
 *   - sitemap.xml     — both HTML + .md URLs
 *   - robots.txt      — plain text, points to sitemap
 *   - aeo-tokens.map  — nginx map file: "/path.md" "<token-count>";
 *
 * Reads:  ./*.html in the target directory
 * Writes: into the same directory (typically dist-prod/ during prod build).
 *
 * Token count: GPT-3.5-style estimate of chars/4 (good enough; the spec calls
 * the value informational and forbids billing dependence on it).
 */

import { readFileSync, writeFileSync, readdirSync, statSync } from "node:fs";
import { resolve, basename } from "node:path";
import { load } from "cheerio";

const DIR = resolve(process.argv[2] || ".");
const SITE_ORIGIN = process.argv[3] || "https://labs.noteweave.io";

// HTML files we transform. Index → "/", others → "/<name>" (no .html, matching
// nginx's try_files behavior on noteweave.io).
const PAGE_FILES = readdirSync(DIR).filter(
  (f) => f.endsWith(".html") && statSync(resolve(DIR, f)).isFile() && f !== "404.html"
);

function pagePath(file) {
  if (file === "index.html") return "/";
  return "/" + file.replace(/\.html$/, "");
}

function mdPath(file) {
  if (file === "index.html") return "/index.md";
  return "/" + file.replace(/\.html$/, "") + ".md";
}

function serializeDoc($, doc) {
  const out = [];
  doc.children().each((_, el) => {
    const tag = el.tagName.toLowerCase();
    const $el = $(el);
    if (tag === "h1") out.push("# " + $el.text().trim() + "\n");
    else if (tag === "h2") out.push("\n## " + $el.text().trim() + "\n");
    else if (tag === "h3") out.push("\n### " + $el.text().trim() + "\n");
    else if (tag === "p") out.push(inlineText($, $el) + "\n");
    else if (tag === "ul") {
      $el.children("li").each((__, li) => out.push("- " + inlineText($, $(li))));
      out.push("");
    } else if (tag === "hr") out.push("\n---\n");
    else out.push($el.text().trim());
  });
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim() + "\n";
}

function inlineText($, $el) {
  const parts = [];
  $el.contents().each((_, n) => {
    if (n.type === "text") parts.push(n.data);
    else if (n.type === "tag") {
      const $n = $(n);
      if (n.tagName === "a" && $n.attr("href")) {
        parts.push("[" + $n.text().trim() + "](" + $n.attr("href") + ")");
      } else if (n.tagName === "code") {
        parts.push("`" + $n.text().trim() + "`");
      } else {
        parts.push($n.text());
      }
    }
  });
  return parts.join("").replace(/\s+/g, " ").trim();
}

function estimateTokens(text) {
  // chars/4 is the canonical rough estimate; matches OpenAI's "1 token ≈ 4 chars"
  // rule of thumb and is what most AEO tooling uses for X-Markdown-Tokens.
  return Math.max(1, Math.round(text.length / 4));
}

const llmsEntries = [];
const sitemapEntries = [];
const tokensMap = [];
let generated = 0;
let skipped = 0;

for (const file of PAGE_FILES) {
  const html = readFileSync(resolve(DIR, file), "utf8");
  const $ = load(html);
  const doc = $(".machine-doc").first();
  if (!doc.length) {
    skipped++;
    continue;
  }

  const title = ($("title").text() || file).replace(/\s+—\s+Noteweave.*$/, "").trim();
  const description = $('meta[name="description"]').attr("content") || "";

  const body = serializeDoc($, doc);
  const tokens = estimateTokens(body);

  const frontMatter =
    "---\n" +
    `title: ${JSON.stringify(title)}\n` +
    `description: ${JSON.stringify(description)}\n` +
    `source: ${JSON.stringify(SITE_ORIGIN + pagePath(file))}\n` +
    `aeo_version: "1.0"\n` +
    "---\n\n";

  const outName = file.replace(/\.html$/, ".md");
  writeFileSync(resolve(DIR, outName), frontMatter + body);
  generated++;

  llmsEntries.push(`- [${title}](${SITE_ORIGIN}${mdPath(file)}): ${description}`);
  sitemapEntries.push({ html: SITE_ORIGIN + pagePath(file), md: SITE_ORIGIN + mdPath(file) });
  tokensMap.push(`"${mdPath(file)}" "${tokens}";`);
}

// llms.txt — Answer.AI spec: H1 site name, blockquote summary, then sections.
const llms = `# Noteweave Labs

> Noteweave Labs is the applied AI lab at Noteweave. We build custom AI models, autonomous agents, document intelligence, and computer vision systems on your data, grounded in peer-reviewed research published by the team. We expose machine-readable markdown twins of every page at \`<url>.md\` per the AEO Spec v1.0.

## Pages

${llmsEntries.join("\n")}

## Optional

- [Noteweave (main site)](https://noteweave.io): the research-to-production platform
- [Web app](https://apps.noteweave.io): log in to Noteweave
- [Google Scholar](https://scholar.google.com/citations?user=VV2eC_gAAAAJ&hl=en): published research from the lab
`;
writeFileSync(resolve(DIR, "llms.txt"), llms);

// sitemap.xml — both HTML and .md variants. AI crawlers index both; the .md
// pages carry X-Robots-Tag: noindex so traditional search ignores them.
const now = new Date().toISOString();
const sitemapXml =
  `<?xml version="1.0" encoding="UTF-8"?>\n` +
  `<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n` +
  sitemapEntries
    .map(
      (e) =>
        `  <url><loc>${e.html}</loc><lastmod>${now}</lastmod></url>\n` +
        `  <url><loc>${e.md}</loc><lastmod>${now}</lastmod></url>`
    )
    .join("\n") +
  `\n</urlset>\n`;
writeFileSync(resolve(DIR, "sitemap.xml"), sitemapXml);

// robots.txt — Allow all crawlers (we WANT AI agents). Point to sitemap.
const robots = `# Noteweave robots.txt
# Markdown twins (.md) carry X-Robots-Tag: noindex so they don't pollute search.
# AEO Spec v1.0 — https://dualmark.dev/docs/spec/overview

User-agent: *
Allow: /

# Explicit allow for common AI crawlers (some honor User-agent matches).
User-agent: GPTBot
Allow: /
User-agent: ChatGPT-User
Allow: /
User-agent: ClaudeBot
Allow: /
User-agent: Claude-Web
Allow: /
User-agent: PerplexityBot
Allow: /
User-agent: Google-Extended
Allow: /
User-agent: Applebot-Extended
Allow: /
User-agent: CCBot
Allow: /

Sitemap: ${SITE_ORIGIN}/sitemap.xml
`;
writeFileSync(resolve(DIR, "robots.txt"), robots);

// aeo-tokens.map — nginx map file. Loaded with a `map` directive that sets
// X-Markdown-Tokens per request URI. Default to "" (header omitted) for unknown paths.
const tokensFile =
  `# Generated by build-aeo.mjs — DO NOT EDIT.\n` +
  `# Maps .md request URIs to estimated token counts (chars/4).\n` +
  tokensMap.join("\n") +
  "\n";
writeFileSync(resolve(DIR, "aeo-tokens.map"), tokensFile);

console.log(
  `[build-aeo] generated ${generated} .md twins, skipped ${skipped}, ` +
  `wrote llms.txt, sitemap.xml, robots.txt, aeo-tokens.map`
);
