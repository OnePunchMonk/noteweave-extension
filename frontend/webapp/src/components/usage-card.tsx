"use client";

import { Activity } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";

type BreakdownItem = {
  agent: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  calls: number;
};

type Props = {
  tokensUsed: number;
  tokensLimit: number;
  breakdown: BreakdownItem[];
};

function formatNum(n: number) {
  return n.toLocaleString();
}

export function UsageCard({ tokensUsed, tokensLimit, breakdown }: Props) {
  const pct = tokensLimit > 0 ? Math.min(100, (tokensUsed / tokensLimit) * 100) : 0;
  const remaining = Math.max(0, tokensLimit - tokensUsed);

  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-muted-foreground" />
          <CardTitle className="text-lg font-semibold">Usage</CardTitle>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2">
          <div className="flex justify-between text-sm">
            <span>{formatNum(tokensUsed)} used</span>
            <span className="text-muted-foreground">{formatNum(remaining)} remaining</span>
          </div>
          <Progress value={pct} className="h-2" />
          <p className="text-xs text-muted-foreground text-right">
            of {formatNum(tokensLimit)} total
          </p>
        </div>

        {breakdown.length > 0 && (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="text-xs">Agent</TableHead>
                <TableHead className="text-xs">Model</TableHead>
                <TableHead className="text-xs text-right">Tokens</TableHead>
                <TableHead className="text-xs text-right">Calls</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {breakdown.map((b, i) => (
                <TableRow key={i}>
                  <TableCell className="text-sm">{b.agent}</TableCell>
                  <TableCell className="text-sm text-muted-foreground">{b.model}</TableCell>
                  <TableCell className="text-sm text-right">
                    {formatNum(b.input_tokens + b.output_tokens)}
                  </TableCell>
                  <TableCell className="text-sm text-right">{b.calls}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
