#!/usr/bin/env node
// Lädt den Demo-Build (dist-demo/) auf den Demo-Server und registriert ihn in der Übersicht.
//
// Aufruf:  node scripts/deploy-demo.mjs [build-ordner] [--force]
// Token:   Umgebungsvariable DEMO_UPLOAD_TOKEN oder Datei ~/.config/demo-library/token
// Server:  Umgebungsvariable DEMO_SERVER_URL, sonst der unten eingetragene Standard
//
// Metadaten kommen aus demo.json im Projekt-Root (wird in den Build kopiert).

import { spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import path from 'node:path';

const SERVER = (process.env.DEMO_SERVER_URL || 'https://workshop.zentek.dev').replace(/\/+$/, '');
const args = process.argv.slice(2);
const force = args.includes('--force');
const distDir = path.resolve(args.find((a) => !a.startsWith('--')) || 'dist-demo');
const metaFile = path.resolve('demo.json');

function fail(message, code = 1) {
  console.error(`\n✖ ${message}\n`);
  process.exit(code);
}

// --- Token -------------------------------------------------------------------
let token = process.env.DEMO_UPLOAD_TOKEN?.trim();
const tokenFile = path.join(homedir(), '.config', 'demo-library', 'token');
if (!token && existsSync(tokenFile)) token = readFileSync(tokenFile, 'utf8').trim();
if (!token) {
  if (process.env.CI) {
    console.log('Kein DEMO_UPLOAD_TOKEN gesetzt – Deploy wird übersprungen.');
    process.exit(0);
  }
  fail(`Kein Upload-Token gefunden. Erwartet in DEMO_UPLOAD_TOKEN oder ${tokenFile}.`);
}

// --- Build & Metadaten prüfen ---------------------------------------------------
if (!existsSync(path.join(distDir, 'index.html'))) {
  fail(`${path.relative(process.cwd(), distDir) || distDir}/index.html fehlt. Erst "npm run build:demo" ausführen.`);
}
if (!existsSync(metaFile)) fail('demo.json im Projekt-Root fehlt.');

let meta;
try {
  meta = JSON.parse(readFileSync(metaFile, 'utf8'));
} catch {
  fail('demo.json ist kein gültiges JSON.');
}
const slug = String(meta.slug || '').trim();
if (!/^[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?$/.test(slug)) {
  fail('demo.json braucht einen "slug" aus a–z, 0–9 und Bindestrichen (z. B. "angebotsrechner").');
}
if (!meta.owner) fail('demo.json braucht "owner" (Name der verantwortlichen Person).');

copyFileSync(metaFile, path.join(distDir, 'demo.json'));

// --- Packen ------------------------------------------------------------------------
// Relativer Archivname + cwd, damit Laufwerksbuchstaben unter Windows tar nicht verwirren.
const work = mkdtempSync(path.join(tmpdir(), 'demo-deploy-'));
const archiveName = 'demo.tgz';
const packed = spawnSync('tar', ['-czf', archiveName, '-C', distDir, '.'], { cwd: work, stdio: 'inherit' });
if (packed.error || packed.status !== 0) {
  rmSync(work, { recursive: true, force: true });
  fail(`Packen fehlgeschlagen${packed.error ? `: ${packed.error.message}` : ''}. Ist "tar" installiert?`);
}
const archive = path.join(work, archiveName);
const sizeMb = (statSync(archive).size / 1024 / 1024).toFixed(1);

// --- Hochladen ---------------------------------------------------------------------
const url = `${SERVER}/api/demos/${slug}${force ? '?force=true' : ''}`;
console.log(`→ Lade ${slug} (${sizeMb} MB) nach ${SERVER} …`);

let res;
try {
  res = await fetch(url, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/gzip' },
    body: readFileSync(archive),
  });
} catch (err) {
  fail(`Server nicht erreichbar (${SERVER}): ${err.cause?.message || err.message}`);
} finally {
  rmSync(work, { recursive: true, force: true });
}

let body = {};
try {
  body = await res.json();
} catch {
  /* keine JSON-Antwort */
}

if (res.status === 409) fail(body.error || 'Slug bereits vergeben.', 3);
if (!res.ok) fail(`Upload fehlgeschlagen (HTTP ${res.status}): ${body.error || res.statusText}`);

console.log(`✔ ${body.created ? 'Neu registriert' : 'Aktualisiert'}: ${body.demo.url}`);
console.log(`  Übersicht: ${SERVER}/`);
