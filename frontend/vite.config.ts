import { defineConfig, loadEnv, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { securityHeaders, toHeadersFile, type CspEnv } from "./vite.csp";

// Writes dist/_headers so Cloudflare Pages sends the Content-Security-Policy (see vite.csp.ts).
function securityHeadersFile(env: CspEnv): Plugin {
  return {
    name: "safefile-security-headers",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "_headers",
        source: toHeadersFile(env),
      });
    },
  };
}

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  const vars = loadEnv(mode, process.cwd(), "VITE_");
  const cspEnv: CspEnv = {
    apiBaseUrl: vars.VITE_API_BASE_URL ?? "",
    userPoolId: vars.VITE_COGNITO_USER_POOL_ID ?? "",
  };

  return {
    plugins: [react(), tailwindcss(), securityHeadersFile(cspEnv)],
    define: {
      global: "globalThis",
    },
    server: {
      allowedHosts: ["fyp-test.dev-r.org"],
    },
    // `vite preview` serves the built app with the same headers, to check the policy locally.
    preview: {
      headers: securityHeaders(cspEnv),
    },
  };
});
