// Renders artifact content by type (markdown / html / json / pdf).
import { useEffect, useMemo } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { ArtifactFull } from "@/lib/api";

export function MarkdownContent({ content }: { content: string }) {
  return (
    <div className="px-5 py-4 prose prose-neutral prose-sm max-w-none
      prose-headings:font-semibold prose-headings:text-neutral-800
      prose-h1:text-xl prose-h2:text-lg prose-h3:text-base
      prose-p:text-neutral-700 prose-p:leading-relaxed
      prose-a:text-[#B75D57] prose-a:no-underline hover:prose-a:underline
      prose-code:bg-neutral-100 prose-code:px-1 prose-code:py-0.5 prose-code:rounded prose-code:text-[12px] prose-code:font-mono prose-code:text-neutral-800
      prose-pre:bg-neutral-900 prose-pre:text-neutral-100 prose-pre:text-[12px]
      prose-blockquote:border-l-[#B75D57] prose-blockquote:text-neutral-500
      prose-li:text-neutral-700
      prose-strong:text-neutral-800
      prose-table:text-sm prose-th:text-neutral-700 prose-td:text-neutral-600
      prose-hr:border-neutral-200">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </div>
  );
}

function PdfArtifact({ base64, title, slug }: { base64: string; title: string | null; slug: string }) {
  const blobUrl = useMemo(() => {
    try {
      const binary = atob(base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const url = URL.createObjectURL(new Blob([bytes], { type: "application/pdf" }));
      return url;
    } catch { return null; }
  }, [base64]);

  useEffect(() => {
    return () => { if (blobUrl) URL.revokeObjectURL(blobUrl); };
  }, [blobUrl]);

  if (!blobUrl) return <div className="px-5 py-4 text-[13px] text-neutral-400">Could not render PDF.</div>;
  return (
    <iframe
      src={`${blobUrl}#toolbar=1`}
      className="h-full w-full border-0"
      title={title ?? slug}
    />
  );
}

export function ArtifactContent({ artifact, slug }: { artifact: ArtifactFull; slug: string }) {
  const { artifact_type, text_content, title } = artifact;

  if (artifact_type === "pdf" && text_content)
    return <PdfArtifact base64={text_content} title={title} slug={slug} />;

  if (artifact_type === "html" && text_content)
    return <iframe srcDoc={text_content} sandbox="allow-scripts" className="h-full w-full border-0" title={title ?? slug} />;

  if (artifact_type === "json" && text_content) {
    try {
      const pretty = JSON.stringify(JSON.parse(text_content), null, 2);
      return <pre className="px-5 py-4 font-mono text-[12px] leading-relaxed text-neutral-700 whitespace-pre-wrap overflow-auto">{pretty}</pre>;
    } catch { /* fall through */ }
  }

  if (text_content) return <MarkdownContent content={text_content} />;
  return <div className="px-5 py-4 text-[13px] text-neutral-400">No content available.</div>;
}
