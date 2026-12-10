#!/usr/bin/env node
/**
 * harness/extract/ts_index.mjs — deterministic TypeScript/JavaScript structure extractor.
 *
 * Contract (see harness/toolchain/README.md):
 *   stdin  JSON {root: string, paths: string[]}
 *   stdout JSON {files: [{path, symbols: [{name, kind, line, end}],
 *                         refs:    [{kind: 'import'|'call', name, line, target_path?}],
 *                         routes:  [{method, path, line, name}],
 *                         errors:  string[]}]}
 *
 * Rules:
 *  - Purely syntactic: the TypeScript parser is used, never the type checker, so no
 *    node_modules / tsconfig type resolution is required beyond the parser itself.
 *  - Deterministic: same checkout + same input produce byte-identical output. No
 *    timestamps, no absolute paths, no filesystem iteration order.
 *  - Honest: a connection is emitted only when the compiler's syntax plus an explicit
 *    on-disk file probe prove it. Unresolved specifiers simply carry no `target_path`;
 *    nothing is guessed.
 *  - `path` values are repository-relative POSIX paths (no leading "./", no backslashes).
 *  - Line numbers are 1-based, `end` is the last line of the declaration, matching the
 *    Python extractor (harness/extract/python_ast.py) so both feed the same graph.
 */

import { createRequire } from 'node:module';
import { readFileSync, statSync } from 'node:fs';
import { isAbsolute, join, posix } from 'node:path';

const require = createRequire(import.meta.url);

// A consumer that closes the pipe early (head, a streaming reader) must not look like a failure.
process.stdout.on('error', (error) => {
  if (error && error.code === 'EPIPE') process.exit(0);
  process.stderr.write(`ts_index: stdout error: ${(error && error.code) || error}\n`);
  process.exit(1);
});

/** Extensions probed when resolving a module specifier, in TypeScript's own priority order. */
const RESOLVE_SUFFIXES = ['.ts', '.tsx', '.d.ts', '.mts', '.cts', '.js', '.jsx', '.mjs', '.cjs', '.json'];

/** Source extension -> ts.ScriptKind member. Anything else is reported, not parsed. */
const SCRIPT_KINDS = {
  '.ts': 'TS',
  '.mts': 'TS',
  '.cts': 'TS',
  '.tsx': 'TSX',
  '.js': 'JS',
  '.mjs': 'JS',
  '.cjs': 'JS',
  '.jsx': 'JSX',
};

const USAGE = 'stdin must be JSON: {"root": "<abs dir>", "paths": ["<repo-relative file>", ...]}';

function fail(message, code) {
  process.stderr.write(`ts_index: ${message}\n`);
  process.exit(code);
}

/** Load the TypeScript compiler: HARNESS_TYPESCRIPT first, then ordinary require. */
function loadTypescript() {
  const candidates = [];
  if (process.env.HARNESS_TYPESCRIPT) candidates.push(process.env.HARNESS_TYPESCRIPT);
  candidates.push('typescript');
  const tried = [];
  for (const candidate of candidates) {
    try {
      const mod = require(candidate);
      if (mod && typeof mod.createSourceFile === 'function') return mod;
      tried.push(`${candidate}: not a TypeScript module`);
    } catch (error) {
      tried.push(`${candidate}: ${error && error.code ? error.code : error && error.message}`);
    }
  }
  fail(
    `typescript-unavailable (set HARNESS_TYPESCRIPT to the compiler directory, e.g. /toolchain/node_modules/typescript) [${tried.join('; ')}]`,
    3,
  );
}

function isFile(rootAbs, rel) {
  try {
    return statSync(join(rootAbs, ...rel.split('/'))).isFile();
  } catch {
    return false;
  }
}

/**
 * Normalise a caller-supplied path to a repository-relative POSIX path.
 * Absolute paths are accepted only when they live under `root`.
 */
