// Runs an Angular CLI build and exits as soon as the build reports its result.
//
// On Node 26 (unsupported by Angular 21) `ng build` finishes the bundle and
// prints "Output location", but the process — kept alive by its esbuild
// service — never exits. This wrapper forwards the output, waits for the
// final line (success or error) and then ends the CLI it started.
//
// usage: node scripts/ng-run.mjs build demo --configuration development
import { spawn } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const ng = join(root, 'node_modules', '@angular', 'cli', 'bin', 'ng.js');
const child = spawn(process.execPath, [ng, ...process.argv.slice(2)], {
  cwd: root,
  env: { ...process.env, NG_CLI_ANALYTICS: 'false', FORCE_COLOR: '0' },
  stdio: ['ignore', 'pipe', 'pipe'],
});

// Build: "Output location" / ng-packagr "Build at". Test: vitest's final "Duration" line.
const DONE = /Output location:|Build at: .* - Time: |^\s*Duration\s/m;
const FAILED =
  /Application bundle generation failed|Build failed|✖ |\[ERROR\]|error TS\d+|error NG\d+|Tests\s+\d+ failed|Test Files\s+\d+ failed|\d+ failed \|/;
let failed = false;
let finishTimer = null;

function finish(code) {
  if (finishTimer) return;
  // Give the CLI a moment to flush the remaining lines (asset copy, etc.).
  finishTimer = setTimeout(() => {
    child.kill();
    process.exit(code);
  }, 1500);
}

function onData(stream) {
  return (buf) => {
    const raw = buf.toString();
    stream.write(raw);
    // eslint-disable-next-line no-control-regex
    const text = raw.replace(/\x1b\[[0-9;]*m/g, '');
    if (FAILED.test(text)) failed = true;
    if (DONE.test(text)) finish(failed ? 1 : 0);
  };
}

child.stdout.on('data', onData(process.stdout));
child.stderr.on('data', onData(process.stderr));
child.on('exit', (code) => {
  if (!finishTimer) process.exit(code ?? (failed ? 1 : 0));
});
