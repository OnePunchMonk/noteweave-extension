"use client";

import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";

import { useDashboard } from "../layout";
import { listTokens, type ExtTokenListItem } from "@/lib/api";
import { CreateTokenCard, TokensListCard } from "@/components/tokens-card";

export default function TokensPage() {
  const { token } = useDashboard();
  const [tokens, setTokens] = useState<ExtTokenListItem[] | null>(null);

  const refresh = useCallback(() => {
    listTokens(token)
      .then((res) => setTokens(res.tokens))
      .catch(() => setTokens([]));
  }, [token]);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return (
    <div className="mx-auto w-full max-w-[720px] px-8 py-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-neutral-900">Tokens</h1>
        <p className="mt-1 text-sm text-neutral-500">
          Generate extension tokens to connect VS Code or the CLI to your account.
        </p>
      </div>

      {tokens === null ? (
        <div className="flex h-48 items-center justify-center rounded-xl bg-card ring-1 ring-foreground/10">
          <Loader2 className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      ) : (
        <>
          <CreateTokenCard
            sessionToken={token}
            existingNames={tokens.map((t) => t.name)}
            onCreated={refresh}
          />
          <TokensListCard
            tokens={tokens}
            sessionToken={token}
            onChanged={refresh}
          />
        </>
      )}
    </div>
  );
}
