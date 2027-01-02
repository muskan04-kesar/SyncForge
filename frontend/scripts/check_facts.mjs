import { existsSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

const frontendDir = resolve(import.meta.dirname, "..");
const repoRoot = resolve(frontendDir, "..");
const factsPath = resolve(frontendDir, "src", "data", "facts.json");
const generatorScript = resolve(repoRoot, "scripts", "generate_facts.py");
const evalResults = resolve(repoRoot, "eval", "results.json");

if (!existsSync(factsPath)) {
  console.error(`Missing ${factsPath}. Run: python scripts/generate_facts.py`);
  process.exit(1);
}

// When built inside the full monorepo / CI checkout, verify facts.json matches sources strictly.
if (existsSync(generatorScript) && existsSync(evalResults)) {
  const candidates = [
    resolve(repoRoot, ".venv", "Scripts", "python.exe"),
    resolve(repoRoot, ".venv", "bin", "python"),
    "python3",
    "python",
  ];
  let ran = false;
  for (const py of candidates) {
    if ((py.includes("\\") || py.includes("/")) && !existsSync(py)) {
      continue;
    }
    try {
      execFileSync(py, [generatorScript, "--check"], {
        cwd: repoRoot,
        stdio: "inherit",
      });
      ran = true;
      break;
    } catch (err) {
      // If Python exited with a non-zero status from generate_facts.py, fail the build immediately.
      if (err && typeof err === "object" && "status" in err && err.status !== null && err.status !== 0) {
        process.exit(Number(err.status) || 1);
      }
    }
  }
  if (!ran) {
    console.error("Python interpreter not found to verify facts.json against backend sources.");
    process.exit(1);
  }
}
