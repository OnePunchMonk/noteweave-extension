"use client";

import { createContext, useContext, useEffect, useState, useCallback, type ReactNode } from "react";
import { identify, resetIdentity } from "@/lib/analytics";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";
const TOKEN_KEY = "nw_token";

/**
 * Browser-side IANA timezone, e.g. "Europe/Amsterdam" or "Asia/Kolkata".
 * Sent on signup/login as a GeoIP fallback so backend can route a user
 * to ₹/Razorpay vs $/PayPal billing when the public IP isn't available
 * (SSH-tunneled dev, corporate proxy stripping XFF, localhost). Safe
 * server-side fallback: returns undefined when called during SSR.
 */
function clientTimezone(): string | undefined {
  if (typeof Intl === "undefined") return undefined;
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

type User = {
  user_id: string;
  email: string;
  name: string;
  plan: string;
  avatar_url?: string;
};

type AuthContextType = {
  user: User | null;
  token: string | null;
  isLoaded: boolean;
  isSignedIn: boolean;
  login: (email: string, password: string) => Promise<{ needsVerification?: boolean }>;
  signup: (email: string, password: string, name: string) => Promise<void>;
  verifyEmail: (email: string, code: string) => Promise<void>;
  loginWithGoogle: (code: string, redirectUri: string) => Promise<{ needs_onboarding?: boolean }>;
  logout: () => void;
  getGoogleClientId: () => Promise<string>;
};

const AuthContext = createContext<AuthContextType | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [isLoaded, setIsLoaded] = useState(false);

  // On mount, check for stored token
  useEffect(() => {
    const stored = localStorage.getItem(TOKEN_KEY);
    if (stored) {
      // Verify the stored token
      fetch(`${API_URL}/auth/verify-token`, {
        method: "POST",
        headers: { Authorization: `Bearer ${stored}` },
      })
        .then((res) => {
          if (!res.ok) throw new Error("Invalid token");
          return res.json();
        })
        .then((data) => {
          setToken(stored);
          const restored: User = {
            user_id: data.user_id,
            email: data.email,
            name: data.name || "",
            plan: data.plan,
            avatar_url: data.avatar_url || "",
          };
          setUser(restored);
          identify(restored);
        })
        .catch(() => {
          localStorage.removeItem(TOKEN_KEY);
        })
        .finally(() => setIsLoaded(true));
    } else {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setIsLoaded(true);
    }
  }, []);

  const saveAuth = useCallback((jwt: string, userData: User) => {
    localStorage.setItem(TOKEN_KEY, jwt);
    setToken(jwt);
    setUser(userData);
    identify({
      user_id: userData.user_id,
      email: userData.email,
      plan: userData.plan,
      name: userData.name,
    });
  }, []);

  const login = useCallback(async (email: string, password: string) => {
    const res = await fetch(`${API_URL}/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, password }),
    });

    if (res.status === 403) {
      // Email not verified
      return { needsVerification: true };
    }

    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Login failed" }));
      throw new Error(err.detail || "Login failed");
    }

    const data = await res.json();
    saveAuth(data.token, {
      user_id: data.user_id,
      email: data.email,
      name: data.name,
      plan: data.plan,
      avatar_url: data.avatar_url || "",
    });
    return {};
  }, [saveAuth]);

  const signup = useCallback(async (email: string, password: string, name: string) => {
    const res = await fetch(`${API_URL}/auth/signup`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email, password, name,
        client_timezone: clientTimezone(),
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Signup failed" }));
      // Backend returns structured detail for email typos:
      // { code: "email_typo", message, suggestion }. Surface message
      // but preserve the suggestion on the Error so the form can render
      // a "Did you mean …?" affordance instead of plain red text.
      if (err.detail && typeof err.detail === "object") {
        const e = new Error(err.detail.message || "Signup failed");
        (e as Error & { suggestion?: string; code?: string }).suggestion = err.detail.suggestion;
        (e as Error & { suggestion?: string; code?: string }).code = err.detail.code;
        throw e;
      }
      throw new Error(err.detail || "Signup failed");
    }
  }, []);

  const verifyEmail = useCallback(async (email: string, code: string) => {
    const res = await fetch(`${API_URL}/auth/verify-email`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email, code }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Verification failed" }));
      throw new Error(err.detail || "Verification failed");
    }

    const data = await res.json();
    saveAuth(data.token, {
      user_id: data.user_id,
      email: data.email,
      name: data.name,
      plan: data.plan,
    });
  }, [saveAuth]);

  const loginWithGoogle = useCallback(async (code: string, redirectUri: string) => {
    const res = await fetch(`${API_URL}/auth/google`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        code, redirect_uri: redirectUri,
        client_timezone: clientTimezone(),
      }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Google login failed" }));
      throw new Error(err.detail || "Google login failed");
    }

    const data = await res.json();
    saveAuth(data.token, {
      user_id: data.user_id,
      email: data.email,
      name: data.name,
      plan: data.plan,
      avatar_url: data.avatar_url,
    });
    return { needs_onboarding: !!data.needs_onboarding };
  }, [saveAuth]);

  const logout = useCallback(() => {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setUser(null);
    resetIdentity();
  }, []);

  const getGoogleClientId = useCallback(async () => {
    const res = await fetch(`${API_URL}/auth/google/config`);
    if (!res.ok) throw new Error("Google OAuth not configured");
    const data = await res.json();
    return data.client_id as string;
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        token,
        isLoaded,
        isSignedIn: !!user && !!token,
        login,
        signup,
        verifyEmail,
        loginWithGoogle,
        logout,
        getGoogleClientId,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
}
