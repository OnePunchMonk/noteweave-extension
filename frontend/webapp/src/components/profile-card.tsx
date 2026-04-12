"use client";

import { User, Building2, Mail, Calendar } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";

type Props = {
  name: string;
  email: string;
  organization: string;
  plan: string;
  createdAt: string;
  avatarUrl?: string;
};

export function ProfileCard({ name, email, organization, plan, createdAt, avatarUrl }: Props) {
  return (
    <Card>
      <CardHeader className="pb-4">
        <div className="flex items-center justify-between">
          <CardTitle className="text-lg font-semibold">Profile</CardTitle>
          <Badge variant={plan === "free" ? "secondary" : "default"} className={plan === "free" ? "bg-neutral-100 text-neutral-600" : ""}>
            {plan}
          </Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-center gap-3">
          {avatarUrl ? (
            <img
              src={avatarUrl}
              alt={name || "User"}
              className="h-10 w-10 rounded-full"
              referrerPolicy="no-referrer"
            />
          ) : (
            <div className="h-10 w-10 rounded-full bg-muted flex items-center justify-center">
              <User className="h-5 w-5 text-muted-foreground" />
            </div>
          )}
          <div>
            <p className="text-sm font-medium">{name || "—"}</p>
            <p className="text-xs text-muted-foreground">{email}</p>
          </div>
        </div>
        {organization && (
          <div className="flex items-center gap-3">
            <Building2 className="h-4 w-4 text-muted-foreground" />
            <span className="text-sm">{organization}</span>
          </div>
        )}
        {createdAt && (
          <div className="flex items-center gap-3">
            <Calendar className="h-4 w-4 text-muted-foreground" />
            <span className="text-sm text-muted-foreground">
              Joined {new Date(createdAt).toLocaleDateString()}
            </span>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
