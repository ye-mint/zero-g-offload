import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const here = dirname(fileURLToPath(import.meta.url));
const entry = resolve(here, 'src/main.ts');
const templatePath = resolve(here, 'template.html');
const outPath = resolve(here, 'dist/dashboard.html');

const result = await esbuild.build({
  entryPoints: [entry],
  bundle: true,
  minify: true,
  format: 'iife',
  target: ['es2020'],
  write: false,
});

const jsCode = result.outputFiles[0].text;
const template = readFileSync(templatePath, 'utf-8');
const finalHtml = template.replace(
  '<!-- INLINE_SCRIPT -->',
  () => `<script>\n${jsCode}\n</script>`,
);

mkdirSync(dirname(outPath), { recursive: true });
writeFileSync(outPath, finalHtml, 'utf-8');
console.log(`Built ${outPath} (${Buffer.byteLength(finalHtml, 'utf-8')} bytes)`);
