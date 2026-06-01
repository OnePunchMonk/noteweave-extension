"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { useRouter, usePathname } from "next/navigation";
import Image from "next/image";
import {
  LayoutDashboard,
  Settings,
  Coins,
  Activity,
  Wallet,
  Download,
  Phone,
  LogOut,
  MoreHorizontal,
  PanelLeft,
  Loader2,
  FlaskConical,
} from "lucide-react";

import { useAuth } from "@/lib/auth-context";
import { verifyToken } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { UserAvatar } from "@/components/user-avatar";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

type Profile = {
  user_id: string;
  email: string;
  name: string;
  organization: string;
  plan: string;
  email_verified: boolean;
  tokens_used: number;
  tokens_limit: number;
  avatar_url?: string;
  created_at?: string;
  // ── Billing model (backend migration 010) ──
  analyses_used?: number;
  analyses_limit?: number;
  web_searches_used?: number;
  web_searches_limit?: number;
  sub_status?: "none" | "trialing" | "active" | "pending" | "past_due" | "canceled" | "canceling";
  trial_ends_at?: string | null;
  payg_enabled?: boolean;
  opt_out_training?: boolean;
  admin_override?: boolean;
};

type DashboardContextValue = {
  profile: Profile;
  setProfile: (p: Profile) => void;
  token: string;
};

const DashboardContext = createContext<DashboardContextValue | null>(null);

export function useDashboard() {
  const ctx = useContext(DashboardContext);
  if (!ctx) throw new Error("useDashboard must be used within DashboardLayout");
  return ctx;
}

const NAV = [
  { href: "/dashboard", label: "Overview", icon: LayoutDashboard },
  { href: "/research-ide", label: "Research IDE", icon: FlaskConical, beta: true },
  { href: "/dashboard/settings", label: "Settings", icon: Settings },
  // Team nav hidden 2026-05-18 — accept-invite + login `next` redirect
  // still need work before the multi-user flow is reliable. The page +
  // routes are kept; only the sidebar entry is removed.
  // { href: "/dashboard/team", label: "Team", icon: Users },
  { href: "/dashboard/tokens", label: "Tokens", icon: Coins },
  { href: "/dashboard/usage", label: "Usage", icon: Activity },
  { href: "/dashboard/billing", label: "Billing & Invoices", icon: Wallet },
];