function normalizeRelative(rootAbs, rawPath) {
  const raw = String(rawPath).split('\\').join('/');
  const rootPosix = rootAbs.split('\\').join('/').replace(/\/+$/, '');
  let rel = raw;
  if (isAbsolute(raw) || /^[A-Za-z]:\//.test(raw)) {
    if (raw === rootPosix) rel = '.';
    else if (raw.startsWith(rootPosix + '/')) rel = raw.slice(rootPosix.length + 1);
    else throw new Error('path-outside-root');
  }
  const normalized = posix.normalize(rel);
  if (normalized === '.' || normalized === '..' || normalized.startsWith('../') || normalized.startsWith('/')) {
    throw new Error('path-outside-root');
  }
  return normalized;
}

function lineOf(sourceFile, position) {
  return sourceFile.getLineAndCharacterOfPosition(position).line + 1;
}

// --------------------------------------------------------------------------------------------
// Module resolution — an explicit file probe, never an inference.
// --------------------------------------------------------------------------------------------

const tsconfigCache = new Map();

function parseTsconfig(ts, rootAbs, relPath, dirRel) {
  const read = ts.readConfigFile(join(rootAbs, ...relPath.split('/')), ts.sys.readFile);
  const options = read.config && read.config.compilerOptions;
  if (!options) return null;
  const baseUrl = typeof options.baseUrl === 'string' ? options.baseUrl : '.';
  const baseRel = posix.normalize(posix.join(dirRel, baseUrl.split('\\').join('/')));
  const paths = options.paths && typeof options.paths === 'object' ? options.paths : null;
  return { baseRel, paths };
}

/** Nearest tsconfig.json at or above the file's directory, if it declares baseUrl/paths. */
function tsconfigFor(ts, rootAbs, fileDirRel) {
  const visited = [];
  let dir = fileDirRel;
  for (;;) {
    if (tsconfigCache.has(dir)) {
      const cached = tsconfigCache.get(dir);
      for (const seen of visited) tsconfigCache.set(seen, cached);
      return cached;
    }
    visited.push(dir);
    const relPath = dir ? `${dir}/tsconfig.json` : 'tsconfig.json';
    if (isFile(rootAbs, relPath)) {
      const parsed = parseTsconfig(ts, rootAbs, relPath, dir);
      for (const seen of visited) tsconfigCache.set(seen, parsed);
      return parsed;
    }
    if (!dir) return null;
    dir = posix.dirname(dir);
    if (dir === '.' || dir === '') dir = '';
  }
}

function probe(rootAbs, baseRel) {
  const candidates = [];
  const ext = posix.extname(baseRel);
  if (ext) {
    candidates.push(baseRel);
    if (['.js', '.jsx', '.mjs', '.cjs'].includes(ext)) {
      const stem = baseRel.slice(0, baseRel.length - ext.length);
      for (const suffix of ['.ts', '.tsx', '.mts', '.cts', '.d.ts']) candidates.push(stem + suffix);
    }
  } else {
    for (const suffix of RESOLVE_SUFFIXES) candidates.push(baseRel + suffix);
  }
  for (const suffix of RESOLVE_SUFFIXES) candidates.push(posix.join(baseRel, 'index' + suffix));
  for (const candidate of candidates) {
    if (isFile(rootAbs, candidate)) return candidate;
  }
  return null;
}

function aliasProbe(rootAbs, tsconfig, specifier) {
  if (!tsconfig) return null;
  if (tsconfig.paths) {
    const patterns = Object.keys(tsconfig.paths);
    for (const pattern of patterns) {
      const targets = tsconfig.paths[pattern];
      if (!Array.isArray(targets) || targets.length === 0) continue;
      const star = pattern.indexOf('*');
      let captured = null;
      if (star === -1) {
        if (pattern === specifier) captured = '';
      } else {
        const head = pattern.slice(0, star);
        const tail = pattern.slice(star + 1);
        if (specifier.length >= head.length + tail.length && specifier.startsWith(head) && specifier.endsWith(tail)) {
          captured = specifier.slice(head.length, specifier.length - tail.length);
        }
      }
      if (captured === null) continue;
      for (const target of targets) {
        if (typeof target !== 'string') continue;
        const substituted = target.split('*').join(captured);
        const base = posix.normalize(posix.join(tsconfig.baseRel, substituted));
        const hit = probe(rootAbs, base);
        if (hit) return hit;
      }
    }
  }
  if (tsconfig.baseRel) {
    const base = posix.normalize(posix.join(tsconfig.baseRel, specifier));
    if (!base.startsWith('..')) {
      const hit = probe(rootAbs, base);
      if (hit) return hit;
    }
  }
  return null;
}

