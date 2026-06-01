import type { NextConfig } from "next";

const isProd = process.env.NW_MODE === "prod";

const nextConfig: NextConfig = {
  distDir: isProd ? ".next-prod" : ".next",
  logging: {
    fetches: {
      fullUrl: false,
      hmrRefreshes: false,
    },
  },
  async headers() {
    // Dev needs 'unsafe-eval' (Next.js HMR uses eval), the local backend on
    // :7432/:7433, and ws:/wss: for the HMR socket. None of these reach prod.
    // Razorpay Checkout JS lives on checkout.razorpay.com; on success it
    // POSTs to api.razorpay.com and opens an iframe modal hosted on
    // razorpay.com / *.rzp.io. All three need to be whitelisted, plus
    // their telemetry domain (lumberjack.razorpay.com).
    const scriptSrc = isProd
      ? "script-src 'self' 'unsafe-inline' https://checkout.razorpay.com"
      : "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://checkout.razorpay.com";
    // ipapi.co: client-side country detection (useCountry hook). Same
    // host main_webapp/pricing.js calls — keeps logged-in + public
    // pricing surfaces using identical GeoIP signal.
    const connectSrc = isProd
      ? "connect-src 'self' https://api.noteweave.io wss://api.noteweave.io https://analytics.noteweave.io https://accounts.google.com https://api.razorpay.com https://lumberjack.razorpay.com https://ipapi.co"
      : "connect-src 'self' http://localhost:7432 http://localhost:7433 ws://localhost:7432 ws://localhost:7433 ws://localhost:3000 ws://localhost:3001 https://api.noteweave.io https://analytics.noteweave.io https://accounts.google.com https://api.razorpay.com https://lumberjack.razorpay.com https://ipapi.co";
    const imgSrc = isProd
      ? "img-src 'self' data: blob: https:"
      : "img-src 'self' data: blob: http: https:";
    const upgradeInsecure = isProd ? "upgrade-insecure-requests" : "";

    const csp = [
      "default-src 'self'",
      scriptSrc,
      "style-src 'self' 'unsafe-inline' https://api.fontshare.com https://fonts.googleapis.com",
      "font-src 'self' data: https://api.fontshare.com https://cdn.fontshare.com https://fonts.gstatic.com",
      imgSrc,
      connectSrc,
      // Razorpay opens its checkout in an iframe served from
       // api.razorpay.com (and *.rzp.io for the hosted-page fallback).
       "frame-src blob: https://accounts.google.com https://api.razorpay.com https://*.razorpay.com https://*.rzp.io",
      "frame-ancestors 'none'",
      "base-uri 'self'",
      "form-action 'self' https://accounts.google.com",
      "object-src 'none'",
      upgradeInsecure,
    ].filter(Boolean).join("; ");

    return [
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: csp },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), usb=(), payment=(), interest-cohort=()" },
          { key: "Cross-Origin-Opener-Policy", value: "same-origin-allow-popups" },
        ],
      },
    ];
  },
};

export default nextConfig;
