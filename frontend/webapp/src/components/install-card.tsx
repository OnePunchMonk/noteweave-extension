"use client";

import { useState } from "react";
import Image from "next/image";
import { ArrowUpRight, ChevronDown, Copy, Check } from "lucide-react";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

const VSIX_URL = "https://noteweave.io/downloads/noteweave-latest.vsix";
const MARKETPLACE_URL =
  "https://marketplace.visualstudio.com/items?itemName=noteweave.noteweave";

type Ide = {
  id: "cursor" | "windsurf";
  name: string;
  logo: string;
  cmd: string;
};

const IDES: Ide[] = [
  {
    id: "cursor",
    name: "Cursor",
    logo: "/cursor-logo.svg",
    cmd: `curl -sL ${VSIX_URL} -o /tmp/noteweave.vsix && cursor --install-extension /tmp/noteweave.vsix && rm /tmp/noteweave.vsix`,
  },
  {
    id: "windsurf",
    name: "Windsurf",
    logo: "/windsurf-logo.svg",
    cmd: `curl -sL ${VSIX_URL} -o /tmp/noteweave.vsix && windsurf --install-extension /tmp/noteweave.vsix && rm /tmp/noteweave.vsix`,
  },
];

export function InstallCard() {
  const [selectedIde, setSelectedIde] = useState<Ide>(IDES[0]);
  const [copied, setCopied] = useState(false);

  const copyCmd = async () => {
    try {
      await navigator.clipboard.writeText(selectedIde.cmd);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="rounded-xl bg-card ring-1 ring-foreground/10 px-6 py-5">
      <div className="text-base font-semibold text-neutral-900 mb-4">
        Install Noteweave for your favorite IDE
      </div>
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {/* VS Code */}
        <div>
          <div className="text-xs font-medium text-neutral-500 mb-2">
            VS Code
          </div>
          <a
            href={MARKETPLACE_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-stretch gap-0 rounded-xl bg-neutral-900 p-1.5 transition hover:bg-neutral-800"
          >
            <span className="flex h-9 w-9 flex-none items-center justify-center rounded-lg bg-white p-1">
              <Image
                src="/vscode-logo.svg"
                alt=""
                width={28}
                height={28}
                className="block h-full w-full object-contain"
              />
            </span>
            <span className="flex flex-1 items-center justify-center gap-2 px-3 text-sm font-semibold text-white">
              VS Code marketplace
              <ArrowUpRight className="h-3.5 w-3.5" />
            </span>
          </a>
        </div>

        {/* Cursor / Windsurf */}
        <div>
          <div className="text-xs font-medium text-neutral-500 mb-2">
            Cursor, Windsurf
          </div>
          <div className="flex items-stretch gap-0 rounded-xl bg-neutral-900 p-1.5">
            <DropdownMenu>
              <DropdownMenuTrigger
                aria-label="Choose editor"
                className="flex h-9 flex-none items-center gap-2 rounded-lg bg-white px-2 text-neutral-900 transition hover:bg-neutral-100"
              >
                <span className="flex h-7 w-7 items-center justify-center">
                  <Image
                    src={selectedIde.logo}
                    alt=""
                    width={24}
                    height={24}
                    className="block h-full w-full object-contain"
                  />
                </span>
                <span className="h-5 w-px bg-neutral-300" aria-hidden />
                <ChevronDown className="h-3.5 w-3.5 text-neutral-900" strokeWidth={2.5} />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="min-w-[180px]">
                {IDES.map((ide) => (
                  <DropdownMenuItem
                    key={ide.id}
                    onClick={() => setSelectedIde(ide)}
                    className="gap-2"
                  >
                    <span className="flex h-6 w-6 items-center justify-center rounded-md bg-neutral-100 p-0.5 ring-1 ring-neutral-200">
                      <Image
                        src={ide.logo}
                        alt=""
                        width={20}
                        height={20}
                        className="block h-full w-full object-contain"
                      />
                    </span>
                    <span className="text-sm font-medium">{ide.name}</span>
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
            <code className="flex min-w-0 flex-1 items-center overflow-hidden px-3 font-mono text-xs text-neutral-300">
              <span className="truncate">{selectedIde.cmd}</span>
            </code>
            <button
              type="button"
              onClick={copyCmd}
              aria-label="Copy install command"
              className={cn(
                "flex h-9 w-9 flex-none items-center justify-center rounded-md text-neutral-400 transition hover:bg-white/10 hover:text-white",
                copied && "text-emerald-400 hover:text-emerald-400"
              )}
            >
              {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
