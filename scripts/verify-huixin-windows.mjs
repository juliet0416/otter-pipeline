import assert from 'node:assert/strict';
import { existsSync, readFileSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { normalize, resolve } from 'node:path';

const production = process.env.HUIXIN_WINDOWS_PRODUCTION === '1';
const product = production ? 'ottermind-huixin' : 'huixin_test_ottermind';
const dist = resolve('apps/desktop/dist');
const installer = resolve(dist, `${product}-${process.env.HUIXIN_VERSION}-setup.exe`);
assert(statSync(installer).size > 0);
const app = resolve(dist, 'win-unpacked');
function verifyX64Application(path) {
  const binary = readFileSync(path);
  assert(binary.length >= 64 && binary.readUInt16LE(0) === 0x5a4d, `Missing MZ header in ${path}`);
  const pe = binary.readUInt32LE(0x3c);
  assert(pe >= 64 && pe + 94 <= binary.length, `Invalid PE offset in ${path}`);
  assert.equal(binary.readUInt32LE(pe), 0x4550, `Missing PE header in ${path}`);
  assert.equal(binary.readUInt16LE(pe + 4), 0x8664, `Expected x64 executable in ${path}`);
  assert.equal(binary.readUInt16LE(pe + 24), 0x20b, `Expected PE32+ executable in ${path}`);
  assert.equal(binary.readUInt16LE(pe + 92), 2, `Expected GUI subsystem in ${path}`);
}
verifyX64Application(resolve(app, product + '.exe'));
verifyX64Application(resolve(app, 'resources/cloud-files/OtterDriveProvider.exe'));
const feedPath = resolve(app, 'resources/app-update.yml');

const require = createRequire(resolve('apps/desktop/package.json'));
const asar = require('@electron/asar');
const archive = resolve(app, 'resources/app.asar');
const pkg = JSON.parse(asar.extractFile(archive, 'package.json'));
assert.equal(pkg.version, process.env.HUIXIN_VERSION);
const main = asar.extractFile(archive, normalize(pkg.main)).toString('utf8');
if (production) {
  assert.equal(pkg.name, product, 'Production package must have its own Windows install directory');
  const config = JSON.parse(readFileSync(resolve('apps/desktop/out/cloud-files-build/enterprise-builder.json'), 'utf8'));
  assert.equal(config.appId, 'com.ottermind.enterprise.huixin');
  assert.equal(config.win.executableName, product);
  const publisher = process.env.HUIXIN_WINDOWS_PUBLISHER;
  assert(publisher, 'Missing Windows publisher');
  const feed = {
    provider: 'generic',
    url: 'https://huixi-dowload.oss-cn-beijing.aliyuncs.com/electron/releases/latest',
    channel: 'latest',
    publisherName: [publisher],
  };
  assert.deepEqual(config.publish, feed);
  assert.equal(config.nsis.perMachine, false);
  assert.equal(config.nsis.allowElevation, false);
  const updaterRequire = createRequire(require.resolve('electron-updater'));
  const packaged = updaterRequire('js-yaml').load(readFileSync(feedPath, 'utf8'));
  for (const [key, value] of Object.entries(feed)) {
    assert.deepEqual(packaged[key], value, 'Unexpected packaged update setting: ' + key);
  }
  assert(main.includes('https://huixin.ottermind.cn'), 'Missing Huixin production server');
  assert(main.includes(config.appId), 'Missing production app ID');
  assert(main.includes(product), 'Missing production storage profile');
  assert(main.includes('windows-runtime'), 'Missing desktop bundled runtime selection');

  const sources = JSON.parse(readFileSync(resolve('apps/desktop/scripts/windows-runtime-sources.json'), 'utf8'));
  assert.deepEqual(Object.keys(sources).sort(), ['bun', 'git', 'node', 'python', 'uv']);
  for (const [tool, entry] of Object.entries(sources)) {
    assert(statSync(resolve(app, 'resources', 'windows-runtime', tool, entry.executable)).size > 0, `Missing packaged ${tool}`);
  }
  assert(existsSync(resolve(app, 'resources/windows-runtime/node/node_modules/npm/bin/npm-cli.js')), 'Missing packaged npm');
} else {
  assert(!existsSync(feedPath), 'Unexpected test auto-update feed');
  assert(main.includes('https://test.ottermind.cn'), 'Missing Huixin test server');
  assert(main.includes('com.ottermind.huixin.test'), 'Missing Huixin app ID');
  assert(main.includes('ottermind-huixin-test'), 'Missing Huixin protocol');
}
assert(main.includes('OtterDriveProvider.exe'), 'Missing Windows drive integration');
console.log('Verified Huixin x64 application, packaged channel and Cloud Files provider');
