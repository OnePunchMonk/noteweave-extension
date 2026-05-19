"use client";

import { useEffect, useState } from "react";

// Mirrors main_webapp/js/pricing.js detectCountry() so logged-in and
// public pricing pages reach the same answer for the same visitor.
// 'IN' → ₹ pricing; anything else (including null = detection failed) → $.

const COOKIE_NAME = "nw_country";

function readCookie(): string | null {
  if (typeof document === "undefined") return null;
  const m = document.cookie.match(/(?:^|;\s*)nw_country=([A-Z]{2})/);
  return m ? m[1] : null;
}

function writeCookie(code: string) {
  try {
    document.cookie = `${COOKIE_NAME}=${code}; path=/; SameSite=Lax`;
  } catch {
    /* ignore */
  }
}

function tzFallback(): string | null {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    if (tz === "Asia/Kolkata" || tz === "Asia/Calcutta") return "IN";
  } catch {
    /* ignore */
  }
  return null;
}

async function detect(): Promise<string | null> {
  try {
    const r = await fetch("https://ipapi.co/json/", { method: "GET" });
    if (!r.ok) return tzFallback();
    const data = (await r.json()) as { country_code?: string; country?: string };
    const c = String(data.country_code || data.country || "").trim().toUpperCase();
    if (/^[A-Z]{2}$/.test(c)) {
      writeCookie(c);
      return c;
    }
    return tzFallback();
  } catch {
    return tzFallback();
  }
}

/**
 * Returns the visitor's country code (ISO-2) once detected. Order:
 *   1. session cookie `nw_country` (set by main_webapp or a prior call)
 *   2. ipapi.co lookup
 *   3. browser timezone (Asia/Kolkata → IN)
 *   4. null
 *
 * `serverHint` lets a logged-in caller pass `status.effective_country`
 * so we skip the network hit when the backend already has a stored
 * value. Cookie still wins over the hint because the user may have
 * traveled / switched VPN since signup.
 */
export function useCountry(serverHint?: string | null): string | null {
  const [country, setCountry] = useState<string | null>(() => {
    const fromCookie = readCookie();
    if (fromCookie) return fromCookie;
    if (serverHint && /^[A-Za-z]{2}$/.test(serverHint)) {
      return serverHint.toUpperCase();
    }
    return null;
  });

  useEffect(() => {
    if (country) return;
    let cancelled = false;
    detect().then((c) => {
      if (!cancelled) setCountry(c);
    });
    return () => {
      cancelled = true;
    };
  }, [country]);

  return country;
}
