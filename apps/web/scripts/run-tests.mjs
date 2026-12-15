import { mkdtemp, readdir, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, relative, resolve, sep } from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const testRoots = ["src", "tests"];
const found = [];
async function walk(dir) {
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) { if (entry.name !== "node_modules") await walk(path); }
    else if (/\.test\.(mjs|js|ts|tsx)$/.test(entry.name)) found.push(path);
  }
}
for (const dir of testRoots) await walk(join(root, dir));
found.sort();
if (!found.length) throw new Error("No web tests discovered");

const outDir = await mkdtemp(join(tmpdir(), "factorix-web-tests-"));
try {
  const outputs = [];
  for (const [index, input] of found.entries()) {
    const output = join(outDir, `${String(index).padStart(2, "0")}-${relative(root, input).split(sep).join("_")}.mjs`);
    await build({ entryPoints: [input], outfile: output, bundle: true, platform: "node", format: "esm", target: "node22", logLevel: "warning" });
    outputs.push(output);
  }
  const code = await new Promise((resolveCode) => {
    const child = spawn(process.execPath, ["--test", ...outputs], { cwd: root, stdio: "inherit" });
    child.on("error", (error) => { console.error(error); resolveCode(1); });
    child.on("exit", (status, signal) => resolveCode(signal ? 1 : status ?? 1));
  });
  process.exitCode = code;
} finally {
  await rm(outDir, { recursive: true, force: true });
}
