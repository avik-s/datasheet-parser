import type { NextConfig } from "next";

const config: NextConfig = {
  outputFileTracingRoot: process.cwd(),
  async rewrites() {
    return [{ source: "/api/:path*", destination: (process.env.API_URL || "http://localhost:8000") + "/v1/:path*" }];
  },
};

export default config;
