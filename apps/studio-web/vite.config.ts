import { resolve } from "node:path";

import { defineConfig, loadEnv } from "vite";
import type { Connect, Plugin, ProxyOptions } from "vite";

const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);

// The proxy attaches VITE_API_KEY to whatever reaches it, so a page of another site must not be
// able to send a write through it. Same rule as the $csrf_check guards in nginx.conf.template.
const rejectForeignWrites: Connect.NextHandleFunction = (request, response, next) => {
  const ownOrigin = `http://${request.headers.host ?? ""}`;
  if (SAFE_METHODS.has(request.method ?? "") || request.headers.origin === ownOrigin) {
    next();
    return;
  }
  response.statusCode = 403;
  response.end("Cross-origin write rejected");
};

const sameOriginWrites: Plugin = {
  name: "same-origin-writes",
  // Hooks that return nothing run before Vite's own middlewares, the proxy included.
  configureServer(server) {
    server.middlewares.use(rejectForeignWrites);
  },
  configurePreviewServer(server) {
    server.middlewares.use(rejectForeignWrites);
  },
};

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiTarget = env.API_TARGET ?? "http://localhost:8000";
  const apiKey = env.VITE_API_KEY ?? "";

  const proxyConfig: ProxyOptions = {
    target: apiTarget,
    configure: (proxy) => {
      proxy.on("proxyReq", (proxyReq) => proxyReq.removeHeader("x-admin-key"));
    },
    ...(apiKey && {
      headers: { "X-API-Key": apiKey },
    }),
  };

  return {
    plugins: [sameOriginWrites],
    build: env.STUDIO_BROWSER_TEST === "true"
      ? {
          rollupOptions: {
            input: {
              app: resolve(__dirname, "index.html"),
              assetUpload: resolve(__dirname, "browser-test/asset-upload.html"),
            },
          },
        }
      : undefined,
    // Dev server binds to localhost by default. Set VITE_DEV_HOST=0.0.0.0
    // to expose on the LAN — be aware this also exposes the API proxy
    // (and VITE_API_KEY if set) to network neighbours.
    server: {
      host: env.VITE_DEV_HOST ?? "127.0.0.1",
      port: 5173,
      proxy: {
        "/api": proxyConfig,
        "/artifacts": proxyConfig,
        "/health": proxyConfig,
        "/healthz": proxyConfig,
        "/docs": proxyConfig,
        "/openapi.json": proxyConfig,
      },
    },
  };
});
