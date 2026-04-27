# Noteweave Webapp

Next.js dashboard for account management, token generation, and usage analytics.

## Architecture

![Webapp Architecture](../../docs/webapp-architecture.png)

> See also [`docs/frontend-architecture.png`](../../docs/frontend-architecture.png) for the side-by-side view of how the webapp and extension share state via the `nw_ext_*` token handoff.

## Overview

The webapp is a user-facing dashboard — it does **not** run research pipelines. Its primary purposes are:

1. **Authentication** — Email/password signup + Google OAuth
2. **Account management** — Profile, organization, plan upgrades
3. **Extension token generation** — Create `nw_ext_*` tokens for the VS Code extension
4. **Usage analytics** — Token consumption breakdown by agent and model

## Tech Stack

- Next.js 16 (App Router)
- React 19
- TypeScript 5
- Tailwind CSS v4
- shadcn/ui components (built on `@base-ui/react`)
- lucide-react icons

## Routes

| Route | Page | Description |
|-------|------|-------------|
| `/` | Landing | Redirects to `/dashboard` if signed in |
| `/login` | Login | Email+password form + Google OAuth button |
| `/signup` | Signup | Two-step: signup form -> email verification code |
| `/onboarding` | Onboarding | Set organization name (first-time users) |
| `/dashboard` | Dashboard | Main authenticated page with 4 cards |
| `/auth/google/callback` | OAuth callback | Exchanges Google auth code for JWT |

## Dashboard Cards

| Card | Component | API Endpoints Used |
|------|-----------|-------------------|
| ProfileCard | `components/profile-card.tsx` | `GET /users/me` |
| UsageCard | `components/usage-card.tsx` | `GET /users/me/usage` |
| PlanCard | `components/plan-card.tsx` | `GET /users/me/plan/options`, `POST /users/me/plan` |
| TokensCard | `components/tokens-card.tsx` | `POST /users/me/tokens`, `GET /users/me/tokens`, `DELETE /users/me/tokens/{id}` |

## Auth State

Auth is managed via React Context (`src/lib/auth-context.tsx`):

- JWT stored in `localStorage` as `nw_token`
- Verified on mount via `POST /auth/verify-token`
- Methods: `login()`, `signup()`, `verifyEmail()`, `loginWithGoogle()`, `logout()`

## Directory Structure

```
webapp/
├── src/
│   ├── app/
│   │   ├── page.tsx                    # Landing page
│   │   ├── login/page.tsx              # Login form
│   │   ├── signup/page.tsx             # Signup + email verification
│   │   ├── onboarding/page.tsx         # Organization setup
│   │   ├── dashboard/page.tsx          # Main dashboard
│   │   ├── auth/google/callback/       # Google OAuth callback
│   │   └── layout.tsx                  # Root layout (AuthProvider wrapper)
│   ├── components/
│   │   ├── profile-card.tsx
│   │   ├── usage-card.tsx
│   │   ├── plan-card.tsx
│   │   └── tokens-card.tsx
│   └── lib/
│       ├── auth-context.tsx            # AuthProvider + useAuth hook
│       ├── api.ts                      # Typed fetch wrapper for backend API
│       └── utils.ts                    # cn() helper
├── start.sh                            # Start script (--local or --prod)
├── package.json
└── next.config.ts
```

## Running

```bash
# Local (port 3000, API -> localhost:7432)
./start.sh --local

# Production (port 3001, API -> https://api.noteweave.io)
NEXT_PUBLIC_API_URL=https://api.noteweave.io ./start.sh --prod
```

> `.env.local` overrides `.env.production` in Next.js. For prod builds, always pass `NEXT_PUBLIC_API_URL` explicitly.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NEXT_PUBLIC_API_URL` | `http://localhost:7432` | Backend API base URL |
