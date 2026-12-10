# harness/toolchain — isolated, offline extraction runtime

Two things live here:

1. **A sandbox runner** (`run.sh`) that executes a command against the checkout with no network,
   no host environment, no host mounts beyond the checkout itself, and a pinned image digest.
2. **The TypeScript/JavaScript indexer wrapper** (`prepare.sh`, `extract.sh`, `request.mjs`) around
   `harness/extract/ts_index.mjs`, so the extractor runs the same way on every machine.

Nothing here touches the application, the database, or production. The checkout is mounted
read-only, and no output is ever written into the repository.

## Invocation (expected use)

```sh
# one-time, the only step with network access (pulls the pinned images, downloads the compiler)
harness/toolchain/prepare.sh

# index the frontend (default path apps/web/src) -> JSON on stdout
harness/toolchain/extract.sh > /tmp/ts_index.json

# index explicit paths (files or directories, repository-relative)
harness/toolchain/extract.sh apps/web/src apps/web/vite.config.ts

# index through an explicit request document (the form the graph invokes)
printf '%s' '{"root":"/repo","paths":["apps/web/src/App.tsx"]}' \
  | sh harness/toolchain/run.sh node /repo/harness/extract/ts_index.mjs

# run any command inside the sandbox (node 22 or python 3.12 image)
harness/toolchain/run.sh node -e 'console.log(process.version)'
harness/toolchain/run.sh --image python -- python3 -c 'import sys; print(sys.version)'

# verify isolation + extractor behaviour
harness/toolchain/selftest.sh
```

`extract.sh` performs two sandbox invocations: `request.mjs` expands the paths into the request
document, then `ts_index.mjs` consumes that document on stdin. Both run offline.

Toolchain state is kept **outside the checkout**, keyed per worktree exactly like
`harness/repo.py`'s `state_dir`, so the repository stays clean and two worktrees never collide:

```
${HARNESS_STATE_DIR:-/srv/dangtai/iiot-platform/state}/<sha256(worktree path)[:24]>/toolchain/
    MANIFEST.json              what is installed, with the verified SRI string
    node_modules/typescript/   the compiler (5.9.3)
```

`HARNESS_TOOLCHAIN_DIR` overrides the toolchain directory itself (e.g. on a machine without
`/srv`), and `run.sh`/`prepare.sh` refuse a location inside the checkout so a shared worktree can
never smuggle build state into a commit.

`extract.sh` performs two sandbox invocations: `request.mjs` expands the paths into the request
document, then `ts_index.mjs` consumes that document on stdin. Both run offline.

## Extractor contract

`node harness/extract/ts_index.mjs` reads JSON on stdin and writes JSON on stdout:

```json
{"root": "/repo", "paths": ["apps/web/src/App.tsx"]}
```

```json
{
  "files": [
    {
      "path": "apps/web/src/App.tsx",
      "symbols": [{"name": "App", "kind": "function", "line": 228, "end": 245}],
      "refs": [{"kind": "import", "name": "./pages/Setup/SetupPage", "line": 13, "target_path": "apps/web/src/pages/Setup/SetupPage.tsx"}],
      "routes": [{"method": null, "path": "/overview", "line": 128, "name": "OverviewPage"}],
      "errors": []
    }
  ]
}
```

* `files` follows the order of `paths`, after collapsing duplicates. Each file is indexed once.
* `path` is repository-relative POSIX (`apps/web/src/App.tsx`); absolute inputs are accepted only
  when they live under `root`, `..` segments are normalised, and anything escaping `root` is
  reported as an error instead of being read.
* Line numbers are 1-based; `end` is the declaration's last line. This matches
  `harness/extract/python_ast.py` so both extractors feed the same graph.
* `kind` is one of `function`, `class`, `interface`, `type`, `enum`, `variable`, `method`,
  `property`, `namespace`. Nested declarations are dotted (`Alpha.run`, `outer.inner`), exactly
  like the Python extractor's `Class.method`.