function makeResolver(ts, rootAbs, fileDirRel) {
  const tsconfig = tsconfigFor(ts, rootAbs, fileDirRel);
  return function resolveSpecifier(specifier) {
    if (typeof specifier !== 'string' || specifier === '') return null;
    if (specifier.startsWith('./') || specifier.startsWith('../')) {
      const base = posix.normalize(posix.join(fileDirRel, specifier));
      if (base.startsWith('..')) return null;
      return probe(rootAbs, base);
    }
    if (specifier.startsWith('/')) {
      const base = posix.normalize(specifier.slice(1));
      if (base.startsWith('..')) return null;
      return probe(rootAbs, base);
    }
    // Bare specifier: only a declared tsconfig alias/baseUrl can resolve it here.
    // node_modules is deliberately not consulted — that is not repository structure.
    return aliasProbe(rootAbs, tsconfig, specifier);
  };
}

// --------------------------------------------------------------------------------------------
// Per-file extraction
// --------------------------------------------------------------------------------------------

function staticString(node, ts) {
  if (!node) return null;
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) return node.text;
  return null;
}

function memberName(node, ts) {
  if (!node) return null;
  if (ts.isIdentifier(node) || ts.isPrivateIdentifier(node)) return node.text;
  if (ts.isStringLiteral(node) || ts.isNumericLiteral(node)) return node.text;
  return null;
}

/** Dotted text of a call callee, or null when the callee is not a plain name chain. */
function calleeText(node, ts) {
  if (!node) return null;
  if (ts.isIdentifier(node)) return node.text;
  if (node.kind === ts.SyntaxKind.ThisKeyword) return 'this';
  if (node.kind === ts.SyntaxKind.SuperKeyword) return 'super';
  if (ts.isPropertyAccessExpression(node)) {
    const left = calleeText(node.expression, ts);
    const right = memberName(node.name, ts);
    if (left === null || right === null) return null;
    return `${left}.${right}`;
  }
  if (ts.isParenthesizedExpression(node) || ts.isNonNullExpression(node)) return calleeText(node.expression, ts);
  return null;
}

/** Root identifier of a dotted name chain, used to look up an imported binding. */
function rootIdentifier(chain, ts) {
  if (!chain) return null;
  const [root] = chain.split('.');
  return root === 'this' || root === 'super' ? null : root;
}