export default function DashboardLayout({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const { user, token, isLoaded, isSignedIn, logout } = useAuth();

  const [profile, setProfile] = useState<Profile | null>(null);
  const [loading, setLoading] = useState(true);
  const [collapsed, setCollapsed] = useState(false);

  const loadProfile = useCallback(
    async (jwt: string) => {
      try {
        const p = await verifyToken(jwt);
        if (!p.organization) {
          router.push("/onboarding");
          return;
        }
        setProfile(p as unknown as Profile);
      } catch {
        logout();
        router.push("/login");
      } finally {
        setLoading(false);
      }
    },
    [router, logout],
  );

  useEffect(() => {
    if (!isLoaded) return;
    if (!isSignedIn || !token) {
      router.push("/login");
      return;
    }
    loadProfile(token);
  }, [isLoaded, isSignedIn, token, router, loadProfile]);

  if (!isLoaded || loading) {
    return (
      <div className="flex min-h-full items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (!user || !token || !profile) return null;

  function handleLogout() {
    logout();
    router.push("/");
  }

  return (
    <DashboardContext.Provider value={{ profile, setProfile, token }}>
      <div className="flex min-h-full w-full bg-[#F5F5F4]">
        {/* Sidebar */}
        <aside
          className={`${
            collapsed ? "w-16" : "w-[240px]"
          } shrink-0 flex flex-col bg-background border-r border-neutral-200 transition-[width] duration-200 sticky top-0 h-screen self-start`}
        >
          {/* Top: logo + collapse */}
          <div className="flex items-center justify-between px-3 pt-4 pb-3">
            <div className="h-8 w-8 overflow-hidden rounded-md ring-1 ring-foreground/10">
              <Image
                src="/noteweave-symbol.jpg"
                alt="Noteweave"
                width={32}
                height={32}
                className="h-full w-full object-cover"
              />
            </div>
            {!collapsed && (
              <button
                type="button"
                onClick={() => setCollapsed(true)}
                className="flex h-8 w-8 items-center justify-center rounded-md border border-neutral-200 text-neutral-500 hover:bg-neutral-100 transition-colors"
                aria-label="Collapse sidebar"
              >
                <PanelLeft className="h-4 w-4" />
              </button>
            )}
            {collapsed && (
              <button
                type="button"
                onClick={() => setCollapsed(false)}
                className="absolute left-[52px] top-5 flex h-8 w-8 items-center justify-center rounded-md border border-neutral-200 bg-background text-neutral-500 hover:bg-neutral-100 transition-colors"
                aria-label="Expand sidebar"
              >
                <PanelLeft className="h-4 w-4" />
              </button>
            )}
          </div>

          {/* User row */}
          {!collapsed && (
            <div className="px-3 pb-3">
              <div className="flex items-center gap-2">
                <UserAvatar
                  name={profile.name || user.name}
                  email={profile.email}
                  avatarUrl={profile.avatar_url || user.avatar_url}
                  size={32}
                />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium text-neutral-900">
                    {profile.name || user.name || "User"}
                  </div>
                  <div className="truncate text-xs text-neutral-500">
                    {profile.email}
                  </div>
                </div>
                <DropdownMenu>
                  <DropdownMenuTrigger
                    render={(props) => (
                      <button
                        {...props}
                        type="button"
                        className="flex h-7 w-7 items-center justify-center rounded-md border border-neutral-200 text-neutral-500 hover:bg-neutral-100 transition-colors"
                        aria-label="Account menu"
                      >
                        <MoreHorizontal className="h-4 w-4" />
                      </button>
                    )}
                  />
                  <DropdownMenuContent align="start" sideOffset={6} className="w-56">
                    <DropdownMenuItem
                      className="text-primary data-[highlighted]:bg-[#FBF0EF] data-[highlighted]:text-primary"
                      render={(props) => (
                        <a
                          {...props}
                          href="https://noteweave.io/#install"
                          target="_blank"
                          rel="noopener noreferrer"
                        />
                      )}
                    >
                      <Download className="mr-2 h-4 w-4" />
                      Download Noteweave
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      render={(props) => (
                        <a
                          {...props}
                          href="https://noteweave.io/contact-us.html"
                          target="_blank"
                          rel="noopener noreferrer"
                        />
                      )}
                    >
                      <Phone className="mr-2 h-4 w-4" />
                      Contact us
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem onClick={handleLogout}>
                      <LogOut className="mr-2 h-4 w-4" />
                      Log out
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
              <div className="mt-3 border-b border-neutral-200" />
            </div>
          )}

          {/* Nav */}
          <nav className={`flex flex-col gap-0.5 px-3 ${collapsed ? "pt-2" : ""}`}>
            {NAV.map((item) => {
              const active =
                item.href === "/dashboard"
                  ? pathname === "/dashboard"
                  : item.href.startsWith("/dashboard")
                  ? pathname?.startsWith(item.href)
                  : pathname === item.href;
              const Icon = item.icon;
              return (
                <button
                  key={item.href}
                  type="button"
                  onClick={() => router.push(item.href)}
                  className={`flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm transition-colors ${
                    active
                      ? "bg-neutral-100 text-neutral-900 font-medium"
                      : "text-neutral-600 hover:bg-neutral-100 hover:text-neutral-900"
                  } ${collapsed ? "justify-center" : ""}`}
                  title={collapsed ? item.label : undefined}
                >
                  <Icon className="h-4 w-4 shrink-0" />
                  {!collapsed && (
                    <span className="flex flex-1 items-center gap-1.5 truncate">
                      <span className="truncate">{item.label}</span>
                      {"beta" in item && item.beta && (
                        <span className="shrink-0 rounded px-1 py-0.5 text-[10px] font-semibold leading-none bg-[#FBF0EF] text-primary border border-[#E6A3A6]">
                          Beta
                        </span>
                      )}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>

          <div className="flex-1" />

          {/* Feedback card */}
          {!collapsed && (
            <div className="px-3 pt-3">
              <div className="rounded-xl bg-[#FBF6EF] ring-1 ring-foreground/10 p-3">
                <div className="text-sm font-semibold text-neutral-900">
                  Got feedback? Got queries?
                </div>
                <div className="mt-1 text-xs text-neutral-500">
                  Help us improve Noteweave for you.
                </div>
                <Button
                  className="mt-3 w-full h-9"
                  size="sm"
                  render={
                    <a
                      href="https://noteweave.io/contact-us.html#contact-form"
                      target="_blank"
                      rel="noopener noreferrer"
                    />
                  }
                >
                  Drop us a message ↗
                </Button>
              </div>
            </div>
          )}

          {!collapsed && <div className="h-3" />}
        </aside>

        {/* Main */}
        <main className="flex-1 min-w-0 overflow-auto">
          {/* VerifyOrgBanner removed 2026-05-18 — the 100k → 1M unlock it
              advertised is superseded by the plan-based billing model
              (Free 200k / Pro 1.5M / Premium 4M). Banner copy was stale
              and the unlock feature dormant. Backend /org/* routes and
              DB columns kept for now in case we revive any subset. */}
          {children}
        </main>
      </div>
    </DashboardContext.Provider>
  );
}
