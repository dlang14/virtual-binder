// Builds the hosted site into web/dist from the local page's own files: index.html loses binder-data.js and the app
// scripts, and gets the sign-in loader (hosted.js), which fetches the user's page data and then loads the app scripts.
// Env (set by sst.config.ts): VB_REGION, VB_USER_POOL_CLIENT_ID, VB_DATA_BUCKET; VB_COGNITO_ENDPOINT only for local tests.
import { createHash } from "node:crypto";
import { copyFileSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const web = dirname(fileURLToPath(import.meta.url));
const root = dirname(web);
const out = join(web, "dist");
const env = process.env;
const region = env.VB_REGION || "us-east-1";
const clientId = env.VB_USER_POOL_CLIENT_ID || "";
const bucket = env.VB_DATA_BUCKET || "";
const cognito = env.VB_COGNITO_ENDPOINT || `https://cognito-idp.${region}.amazonaws.com/`;
if (!clientId) throw new Error("VB_USER_POOL_CLIENT_ID is not set (sst.config.ts reads it from SSM)");
if (!/^[a-z0-9.-]*$/.test(bucket)) throw new Error("VB_DATA_BUCKET is not a bucket name");

let html = readFileSync(join(root, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script src="([^"]+)"><\/script>\n?/g)].map((m) => m[1]).filter((s) => s !== "binder-data.js");
html = html.replace(/<script src="[^"]+"><\/script>\n?/g, "");
const inline = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => `'sha256-${createHash("sha256").update(m[1]).digest("base64")}'`);
const dataHosts = bucket ? [`https://${bucket}.s3.amazonaws.com`, `https://${bucket}.s3.${region}.amazonaws.com`] : [];
const csp = [
  "default-src 'self'",
  `script-src 'self' ${inline.join(" ")} ${dataHosts.join(" ")}`.trim(),
  "style-src 'self' 'unsafe-inline'",   // the app sets inline style attributes (progress bars, colours)
  "img-src 'self' https: data:",        // card images come from several card-database CDNs
  `connect-src 'self' ${new URL(cognito).origin} https://api.tcgdex.net https://api.frankfurter.app`,
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
].join("; ");
html = html
  .replace('<meta name="viewport" content="width=device-width, initial-scale=1">',
    '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n' +
    `<meta http-equiv="Content-Security-Policy" content="${csp}">\n<meta name="referrer" content="strict-origin-when-cross-origin">`)
  .replace('<link rel="stylesheet" href="ui.css">', '<link rel="stylesheet" href="ui.css">\n<link rel="stylesheet" href="hosted.css">')
  .replace("<html lang=\"en\">", '<html lang="en" class="vb-locked">')
  .replace("</body>", '<script src="config.js"></script>\n<script src="hosted.js"></script>\n</body>');
if (!html.includes("hosted.js") || !html.includes("hosted.css") || !html.includes("Content-Security-Policy")) throw new Error("index.html changed shape; update web/build.mjs");

rmSync(out, { recursive: true, force: true });
mkdirSync(out, { recursive: true });
for (const f of ["styles.css", "ui.css", ...scripts]) copyFileSync(join(root, f), join(out, f));
for (const f of ["hosted.js", "hosted.css", "trades.js"]) copyFileSync(join(web, f), join(out, f));
// Assets are served immutable under stable names, so every reference carries a content hash.
const v = (f) => `${f}?v=${createHash("sha256").update(readFileSync(join(out, f))).digest("hex").slice(0, 10)}`;
// trades.js (hosted only) loads after the app scripts; hosted.js has already added its tab and view.
const config = { region, clientId, cognitoEndpoint: cognito, scripts: [...scripts, "trades.js"].map(v) };
writeFileSync(join(out, "config.js"), `window.VB_CONFIG = ${JSON.stringify(config)};\n`);
html = html.replace(/(href|src)="([\w.-]+\.(?:css|js))"/g, (m, a, f) => `${a}="${v(f)}"`);
if (/(href|src)="[\w.-]+\.(css|js)"/.test(html)) throw new Error("an asset in index.html has no version");
writeFileSync(join(out, "index.html"), html);
console.log(`web/dist: ${scripts.length} app scripts, client ${clientId.slice(0, 4)}…`);