* `refs[].kind` is `import` or `call`. An import ref's `name` is the module specifier as written;
  a call ref's `name` is the callee chain (`beta`, `api.get`), or `<dynamic>` when the callee is not
  a plain name chain (matching `python_ast.py`'s fallback).
* `routes[].method` is `null`: this project's TypeScript is a React client. Routes come from JSX
  `<Route path="…" element={<Component />} />`; `name` is the rendered component (`Route` when the
  element is absent or not a JSX element). HTTP methods live in the FastAPI backend and belong to
  the Python extractor.
* `errors` carries only real problems: parser diagnostics (`TS1005: …`), unreadable files, and
  unsupported extensions. Unresolved imports are **not** errors.

### Resolved versus unresolved

`target_path` is present only when a file probe proved the target exists:

| Specifier | Behaviour |
| --- | --- |
| `./b`, `../lib/x`, `./b.js` | resolved against the importing file's directory; `.js`/`.jsx`/`.mjs`/`.cjs` map onto `.ts`/`.tsx`/`.mts`/`.cts`/`.d.ts`; extensionless specifiers probe `RESOLVE_SUFFIXES` then `index.*` |
| `/src/x` | resolved from the repository root |
| `react`, `echarts`, any bare name | **unresolved** — no `target_path`; `node_modules` is never consulted because it is not repository structure |
| tsconfig `baseUrl` / `paths` alias | resolved when the nearest `tsconfig.json` at or above the file declares it, then probed on disk |

A call gets a `target_path` only when its root identifier is an imported binding whose module
resolved; local calls, method calls on objects, and dynamic callees carry no target. Nothing is
inferred: an absent `target_path` means "not proven", never "no dependency".

Known limits, deliberately not guessed:
* JSX components are referenced (a `call` ref named after the tag) but lowercase/DOM tags are not.
* Non-literal route paths (`path={computed}`) and route tables built from plain objects are skipped,
  because the same `path: '…'` shape is used by navigation menus (`features/dashboard/nav.ts`) and
  treating those as routes would invent connections.

## Sandbox invariants

`run.sh` executes every command with:

* `--network none` — verified by `selftest.sh`, which fails if a TCP connect succeeds.
* `--pull=never` — an offline run can never reach a registry; only `prepare.sh` pulls, explicitly,
  for the digests it needs.
* Environment = `HOME`, `HARNESS_ROOT` (+ `HARNESS_TYPESCRIPT` for node) only. No `--env-file`, no
  bare `-e NAME` passthrough, so credentials in the operator's shell cannot leak in.
* Mounts: the checkout at `/repo` **read-only** and the prepared compiler cache at `/toolchain`
  read-only. Nothing else — no writable mount, no Docker socket, no `/srv`, no home directory, no
  production path.
* `--read-only` root filesystem, `--tmpfs /tmp`, `--cap-drop ALL`,
  `--security-opt no-new-privileges`, `--pids-limit 256`, 1 GiB memory, non-root `uid:gid`.
* Images pinned by **digest** in `pins.env` — `node@sha256:bb1b…` (v22.24.0, the same base as the
  project Dockerfile's web stage) and `python@sha256:44cf…` (3.12.16, same base as the runtime
  stage). Both were pulled from Docker Hub and verified with `--network none` before pinning.

`prepare.sh` is the only network-touching step. It pulls the pinned image digests if they are
missing, fetches `typescript@5.9.3` — the version in `apps/web/package-lock.json` — recomputes the
tarball's SHA-512 and refuses to install on any mismatch with the lockfile's own SRI string, stages
the result in `HARNESS_TOOLCHAIN_DIR/.prepare.$$`, swaps it in, and records `MANIFEST.json`.
Everything after that runs with `--network none --pull=never`.

## Pins and re-pinning

`pins.env` is the single source of truth.

* TypeScript: keep `PIN_TS_VERSION` and `PIN_TS_INTEGRITY` equal to `apps/web/package-lock.json`'s
  `node_modules/typescript` entry, then re-run `prepare.sh`.
* Images: `docker pull <tag>`, `docker image inspect <tag> --format '{{index .RepoDigests 0}}'`,
  verify with `docker run --rm --network none <digest> <runtime> --version`, and update the digest.
  Never pin a movable tag.

## Verification recorded

`selftest.sh` covers: pinned runtime versions, compiler reachable offline, network unreachable,
no leaked environment variables, no host paths visible, the extractor contract suite in
`selftest.mjs` (symbols and lines, resolved/unresolved imports, `.js` → `.ts` substitution, JSX
routes, parse errors, path normalisation, duplicate collapsing, deterministic output), and a
full `apps/web/src` extraction whose SHA-256 must be identical across two runs.

Recorded on the VPS checkout (`harness/foundation`, 2026-12-10):

| check | result |
| --- | --- |
| images | node v22.24.0 (`sha256:bb1b…`), python 3.12.16 (`sha256:44cf…`), both `--network none` |
| network inside sandbox | refused |
| environment inside sandbox | `HOME`, `HARNESS_ROOT`, `HARNESS_TYPESCRIPT` only |
| fixture suite | 5 files, 15 symbols, 14 refs (6 resolved), 2 routes, 3 parse errors — all assertions pass |
| `apps/web/src` | 230 files, 16 512 symbols, 25 340 refs (1 413 imports / 1 068 resolved, 23 927 calls / 3 874 resolved), 68 routes, 0 errors |
| resolution integrity | 0 unresolved relative imports; all 4 942 resolved `target_path`s exist on disk |
| determinism | identical SHA-256 across repeated runs |
