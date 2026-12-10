#!/usr/bin/env node
/**
 * harness/toolchain/request.mjs — build the extractor's stdin request from paths on disk.
 *
 *   node harness/toolchain/request.mjs [PATH ...]
 *
 * PATH is repository-relative (the sandbox runs with cwd /repo). A directory is expanded
 * recursively; build/vendor directories are skipped. Output goes to stdout as
 * {"root": "<cwd>", "paths": [...]} with lexicographically sorted, de-duplicated paths, so the
 * request itself is deterministic and can be captured in a test.
 */

import { readdirSync, statSync } from 'node:fs';
import { join, posix } from 'node:path';

const SOURCE_EXTENSIONS = new Set(['.ts', '.tsx', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs']);
const SKIP_DIRECTORIES = new Set(['node_modules', 'dist', 'build', '.git', '.cache', 'coverage', '__pycache__']);

const root = process.cwd();
const collected = [];
const problems = [];

function walk(absoluteDir, relativeDir) {
  const entries = readdirSync(absoluteDir, { withFileTypes: true });
  entries.sort((left, right) => (left.name < right.name ? -1 : left.name > right.name ? 1 : 0));
  for (const entry of entries) {
    const relative = relativeDir ? `${relativeDir}/${entry.name}` : entry.name;
    if (entry.isDirectory()) {
      if (!SKIP_DIRECTORIES.has(entry.name)) walk(join(absoluteDir, entry.name), relative);
    } else if (entry.isFile() && SOURCE_EXTENSIONS.has(posix.extname(entry.name).toLowerCase())) {
      collected.push(relative);
    }
  }
}

const args = process.argv.slice(2);
if (args.length === 0) {
  process.stderr.write('usage: request.mjs PATH [PATH ...]\n');
  process.exit(64);
}

for (const arg of args) {
  const normalized = posix.normalize(String(arg).split('\\').join('/'));
  const segments = normalized.split('/');
  let stats;
  try {
    stats = statSync(join(root, ...segments));
  } catch {
    problems.push(`missing: ${arg}`);
    continue;
  }
  if (stats.isDirectory()) walk(join(root, ...segments), normalized === '.' ? '' : normalized);
  else if (stats.isFile()) collected.push(normalized);
  else problems.push(`not a file or directory: ${arg}`);
}

if (problems.length > 0) {
  for (const problem of problems) process.stderr.write(`request.mjs: ${problem}\n`);
  process.exit(2);
}

const paths = Array.from(new Set(collected)).sort();
process.stdout.write(JSON.stringify({ root, paths }) + '\n');
