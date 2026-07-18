import { build } from "esbuild";
import { cp, mkdir } from "node:fs/promises";

await mkdir("dist", { recursive: true });
await build({
  entryPoints: ["src/code.ts"],
  bundle: true,
  outfile: "dist/code.js",
  target: "es2022",
  define: {
    FIGMA_BRIDGE_API_URL: JSON.stringify(process.env.FIGMA_BRIDGE_API_URL ?? "http://localhost:7071/api"),
  },
});
await cp("src/ui.html", "dist/ui.html");