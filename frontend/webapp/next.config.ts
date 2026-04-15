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
};

export default nextConfig;
