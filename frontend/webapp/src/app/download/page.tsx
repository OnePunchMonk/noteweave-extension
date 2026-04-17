"use client";

import { useRouter } from "next/navigation";
import Image from "next/image";
import { Download } from "lucide-react";

import noteweaveLogo from "@/noteweave-logo.png";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const VSCODE_EXTENSION_ID = "noteweave.noteweave";
const MARKETPLACE_URL = `https://marketplace.visualstudio.com/items?itemName=${VSCODE_EXTENSION_ID}`;

export default function DownloadPage() {
  const router = useRouter();

  function handleDownload() {
    const start = Date.now();
    const fallback = window.setTimeout(() => {
      if (Date.now() - start < 2000 && document.visibilityState === "visible") {
        window.open(MARKETPLACE_URL, "_blank", "noopener,noreferrer");
      }
    }, 1500);
    const onHide = () => window.clearTimeout(fallback);
    document.addEventListener("visibilitychange", onHide, { once: true });
    window.location.href = `vscode:extension/${VSCODE_EXTENSION_ID}`;
  }

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <Card className="w-full max-w-[400px] border-neutral-200 shadow-sm">
        <CardHeader className="space-y-5 pb-4 text-center items-center">
          <Image
            src={noteweaveLogo}
            alt="Noteweave"
            width={108}
            height={24}
            className="h-5 w-auto"
            priority
          />
          <div className="space-y-1">
            <CardTitle className="text-2xl font-semibold text-neutral-900">
              You&rsquo;re all set!
            </CardTitle>
            <p className="text-sm text-neutral-500">
              Download Noteweave to get started
            </p>
          </div>
        </CardHeader>
        <CardContent className="border-t border-neutral-200 pt-5 space-y-3">
          <Button
            type="button"
            size="lg"
            className="w-full"
            onClick={handleDownload}
          >
            <Download className="mr-2 h-4 w-4" />
            Download Noteweave
          </Button>
          <button
            type="button"
            onClick={() => router.push("/dashboard")}
            className="block w-full text-center text-sm text-neutral-500 hover:text-neutral-700 transition-colors"
          >
            Remind me later
          </button>
        </CardContent>
      </Card>
    </div>
  );
}
