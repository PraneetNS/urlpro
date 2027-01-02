import { createHash } from "node:crypto";
import { readdirSync, readFileSync } from "node:fs";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

/** Writes /sw.js with the names of this build's files, so that the tools work offline. */
function serviceWorker(): Plugin {
  return {
    name: "shorttrace-service-worker",
    apply: "build",
    enforce: "post",
    generateBundle(_options, bundle) {
      const publicFiles = readdirSync("public");
      const files = [...Object.keys(bundle).filter((name) => name !== "index.html"), ...publicFiles];
      const hash = createHash("sha256");
      for (const [name, item] of Object.entries(bundle)) {
        hash.update(name).update(item.type === "chunk" ? item.code : item.source);
      }
      for (const name of publicFiles) {
        hash.update(name).update(readFileSync(`public/${name}`));
      }
      const template = readFileSync("sw.template.js", "utf-8");
      hash.update(template);
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: template
          .replace("__VERSION__", hash.digest("hex").slice(0, 12))
          .replace("__FILES__", JSON.stringify(files.sort().map((name) => `/${name}`))),
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), serviceWorker()],
  server: {
    port: 5173,
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test/setup.ts",
  },
});