function indexFile(ts, rootAbs, relPath) {
  const result = { path: relPath, symbols: [], refs: [], routes: [], errors: [] };

  let text;
  try {
    text = readFileSync(join(rootAbs, ...relPath.split('/')), 'utf8');
  } catch (error) {
    result.errors.push(`read-error: ${(error && error.code) || 'unknown'}`);
    return result;
  }

  const extension = posix.extname(relPath).toLowerCase();
  const scriptKind = SCRIPT_KINDS[extension];
  if (!scriptKind) {
    result.errors.push(`unsupported-extension: ${extension || '(none)'}`);
    return result;
  }

  if (text.charCodeAt(0) === 0xfeff) text = text.slice(1);

  const sourceFile = ts.createSourceFile(relPath, text, ts.ScriptTarget.Latest, true, ts.ScriptKind[scriptKind]);
  const fileDirRel = posix.dirname(relPath) === '.' ? '' : posix.dirname(relPath);
  const resolveSpecifier = makeResolver(ts, rootAbs, fileDirRel);

  for (const diagnostic of sourceFile.parseDiagnostics || []) {
    const where = typeof diagnostic.start === 'number' ? ` (line ${lineOf(sourceFile, diagnostic.start)})` : '';
    result.errors.push(`TS${diagnostic.code}: ${ts.flattenDiagnosticMessageText(diagnostic.messageText, ' ')}${where}`);
  }

  // Import bindings: local name -> module specifier. Used only to resolve call targets.
  const bindings = new Map();
  const collectBindings = (node) => {
    if (ts.isImportDeclaration(node)) {
      const specifier = staticString(node.moduleSpecifier, ts);
      const clause = node.importClause;
      if (specifier && clause) {
        if (clause.name) bindings.set(clause.name.text, specifier);
        const named = clause.namedBindings;
        if (named) {
          if (ts.isNamespaceImport(named)) bindings.set(named.name.text, specifier);
          else if (ts.isNamedImports(named)) {
            for (const element of named.elements) bindings.set(element.name.text, specifier);
          }
        }
      }
    } else if (ts.isImportEqualsDeclaration(node)) {
      const ref = node.moduleReference;
      if (ts.isExternalModuleReference(ref)) {
        const specifier = staticString(ref.expression, ts);
        if (specifier) bindings.set(node.name.text, specifier);
      }
    }
    ts.forEachChild(node, collectBindings);
  };
  collectBindings(sourceFile);

  // ---- symbols and routes -------------------------------------------------------------------
  const addSymbol = (name, kind, node) => {
    result.symbols.push({
      name,
      kind,
      line: lineOf(sourceFile, node.getStart(sourceFile)),
      end: lineOf(sourceFile, node.getEnd()),
    });
  };

  const isFunctionLikeInit = (node) =>
    !!node && (node.kind === ts.SyntaxKind.ArrowFunction || node.kind === ts.SyntaxKind.FunctionExpression);

  const visitSymbols = (node, prefix) => {
    switch (node.kind) {
      case ts.SyntaxKind.FunctionDeclaration: {
        const name = node.name ? prefix + node.name.text : prefix + 'default';
        addSymbol(name, 'function', node);
        ts.forEachChild(node, (child) => visitSymbols(child, name + '.'));
        return;
      }
      case ts.SyntaxKind.ClassDeclaration: {
        const label = node.name ? node.name.text : 'default';
        const name = prefix + label;
        addSymbol(name, 'class', node);
        ts.forEachChild(node, (child) => visitSymbols(child, name + '.'));
        return;
      }
      case ts.SyntaxKind.InterfaceDeclaration: {
        const name = prefix + node.name.text;
        addSymbol(name, 'interface', node);
        ts.forEachChild(node, (child) => visitSymbols(child, name + '.'));
        return;
      }
      case ts.SyntaxKind.TypeAliasDeclaration: {
        addSymbol(prefix + node.name.text, 'type', node);
        return;
      }
      case ts.SyntaxKind.EnumDeclaration: {
        const name = prefix + node.name.text;
        addSymbol(name, 'enum', node);
        ts.forEachChild(node, (child) => visitSymbols(child, name + '.'));
        return;
      }
      case ts.SyntaxKind.ModuleDeclaration: {
        const label = memberName(node.name, ts);
        const name = label ? prefix + label : prefix + 'module';
        addSymbol(name, 'namespace', node);
        ts.forEachChild(node, (child) => visitSymbols(child, name + '.'));
        return;
      }
      case ts.SyntaxKind.MethodDeclaration:
      case ts.SyntaxKind.MethodSignature: {
        const label = memberName(node.name, ts);
        if (!label) break;
        addSymbol(prefix + label, 'method', node);
        ts.forEachChild(node, (child) => visitSymbols(child, prefix + label + '.'));
        return;
      }
      case ts.SyntaxKind.Constructor: {
        addSymbol(prefix + 'constructor', 'method', node);
        ts.forEachChild(node, (child) => visitSymbols(child, prefix + 'constructor.'));
        return;
      }
      case ts.SyntaxKind.PropertyDeclaration:
      case ts.SyntaxKind.PropertySignature:
      case ts.SyntaxKind.GetAccessor:
      case ts.SyntaxKind.SetAccessor: {
        const label = memberName(node.name, ts);
        if (!label) break;
        addSymbol(prefix + label, 'property', node);
        ts.forEachChild(node, (child) => visitSymbols(child, prefix + label + '.'));
        return;
      }
      case ts.SyntaxKind.VariableStatement: {
        for (const declaration of node.declarationList.declarations) {
          if (ts.isIdentifier(declaration.name)) {
            const name = prefix + declaration.name.text;
            const initializer = declaration.initializer;
            const kind = isFunctionLikeInit(initializer)
              ? 'function'
              : initializer && initializer.kind === ts.SyntaxKind.ClassExpression
                ? 'class'
                : 'variable';
            addSymbol(name, kind, declaration);
            if (initializer) ts.forEachChild(initializer, (child) => visitSymbols(child, name + '.'));
          } else {
            // Destructuring: record the bound identifiers, never the pattern text.
            const addBoundNames = (pattern) => {
              if (!pattern) return;
              if (ts.isIdentifier(pattern)) {
                addSymbol(prefix + pattern.text, 'variable', pattern);
                return;
              }
              if (ts.isObjectBindingPattern(pattern) || ts.isArrayBindingPattern(pattern)) {
                for (const element of pattern.elements) {
                  if (ts.isBindingElement(element)) addBoundNames(element.name);
                  else if (ts.isObjectBindingPattern(element) || ts.isArrayBindingPattern(element)) addBoundNames(element);
                }
              }
            };
            addBoundNames(declaration.name);
            if (declaration.initializer) {
              ts.forEachChild(declaration.initializer, (child) => visitSymbols(child, prefix));
            }
          }
        }
        return;
      }
      case ts.SyntaxKind.ExportAssignment: {
        if (isFunctionLikeInit(node.expression)) {
          addSymbol(prefix + 'default', 'function', node);
          ts.forEachChild(node.expression, (child) => visitSymbols(child, prefix + 'default.'));
        } else if (node.expression && node.expression.kind === ts.SyntaxKind.ClassExpression) {
          addSymbol(prefix + 'default', 'class', node);
        }
        return;
      }
      default:
        break;
    }
    ts.forEachChild(node, (child) => visitSymbols(child, prefix));
  };
  visitSymbols(sourceFile, '');

  // ---- refs and routes ----------------------------------------------------------------------
  const addRef = (kind, name, line, targetPath) => {
    const entry = { kind, name, line };
    if (targetPath) entry.target_path = targetPath;
    result.refs.push(entry);
  };

  const targetForChain = (chain) => {
    const root = rootIdentifier(chain, ts);
    if (!root) return null;
    const specifier = bindings.get(root);
    if (!specifier) return null;
    return resolveSpecifier(specifier);
  };

  const jsxAttribute = (opening, wanted) => {
    for (const property of opening.attributes.properties) {
      if (ts.isJsxAttribute(property) && property.name && property.name.text === wanted) return property;
    }
    return null;
  };

  const attributeString = (attribute) => {
    const initializer = attribute && attribute.initializer;
    if (!initializer) return null;
    if (ts.isStringLiteral(initializer)) return initializer.text;
    if (ts.isJsxExpression(initializer) && initializer.expression) return staticString(initializer.expression, ts);
    return null;
  };

  const elementComponentName = (attribute) => {
    const initializer = attribute && attribute.initializer;
    if (!initializer || !ts.isJsxExpression(initializer) || !initializer.expression) return null;
    let expression = initializer.expression;
    while (ts.isParenthesizedExpression(expression)) expression = expression.expression;
    if (ts.isJsxElement(expression)) return expression.openingElement.tagName.getText(sourceFile);
    if (ts.isJsxSelfClosingElement(expression)) return expression.tagName.getText(sourceFile);
    if (ts.isJsxFragment(expression)) return 'Fragment';
    return null;
  };

  const visitRefs = (node) => {
    if (ts.isImportDeclaration(node)) {
      const specifier = staticString(node.moduleSpecifier, ts);
      if (specifier) addRef('import', specifier, lineOf(sourceFile, node.getStart(sourceFile)), resolveSpecifier(specifier));
    } else if (ts.isExportDeclaration(node) && node.moduleSpecifier) {
      const specifier = staticString(node.moduleSpecifier, ts);
      if (specifier) addRef('import', specifier, lineOf(sourceFile, node.getStart(sourceFile)), resolveSpecifier(specifier));
    } else if (ts.isImportEqualsDeclaration(node)) {
      const reference = node.moduleReference;
      if (ts.isExternalModuleReference(reference)) {
        const specifier = staticString(reference.expression, ts);
        if (specifier) {
          addRef('import', specifier, lineOf(sourceFile, node.getStart(sourceFile)), resolveSpecifier(specifier));
        }
      }
    } else if (ts.isCallExpression(node)) {
      const line = lineOf(sourceFile, node.getStart(sourceFile));
      if (node.expression.kind === ts.SyntaxKind.ImportKeyword) {
        const specifier = staticString(node.arguments[0], ts);
        if (specifier) addRef('import', specifier, line, resolveSpecifier(specifier));
      } else if (ts.isIdentifier(node.expression) && node.expression.text === 'require') {
        const specifier = staticString(node.arguments[0], ts);
        if (specifier) addRef('import', specifier, line, resolveSpecifier(specifier));
      } else {
        const chain = calleeText(node.expression, ts);
        addRef('call', chain === null ? '<dynamic>' : chain, line, targetForChain(chain));
      }
    } else if (ts.isNewExpression(node)) {
      const chain = calleeText(node.expression, ts);
      addRef('call', chain === null ? '<dynamic>' : chain, lineOf(sourceFile, node.getStart(sourceFile)), targetForChain(chain));
    } else if (ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node)) {
      const opening = ts.isJsxElement(node) ? node.openingElement : node;
      const tagName = opening.tagName.getText(sourceFile);
      const baseTag = tagName.split('.').pop();
      if (baseTag === 'Route') {
        const routePath = attributeString(jsxAttribute(opening, 'path'));
        if (routePath !== null) {
          const component = elementComponentName(jsxAttribute(opening, 'element'));
          result.routes.push({
            method: null,
            path: routePath,
            line: lineOf(sourceFile, node.getStart(sourceFile)),
            name: component || 'Route',
          });
        }
      }
      // Component usage is a reference to the component's module, exactly like a call.
      const isNative = /^[a-z]/.test(baseTag) || baseTag.includes('-');
      if (!isNative) addRef('call', tagName, lineOf(sourceFile, opening.getStart(sourceFile)), targetForChain(tagName));
    }
    ts.forEachChild(node, visitRefs);
  };
  visitRefs(sourceFile);

  return result;
}

