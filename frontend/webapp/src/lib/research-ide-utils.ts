// Pure helpers for the Research IDE — slug/label formatting, byte/time formatting.
import { FileText } from "lucide-react";
import type { ArtifactMeta } from "@/lib/api";
import { ARTIFACT_TYPE_ICON } from "@/lib/research-ide-constants";

export const uuidv4 = () => crypto.randomUUID();

export function artifactIcon(type: string) {
  return ARTIFACT_TYPE_ICON[type] ?? FileText;
}

// Derive a human-readable label from a slug/title.
// "sessions_web_..._papers_moonshine_..._paper.pdf" → "Moonshine … · PDF"
// "papers_moonshine_..._analysis.md" → "Moonshine … · Analysis"
export function artifactLabel(slug: string, title: string | null): string {
  // Strip session prefix
  const s = slug.replace(/^sessions_web_[a-f0-9]+_/, "");
  // Paper sub-file pattern
  const paperMatch = s.match(/^papers_(.+?)_(paper\.pdf|analysis\.md|metadata\.json)$/);
  if (paperMatch) {
    const paperName = paperMatch[1]
      .replace(/_/g, " ")
      .replace(/\b\w/g, c => c.toUpperCase())
      .slice(0, 40);
    const fileType = paperMatch[2] === "paper.pdf" ? "PDF"
      : paperMatch[2] === "analysis.md" ? "Analysis"
      : "Metadata";
    return `${paperName} · ${fileType}`;
  }
  // Strip UUID suffixes and extension
  const cleaned = (title ?? s)
    .replace(/[_-]?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, "")
    .replace(/\.(md|pdf|json)$/, "")
    .replace(/_/g, " ")
    .trim();
  return cleaned || title || slug;
}

// Hide internal agent plumbing files — only context_* and execution_flow are noise
export function isUserVisibleArtifact(slug: string) {
  if (slug.includes("_context_") || slug.startsWith("context_")) return false;
  if (slug.includes("execution_flow")) return false;
  // Hide files whose name is just a UUID (internal agent artifacts)
  if (/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/.test(slug)) return false;
  return true;
}
export function visibleArtifacts(list: ArtifactMeta[]) {
  return list.filter(a => isUserVisibleArtifact(a.slug));
}

export function formatBytes(n: number | null | undefined) {
  if (!n) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export function relTime(iso: string) {
  const d = (Date.now() - new Date(iso).getTime()) / 1000;
  if (d < 60) return "just now";
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

export function initials(name: string) {
  return (name || "?").split(" ").map(w => w[0]).join("").slice(0, 2).toUpperCase();
}
