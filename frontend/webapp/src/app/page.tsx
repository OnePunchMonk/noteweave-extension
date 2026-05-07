"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";
import { useAuth } from "@/lib/auth-context";

// Root route is a redirect-only page. Marketing lives on noteweave.io
// (the static main_webapp). On apps.noteweave.io we send users straight
// to /dashboard if signed in or /login otherwise — no in-between landing.
export default function Home() {
  const router = useRouter();
  const { isLoaded, isSignedIn } = useAuth();

  useEffect(() => {
    if (!isLoaded) return;
    router.replace(isSignedIn ? "/dashboard" : "/login");
  }, [isLoaded, isSignedIn, router]);

  return (
    <div className="flex min-h-full items-center justify-center">
      <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
    </div>
  );
}
