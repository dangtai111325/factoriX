#!/usr/bin/env node
/**
 * harness/toolchain/prepare-verify.mjs — integrity gates for prepare.sh.
 *
 *   prepare-verify.mjs check  <tarball>           verify sha512 against PIN_TS_INTEGRITY
 *   prepare-verify.mjs record <tarball> <tsDir>   verify again, check the extracted version,
 *                                                 write <cache>/MANIFEST.json
 *
 * The expected SRI string comes from apps/web/package-lock.json (node_modules/typescript), so a
 * registry substitution that changes the bytes is refused instead of silently installed.
 * No timestamps: the manifest is reproducible for a given pin.
 */

import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const [, , mode, tarball, tsDir] = process.argv;
const version = process.env.PIN_TS_VERSION;
const integrity = process.env.PIN_TS_INTEGRITY;

function die(message) {
  process.stderr.write(`prepare-verify: ${message}\n`);
  process.exit(1);
}

function sri(path) {
  return 'sha512-' + createHash('sha512').update(readFileSync(path)).digest('base64');
}

if (mode === 'matches') {
  const manifest = JSON.parse(readFileSync('/toolchain/MANIFEST.json', 'utf8'));
  const pkg = JSON.parse(readFileSync(join(process.env.HARNESS_TYPESCRIPT, 'package.json'), 'utf8'));
  if (manifest.typescript?.version !== tarball || manifest.typescript?.integrity !== tsDir || pkg.version !== tarball) {
    die('installed TypeScript does not match this checkout pin');
  }
  process.exit(0);
}

if (!version || !integrity) die('PIN_TS_VERSION and PIN_TS_INTEGRITY must be set (source pins.env)');
if (!tarball) die(`usage: prepare-verify.mjs <check|record> <tarball> [typescriptDir]`);

const actual = sri(tarball);
if (actual !== integrity) {
  die(`integrity mismatch for ${tarball}\n  expected ${integrity}\n  actual   ${actual}`);
}

if (mode === 'check') {
  process.stdout.write(`prepare-verify: integrity ok for typescript@${version}\n`);
} else if (mode === 'record') {
  if (!tsDir) die('record needs the extracted typescript directory');
  const pkg = JSON.parse(readFileSync(join(tsDir, 'package.json'), 'utf8'));
  if (pkg.version !== version) die(`extracted version ${pkg.version} != pinned ${version}`);
  const manifest = {
    schema: 1,
    typescript: {
      version,
      integrity,
      tarball: process.env.PIN_TS_TARBALL || null,
      tarball_sha512_sri: actual,
    },
    images: {
      node: process.env.PIN_NODE_IMAGE || null,
      python: process.env.PIN_PYTHON_IMAGE || null,
    },
    prepared_by: 'harness/toolchain/prepare.sh',
  };
  writeFileSync(join(tsDir, '..', '..', 'MANIFEST.json'), JSON.stringify(manifest, null, 2) + '\n');
  process.stdout.write(`prepare-verify: manifest written for typescript@${version}\n`);
} else {
  die(`unknown mode '${mode}' (expected check or record)`);
}
