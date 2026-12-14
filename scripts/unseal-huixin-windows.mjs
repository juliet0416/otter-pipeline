import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdir, mkdtemp, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';

const {
  SOURCE_REPO, RELEASE_ID, GITHUB_RUN_ID, HUIXIN_SOURCE_SHA, HUIXIN_VERSION, INSTALLER, SIGNED_SHA,
} = process.env;

const readApi = (path) => JSON.parse(execFileSync('gh', ['api', 'repos/' + SOURCE_REPO + path], {
  encoding: 'utf8',
}));

assert.equal(readApi('').visibility, 'private');
const release = readApi('/releases/' + RELEASE_ID);
assert(release.draft && release.target_commitish === HUIXIN_SOURCE_SHA, 'Unexpected release source');
const prefix = 'huixin-production-windows-v' + HUIXIN_VERSION + '-' + GITHUB_RUN_ID + '-';
assert(release.tag_name.startsWith(prefix), 'Unexpected build tag');
// Do not let JSON syntax errors print excerpts of the transport key.
let metadata;
try {
  metadata = JSON.parse(release.body);
} catch {
  throw new Error('Missing or malformed signing metadata');
}
assert(metadata.run === GITHUB_RUN_ID && metadata.commit === HUIXIN_SOURCE_SHA
  && metadata.sha256 === SIGNED_SHA && /^[a-f0-9]{64}$/.test(metadata.key), 'Invalid signing metadata');

// download-artifact may wrap a single artifact in its own directory.
const files = await readdir('sealed', { recursive: true });
const envelopes = files.filter((name) => /^huixin-sealed-\d+-\d+\.bin$/.test(basename(name))
  && basename(name).startsWith('huixin-sealed-' + GITHUB_RUN_ID + '-'));
assert.equal(envelopes.length, 1, 'Expected one encrypted installer for this run');
await mkdir('signed', { recursive: true });
const file = join('signed', INSTALLER);
const scratch = await mkdtemp(join(tmpdir(), 'huixin-key-'));
try {
  const key = join(scratch, 'transport.key');
  await writeFile(key, metadata.key, { mode: 0o600, flag: 'wx' });
  execFileSync(process.execPath, ['scripts/huixin-windows-transport.mjs', 'decrypt',
    join('sealed', envelopes[0]), file, key], { stdio: 'inherit' });
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(file)) digest.update(chunk);
  assert.equal(digest.digest('hex'), SIGNED_SHA, 'Signed installer checksum mismatch');
} finally {
  await rm(scratch, { recursive: true, force: true });
}
