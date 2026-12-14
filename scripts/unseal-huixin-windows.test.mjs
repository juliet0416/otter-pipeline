import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';

test('encrypted draft transport accepts nested artifacts and rejects the wrong run', (t) => {
  const cwd = mkdtempSync(join(tmpdir(), 'huixin-transport-'));
  t.after(() => rmSync(cwd, { recursive: true, force: true }));
  const env = {
    ...process.env,
    HUIXIN_SOURCE_SHA: 'a'.repeat(40),
    HUIXIN_VERSION: '1.0.5',
    INSTALLER: 'installer.exe',
    GITHUB_RUN_ID: '123',
    RELEASE_ID: '456',
    SIGNED_SHA: createHash('sha256').update('signed payload').digest('hex'),
  };
  const transport = 'scripts/huixin-windows-transport.mjs';
  mkdirSync(join(cwd, 'scripts'));
  mkdirSync(join(cwd, 'sealed', 'artifact'), { recursive: true });
  for (const name of ['huixin-windows-transport.mjs', 'unseal-huixin-windows.mjs']) {
    copyFileSync(new URL(name, import.meta.url), join(cwd, 'scripts', name));
  }
  writeFileSync(join(cwd, 'input'), 'signed payload');
  execFileSync(process.execPath, [transport, 'encrypt', 'input', 'sealed/artifact/huixin-sealed-123-1.bin', 'key'], { cwd });
  const release = {
    draft: true, tag_name: 'huixin-production-windows-v1.0.5-123-1', target_commitish: env.HUIXIN_SOURCE_SHA,
    body: JSON.stringify({
      commit: env.HUIXIN_SOURCE_SHA, sha256: env.SIGNED_SHA,
      key: readFileSync(join(cwd, 'key'), 'utf8'), run: '123',
    }),
  };
  writeFileSync(join(cwd, 'draft.json'), JSON.stringify(release));
  writeFileSync(join(cwd, 'mock.cjs'), [
    "const cp = require('node:child_process');",
    "const original = cp.execFileSync;",
    "cp.execFileSync = (exe, args, opts) => exe !== 'gh' ? original(exe, args, opts) :",
    "  JSON.stringify(args[1].includes('/releases/') ? require('./draft.json') : {visibility:'private'});",
    "require('node:module').syncBuiltinESMExports();",
  ].join('\n'));
  const unseal = () => execFileSync(process.execPath, [
    '--require', './mock.cjs', 'scripts/unseal-huixin-windows.mjs',
  ], { cwd, env, stdio: 'pipe' });
  unseal();
  assert.equal(readFileSync(join(cwd, 'signed', env.INSTALLER), 'utf8'), 'signed payload');
  env.GITHUB_RUN_ID = '999';
  assert.throws(unseal, /Unexpected build tag/);
});
