import type { Metadata } from "next";
import Script from "next/script";
import { AuthProvider } from "@/lib/auth-context";
import "./globals.css";

export const metadata: Metadata = {
  title: "Noteweave",
  description: "AI research agent — from hypothesis to paper, automated.",
};

const UMAMI_WEBSITE_ID = "a17ad855-c66c-4b75-a0ad-49c9829d5696";
const UMAMI_HOST = "https://analytics.noteweave.io";
const isProd = process.env.NW_MODE === "prod";

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" className="h-full antialiased">
      <body className="min-h-full flex flex-col">
        <AuthProvider>
          {children}
        </AuthProvider>
        {isProd && (
          <Script
            src={`${UMAMI_HOST}/script.js`}
            data-website-id={UMAMI_WEBSITE_ID}
            strategy="afterInteractive"
            async
          />
        )}
      </body>
    </html>
  );
}
