"use client";

import { useState } from "react";
import { Key, Plus, Copy, Trash2, Loader2, Check, AlertTriangle } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { generateToken, revokeToken, type ExtTokenListItem } from "@/lib/api";

type Props = {
  tokens: ExtTokenListItem[];
  sessionToken: string;
  onRefresh: () => void;
};

const WARN_DAYS = 7;

function daysUntil(iso: string | null): number | null {
  if (!iso) return null;
  const ms = new Date(iso).getTime() - Date.now();
  return Math.ceil(ms / (1000 * 60 * 60 * 24));
}

export function TokensCard({ tokens, sessionToken, onRefresh }: Props) {
  const [showNew, setShowNew] = useState(false);
  const [newName, setNewName] = useState("default");
  const [newToken, setNewToken] = useState("");
  const [newExpiresAt, setNewExpiresAt] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [loading, setLoading] = useState(false);

  async function handleGenerate() {
    setLoading(true);
    try {
      const res = await generateToken(sessionToken, newName);
      setNewToken(res.token);
      setNewExpiresAt(res.expires_at);
      onRefresh();
    } catch {
      // ignore
    } finally {
      setLoading(false);
    }
  }

  async function handleRevoke(tokenId: string) {
    try {
      await revokeToken(sessionToken, tokenId);
      onRefresh();
    } catch {
      // ignore
    }
  }

  function handleCopy() {
    navigator.clipboard.writeText(newToken);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  }

  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2">
            <Key className="h-4 w-4 text-muted-foreground" />
            <CardTitle className="text-lg font-semibold">Extension Tokens</CardTitle>
          </div>
          {!showNew && (
            <Button variant="outline" size="sm" onClick={() => { setShowNew(true); setNewToken(""); }}>
              <Plus className="mr-1 h-4 w-4" /> New
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {/* Generate new token */}
        {showNew && !newToken && (
          <div className="space-y-2 rounded-lg border border-dashed p-4">
            <Label htmlFor="token-name">Token name</Label>
            <Input
              id="token-name"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="my-laptop"
            />
            <div className="flex gap-2">
              <Button onClick={handleGenerate} size="sm" disabled={loading}>
                {loading && <Loader2 className="mr-1 h-4 w-4 animate-spin" />}
                Generate
              </Button>
              <Button variant="ghost" size="sm" onClick={() => setShowNew(false)}>
                Cancel
              </Button>
            </div>
          </div>
        )}

        {/* Show generated token (once) */}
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
            <Button variant="ghost" size="sm" onClick={() => { setShowNew(false); setNewToken(""); setNewExpiresAt(null); }}>
              Done
            </Button>
          </div>
        )}

        {/* Existing tokens */}
        {tokens.length === 0 && !showNew && (
          <p className="text-sm text-muted-foreground">
            No extension tokens yet. Generate one to connect VS Code or CLI.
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
