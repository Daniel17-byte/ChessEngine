import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  outputFileTracingRoot: __dirname,
  async rewrites() {
    // Local development: Docker routes these paths at the edge proxy instead.
    return [
      { source: "/api/:path*", destination: `${process.env.GATEWAY_INTERNAL_URL || "http://127.0.0.1:8080"}/api/:path*` },
      { source: "/socket.io/:path*", destination: `${process.env.AI_INTERNAL_URL || "http://127.0.0.1:5050"}/socket.io/:path*` },
    ];
  },
  allowedDevOrigins: ["192.168.*.*", "10.*.*.*"],
};

export default nextConfig;