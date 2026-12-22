// Builds one self-contained HTML file (CSS and JS inlined) that you can send to someone and they can open directly.
// index.html on its own is blank: it loads styles.css, data.js and app.js from the same folder.
// Usage: node build-single.mjs  →  dist/岗位看板.html
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const read = file => readFileSync(join(here, file), "utf8");
let html = read("index.html");
const parts = [
  ['<link rel="stylesheet" href="./styles.css" />', "styles.css", code => `<style>\n${code}\n</style>`],
  ['<script src="./data.js"></script>', "data.js", code => `<script>\n${code}\n</script>`],
  ['<script src="./app.js"></script>', "app.js", code => `<script>\n${code}\n</script>`]
];

for (const [tag, file, wrap] of parts) {
  const code = read(file);
  if (/<\/(script|style)/i.test(code)) throw new Error(`${file} contains a closing </script> or </style>, which would break inlining`);
  if (!html.includes(tag)) throw new Error(`index.html no longer contains: ${tag}`);
  html = html.replace(tag, () => wrap(code)); // a function, so "$" in the code is never read as a replacement pattern
}

mkdirSync(join(here, "dist"), { recursive: true });
const out = join(here, "dist", "岗位看板.html");
writeFileSync(out, html);
console.log(`wrote ${out} (${Math.round(Buffer.byteLength(html) / 1024)} KB)`);
