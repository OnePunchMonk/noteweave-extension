"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import Image from "next/image";
import { useAuth } from "@/lib/auth-context";
import { Loader2, Copy, Check, Terminal } from "lucide-react";

export default function Home() {
  const router = useRouter();
  const { isLoaded, isSignedIn } = useAuth();

  useEffect(() => {
    if (isLoaded && isSignedIn) {
      router.push("/dashboard");
    }
  }, [isLoaded, isSignedIn, router]);

  if (!isLoaded) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (isSignedIn) return null; // redirecting

  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <div className="text-center space-y-6">
        <div className="mx-auto flex items-center justify-center gap-3">
          <Image
            src="/noteweave-symbol.jpg"
            alt="Noteweave"
            width={40}
            height={40}
            className="rounded-lg"
            priority
          />
          <span className="text-4xl font-semibold tracking-tight text-neutral-900">
            Noteweave
          </span>
        </div>
        <p className="text-base text-neutral-500 max-w-md mx-auto">
          AI research agent — from hypothesis to paper, automated.
        </p>
        <div className="flex gap-4 justify-center">
          <Link
            href="/login"
            className="inline-flex items-center justify-center rounded-lg bg-primary px-6 py-2.5 text-sm font-medium text-primary-foreground hover:bg-primary/90 transition-colors"
          >
            Sign in
          </Link>
          <Link
            href="/signup"
            className="inline-flex items-center justify-center rounded-lg border border-neutral-200 bg-white px-6 py-2.5 text-sm font-medium text-neutral-700 hover:bg-neutral-50 transition-colors"
          >
            Sign up
          </Link>
        </div>

        {/* CLI Install Section */}
        <div className="mt-16 w-full max-w-lg mx-auto text-left space-y-4">
          <div className="flex items-center gap-2 justify-center mb-6">
            <Terminal className="h-4 w-4 text-primary" />
            <span className="text-sm font-medium text-neutral-500">
              Also available as a CLI
            </span>
          </div>

          <CodeBlock
            label="pip"
            command="pip install noteweave"
          />
          <CodeBlock
            label="uv"
            command="uv pip install noteweave"
          />
          <CodeBlock
            label="then run"
            command="noteweave"
          />
        </div>
      </div>
    </div>
  );
}

function CodeBlock({ label, command }: { label: string; command: string }) {
  const [copied, setCopied] = useState(false);

  const copy = () => {
    navigator.clipboard.writeText(command);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="space-y-1">
      <span className="text-xs text-neutral-400 pl-1">{label}</span>
      <div className="flex items-center gap-2 rounded-lg bg-nw-rose-900 px-4 py-3 font-mono text-sm text-nw-rose-200">
        <span className="text-primary">$</span>
        <span className="flex-1">{command}</span>
        <button
          onClick={copy}
          className="text-neutral-500 hover:text-neutral-300 transition-colors"
        >
          {copied ? (
            <Check className="h-4 w-4 text-green-400" />
          ) : (
            <Copy className="h-4 w-4" />
          )}
        </button>
      </div>
    </div>
  );
}
