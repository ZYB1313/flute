// 从 stdin 读说法数组，向 stdout 写每条的候选数组。供 eval_spoken_formula.py 调用。
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
const root = fileURLToPath(new URL("../frontend/", import.meta.url));
const require = createRequire(root + "package.json");
const { build } = require("esbuild");
const out = await build({
  entryPoints: [root + "src/composables/useFormulaParse.ts"], bundle: true, write: false,
  format: "esm", platform: "node", alias: { "@": root + "src" }, logLevel: "error",
  absWorkingDir: root, define: { "process.env.NODE_ENV": '"production"' }, external: [],
});
const { parseFormula } = await import(
  "data:text/javascript;base64," + Buffer.from(out.outputFiles[0].text).toString("base64")
);
process.stdout.write(JSON.stringify(JSON.parse(readFileSync(0, "utf8")).map((s) => parseFormula(s))));
