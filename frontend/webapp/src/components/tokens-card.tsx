"use client";

import { useMemo, useState } from "react";
import { Key, Plus, Copy, Trash2, Loader2, Check, AlertTriangle, Info } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { generateToken, revokeToken, type ExtTokenListItem } from "@/lib/api";

const WARN_DAYS = 7;

function daysUntil(iso: string | null): number | null {
  if (!iso) return null;
  const ms = new Date(iso).getTime() - Date.now();
  return Math.ceil(ms / (1000 * 60 * 60 * 24));
}

// ──────────────────────────────────────────────────────────────────────────
// Create-token card — single-purpose: pick a name, hit Generate, see the
// fresh token once, copy it, dismiss. Lives separately from the list so
// users don't confuse "this is the new one" with "these are existing ones."
// ──────────────────────────────────────────────────────────────────────────
type CreateProps = {
  sessionToken: string;
  existingNames: string[];   // active token names — drive the dup-name warning
  onCreated: () => void;     // refresh the list card
};

export function CreateTokenCard({ sessionToken, existingNames, onCreated }: CreateProps) {
  const [name, setName] = useState("default");
  const [newToken, setNewToken] = useState("");
  const [newExpiresAt, setNewExpiresAt] = useState<string | null>(null);
  const [rotatedCount, setRotatedCount] = useState(0);
  const [copied, setCopied] = useState(false);
  const [loading, setLoading] = useState(false);

  // Lowercase set for case-insensitive matching — typical user mistake is
  // "Default" vs "default", which the backend would treat as distinct names.
  const existingSet = useMemo(
    () => new Set(existingNames.map((n) => n.trim().toLowerCase())),
    [existingNames],
  );
  const trimmed = name.trim();
  const dupName = trimmed.length > 0 && existingSet.has(trimmed.toLowerCase());

  async function handleGenerate() {
    if (!trimmed) return;
    setLoading(true);
    try {
      const res = await generateToken(sessionToken, trimmed);
      setNewToken(res.token);
      setNewExpiresAt(res.expires_at);
      setRotatedCount(res.rotated_count || 0);
      onCreated();
    } catch {
      // ignore — user will see the unchanged form and can retry
    } finally {
      setLoading(false);
    }
  }

  function handleCopy() {
    navigator.clipboard.writeText(newToken);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  function handleDone() {
    setNewToken("");
    setNewExpiresAt(null);
    setRotatedCount(0);
    setName("default");
  }

  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center gap-2">
          <Plus className="h-4 w-4 text-muted-foreground" />
          <CardTitle className="text-lg font-semibold">Create token</CardTitle>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {!newToken && (
          <>
            <div className="space-y-2">
              <Label htmlFor="token-name">Token name</Label>
              <Input
                id="token-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="my-laptop"
              />
              <p className="text-xs text-muted-foreground">
                Give each device a different name (e.g. <code>laptop</code>,
                {" "}<code>desktop</code>). Reusing a name will revoke older
                tokens with that name.
              </p>
              {dupName && (
                <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                  <AlertTriangle className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
                  <span>
                    A token named <code>{trimmed}</code> already exists.
                    Generating will revoke it. Use a different name to keep both.
                  </span>
                </div>
              )}
            </div>
            <div className="flex gap-2">
              <Button onClick={handleGenerate} size="sm" disabled={loading || !trimmed}>
                {loading && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}
                Generate
              </Button>
            </div>
          </>
        )}

        {newToken && (
          <div className="space-y-2 rounded-lg border border-primary/20 bg-primary/5 p-4">
            <p className="text-xs font-medium text-primary">
              Save this token — it won&apos;t be shown again
            </p>
            <div className="flex items-center gap-2">
              <code className="flex-1 rounded bg-muted px-2 py-1 text-xs font-mono break-all">
                {newToken}
              </code>
              <Button variant="outline" size="sm" onClick={handleCopy}>
                {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
              </Button>
            </div>
            {newExpiresAt && (
              <p className="text-xs text-muted-foreground">
                Expires {new Date(newExpiresAt).toLocaleDateString()} · 90 days from now
              </p>
            )}
            <p className="text-xs text-muted-foreground">
              Paste in VS Code: Settings → Noteweave → Extension Token
              <br />
              Or CLI: <code className="text-xs">noteweave login</code> → choose &quot;token&quot;
            </p>
            {rotatedCount > 0 && (
              <div className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                <Info className="mt-0.5 h-3.5 w-3.5 flex-shrink-0" />
                <span>
                  Revoked {rotatedCount} older token{rotatedCount === 1 ? "" : "s"}
                  {" "}named <code>{name.trim()}</code>. Devices using those tokens
                  will be signed out.
                </span>
              </div>
            )}
            <Button variant="ghost" size="sm" onClick={handleDone}>
              Done
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}

// ──────────────────────────────────────────────────────────────────────────
// Tokens-list card — read-only view of active tokens with a delete control.
// No "New" button here — that lives in CreateTokenCard above.
// ──────────────────────────────────────────────────────────────────────────
type ListProps = {
  tokens: ExtTokenListItem[];
  sessionToken: string;
  onChanged: () => void;
};

export function TokensListCard({ tokens, sessionToken, onChanged }: ListProps) {
  async function handleRevoke(tokenId: string) {
    try {
      await revokeToken(sessionToken, tokenId);
      onChanged();
    } catch {
      // ignore
    }
  }

  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center gap-2">
          <Key className="h-4 w-4 text-muted-foreground" />
          <CardTitle className="text-lg font-semibold">Your tokens</CardTitle>
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        {tokens.length === 0 && (
          <p className="text-sm text-muted-foreground">
            No active tokens. Create one above to connect VS Code or CLI.
          </p>
        )}

        {tokens.map((t) => {
          const remaining = daysUntil(t.expires_at);
          const expiringSoon = remaining !== null && remaining <= WARN_DAYS;
          return (
            <div
              key={t.id}
              className={`flex items-center justify-between rounded-lg border px-4 py-3 ${
                expiringSoon
                  ? "border-amber-300 bg-amber-50"
                  : "border-neutral-200"
              }`}
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <p className="text-sm font-medium">{t.name}</p>
                  {expiringSoon && (
                    <span className="inline-flex items-center gap-1 rounded-md bg-amber-100 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">
                      <AlertTriangle className="h-3 w-3" />
                      {remaining === 0
                        ? "Expires today"
                        : remaining === 1
                          ? "Expires tomorrow"
                          : `Expires in ${remaining} days`}
                    </span>
                  )}
                </div>
                <p className="text-xs text-muted-foreground">
                  Created {new Date(t.created_at).toLocaleDateString()}
                  {t.last_used_at && ` · Last used ${new Date(t.last_used_at).toLocaleDateString()}`}
                  {t.expires_at && ` · Expires ${new Date(t.expires_at).toLocaleDateString()}`}
                  {!t.expires_at && ` · Never expires`}
                </p>
              </div>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => handleRevoke(t.id)}
                className="text-destructive hover:text-destructive"
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
