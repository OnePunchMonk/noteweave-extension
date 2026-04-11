"use client";

import { createContext, useContext, useEffect, useState, useCallback, type ReactNode } from "react";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:7432";
const TOKEN_KEY = "nw_token";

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
          setUser({
            user_id: data.user_id,
            email: data.email,
            name: data.name || "",
            plan: data.plan,
            avatar_url: data.avatar_url || "",
          });
        })
        .catch(() => {
          localStorage.removeItem(TOKEN_KEY);
        })
        .finally(() => setIsLoaded(true));
    } else {
      setIsLoaded(true);
    }
  }, []);

  const saveAuth = useCallback((jwt: string, userData: User) => {
    localStorage.setItem(TOKEN_KEY, jwt);
    setToken(jwt);
    setUser(userData);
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
      body: JSON.stringify({ email, password, name }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Signup failed" }));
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
      body: JSON.stringify({ code, redirect_uri: redirectUri }),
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
