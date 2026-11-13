import type { NextConfig } from "next";

// Baseline hardening for the web app. A full CSP needs nonces for Next's inline bootstrap scripts;
// until that is configured, framing and sniffing are blocked and the referrer is trimmed.
const nextConfig: NextConfig = {
  // The staging image runs `node server.js` from `.next/standalone`. Opt-in so the local
  // `npm run build && npm run start` workflow keeps working unchanged.
  ...(process.env.NEXT_STANDALONE === "1" ? { output: "standalone" as const } : {}),
  poweredByHeader: false,
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
        ],
      },
    ];
  },
};

export default nextConfig;
