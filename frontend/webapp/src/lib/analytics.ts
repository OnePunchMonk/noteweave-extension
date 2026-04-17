/**
 * Umami analytics helpers.
 *
 * The <Script> tag in app/layout.tsx loads the tracker only when NW_MODE=prod,
 * so these helpers no-op in dev when `window.umami` is undefined.
 */

declare global {
  interface Window {
    umami?: {
      track: (event: string | ((props: Record<string, unknown>) => Record<string, unknown>), data?: Record<string, unknown>) => void;
      identify: (id: string | Record<string, unknown>, data?: Record<string, unknown>) => void;
    };
  }
}

export function track(event: string, data?: Record<string, unknown>): void {
  if (typeof window === "undefined") return;
  try {
    window.umami?.track(event, data);
  } catch {
    // Analytics must never break the app.
  }
}

export function identify(user: { user_id: string; email: string; plan?: string; name?: string }): void {
  if (typeof window === "undefined") return;
  try {
    window.umami?.identify(user.user_id, {
      email: user.email,
      plan: user.plan,
      name: user.name,
    });
  } catch {
    // swallow
  }
}

export function resetIdentity(): void {
  if (typeof window === "undefined") return;
  try {
    // Umami v2 accepts empty object to clear session identity.
    window.umami?.identify({});
  } catch {
    // swallow
  }
}