// --------------------------------------------------------------------------------------------
// Entry point
// --------------------------------------------------------------------------------------------

function main() {
  let raw;
  try {
    raw = readFileSync(0, 'utf8');
  } catch (error) {
    fail(`cannot read stdin: ${(error && error.code) || 'unknown'}`, 2);
  }
  if (!raw || raw.trim() === '') fail(`empty stdin; ${USAGE}`, 2);

  let request;
  try {
    request = JSON.parse(raw);
  } catch (error) {
    fail(`invalid JSON on stdin (${error.message}); ${USAGE}`, 2);
  }
  if (!request || typeof request !== 'object' || Array.isArray(request)) fail(`request must be an object; ${USAGE}`, 2);

  const rootInput = request.root;
  if (typeof rootInput !== 'string' || rootInput === '') fail(`request.root must be a non-empty string; ${USAGE}`, 2);
  const rootAbs = posix.resolve(rootInput.split('\\').join('/'));
  try {
    if (!statSync(rootAbs).isDirectory()) fail(`request.root is not a directory: ${rootInput}`, 2);
  } catch {
    fail(`request.root does not exist: ${rootInput}`, 2);
  }

  const pathsInput = request.paths;
  if (!Array.isArray(pathsInput)) fail(`request.paths must be an array of strings; ${USAGE}`, 2);

  const ts = loadTypescript();

  const seen = new Set();
  const files = [];
  for (const entry of pathsInput) {
    if (typeof entry !== 'string') {
      files.push({ path: String(entry), symbols: [], refs: [], routes: [], errors: ['invalid-path: not a string'] });
      continue;
    }
    let relPath;
    try {
      relPath = normalizeRelative(rootAbs, entry);
    } catch (error) {
      files.push({ path: String(entry), symbols: [], refs: [], routes: [], errors: [`${error.message}: ${entry}`] });
      continue;
    }
    if (seen.has(relPath)) continue;
    seen.add(relPath);
    files.push(indexFile(ts, rootAbs, relPath));
  }

  process.stdout.write(JSON.stringify({ files }) + '\n');
}

main();
