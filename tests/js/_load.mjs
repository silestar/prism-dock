// Load classic browser scripts from ui/ into an isolated node:vm context (no DOM).
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const UI_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'ui');

export function loadUi(files, extraGlobals = {}) {
  const ctx = vm.createContext({ console, ...extraGlobals });
  for (const f of files) {
    vm.runInContext(readFileSync(path.join(UI_DIR, f), 'utf8'), ctx, { filename: f });
  }
  return ctx;
}

let failures = 0;
export async function test(name, fn) {
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (err) {
    failures += 1;
    console.log(`not ok - ${name}\n  ${err && err.stack ? err.stack : err}`);
  }
}

export function done() {
  if (failures) {
    console.log(`${failures} failing`);
    process.exit(1);
  }
}
