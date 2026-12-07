import path from "node:path"
import tailwindcss from "@tailwindcss/vite"
import { tanstackRouter } from "@tanstack/router-plugin/vite"
import react from "@vitejs/plugin-react-swc"
import { defineConfig } from "vite"

import { DEV_SERVER_PORT } from "./dev-server"
import pkg from "./package.json"

// https://vitejs.dev/config/
export default defineConfig({
  // Keelstone: the backend does not serve the frontend; it is built to dist/ and served by its
  // own container (frontend/Dockerfile). The port of the development server is in dev-server.ts.
  // Keelstone: the version shown in the sidebar, from package.json, which scripts/version.py
  // keeps equal to VERSION at the root of the project.
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version),
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    port: DEV_SERVER_PORT,
    // Keelstone: another free port would be an origin the backend does not allow.
    strictPort: true,
  },
  resolve: {
    alias: {
      "@": path.resolve(import.meta.dirname, "./src"),
    },
  },
  plugins: [
    tanstackRouter({
      target: "react",
      autoCodeSplitting: true,
    }),
    react(),
    tailwindcss(),
  ],
})
