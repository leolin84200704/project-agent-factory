#!/usr/bin/env node
// Synthesize per-machine dummy env (`~/.config/nest-di-smoke/<repo>.env`) from key names + value shapes (never copies secrets/hosts).
'use strict';
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const args = process.argv.slice(2);
const force = args.includes('--force');
const printOnly = args.includes('--print');
const repoRoot = path.resolve(args.find((a) => !a.startsWith('--')) || process.cwd());

const die = (m) => { console.error(`x [di-smoke-init] ${m}`); process.exit(1); };
if (!fs.existsSync(repoRoot)) die(`no such directory: ${repoRoot}`);

let repoName;
try {
  const origin = execFileSync('git', ['-C', repoRoot, 'remote', 'get-url', 'origin'], { encoding: 'utf8' }).trim();
  repoName = path.basename(origin.replace(/\.git$/, ''));
} catch (_) { repoName = path.basename(repoRoot); }

const outDir = process.env.DI_SMOKE_ENV_DIR
  || path.join(process.env.XDG_CONFIG_HOME || path.join(process.env.HOME || '/tmp', '.config'), 'nest-di-smoke');
const outFile = path.join(outDir, `${repoName}.env`);

const sources = ['.env', '.env.example', '.env.sample', '.env.local']
  .map((f) => path.join(repoRoot, f)).filter((f) => fs.existsSync(f));
if (!sources.length) {
  die(`no .env / .env.example in ${repoRoot} to take key names from.\n`
    + `  Run the smoke once and use the keys it reports, then write ${outFile} by hand.\n`
    + `  (An empty file would mark the repo provisioned and make the strict verdict final.)`);
}

const secretish = (k) => /SECRET|TOKEN|KEY|PASS|PWD|CREDENTIAL|SIGN|CONNECTION_STRING|AUTH|SALT|CERT|PRIVATE|USER|LOGIN|ACCOUNT/i.test(k);
const counts = { kept: 0, shaped: 0, replaced: 0, empty: 0 };

function synth(key, raw) {
  const val = String(raw).trim();
  if (val === '') { counts.empty++; return ''; }
  if (val.includes(',')) return val.split(',').map((v) => synth(key, v)).join(',');
  if (/^(true|false)$/i.test(val) || /^-?\d+(\.\d+)?$/.test(val)) { counts.kept++; return val; }
  const url = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/(.*)$/.exec(val);
  if (url) {
    const port = (/:(\d+)(?:[/?#]|$)/.exec(url[2]) || [])[1];
    counts.shaped++;
    return `${url[1]}://di:smoke@127.0.0.1:${port || 1}/di_smoke`;
  }
  const hostPort = /^([A-Za-z0-9_.-]+):(\d+)$/.exec(val);
  if (hostPort) { counts.shaped++; return `127.0.0.1:${hostPort[2]}`; }
  // Treat bare IPs and dotted hostnames (excluding version strings) as internal hosts.
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(val)) { counts.shaped++; return '127.0.0.1'; }
  if (/^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$/.test(val) && !/^\d+(\.\d+)+$/.test(val)) { counts.shaped++; return '127.0.0.1'; }
  if (!secretish(key) && /^[A-Za-z][A-Za-z0-9_]{0,15}$/.test(val)) { counts.kept++; return val; }
  counts.replaced++;
  return 'di-smoke';
}

const seen = Object.create(null);
const lines = [];
for (const src of sources) {
  for (const raw of fs.readFileSync(src, 'utf8').split(/\r?\n/)) {
    const line = raw.replace(/^\s+/, '').replace(/^export\s+/, '');
    if (!line || line.startsWith('#')) continue;
    const eq = line.indexOf('=');
    if (eq < 1) continue;
    const key = line.slice(0, eq).trim();
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key) || seen[key]) continue;
    if (/^DI_SMOKE_/.test(key)) continue;
    let val = line.slice(eq + 1).trim();
    const q = /^(['"])([\s\S]*?)\1/.exec(val);
    val = q ? q[2] : val.replace(/\s+#.*$/, '').trim();
    seen[key] = 1;
    lines.push(`${key}=${synth(key, val)}`);
  }
}
if (!lines.length) die(`found no usable keys in: ${sources.join(', ')}`);

const header = [
  '# Nest DI smoke — synthetic environment for this repo on this machine.',
  `# Generated ${new Date().toISOString().slice(0, 10)} from key names in: ${sources.map((s) => path.basename(s)).join(', ')}`,
  '#',
  '# Values are SYNTHETIC. No value was copied from the source file: every host is',
  '# loopback, every credential is a placeholder. Safe to keep, useless to steal.',
  '# Never copy this file into a repo, and never replace a value here with a real',
  '# one — the whole point is that the gate boots against nothing.',
  '#',
  '# Regenerate after the repo gains config keys:',
  '#   node <factory>/framework/githooks/lib/nest-di-smoke-init.js <repo> --force',
  '',
].join('\n');
const body = `${header}${lines.join('\n')}\n`;

if (printOnly) { process.stdout.write(body); process.exit(0); }
if (fs.existsSync(outFile) && !force) die(`${outFile} already exists — pass --force to regenerate.`);
fs.mkdirSync(outDir, { recursive: true });
fs.writeFileSync(outFile, body, { mode: 0o600 });
console.log(`[di-smoke-init] wrote ${outFile}`);
console.log(`  repo: ${repoName}   keys: ${lines.length}   sources: ${sources.map((s) => path.basename(s)).join(', ')}`);
console.log(`  values: ${counts.kept} kept (numbers/flags/switches), ${counts.shaped} shape-preserved (scheme+port, host -> 127.0.0.1), ${counts.replaced} replaced with a placeholder, ${counts.empty} empty`);
console.log('  this repo is now provisioned: the contained smoke verdict is final for it.');
