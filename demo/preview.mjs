// Serves dist-demo/ under the demo's base path, as the demo library's server does:
// an unknown path below the base answers with the base's index.html.
//   node demo/preview.mjs [--port 4173]
import { createServer } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { extname, join, normalize, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const dist = join(root, "dist-demo");
const { slug } = JSON.parse(await readFile(join(root, "demo.json"), "utf8"));
const base = `/${slug}/`;
const portArg = process.argv.indexOf("--port");
const port = portArg > 0 ? Number(process.argv[portArg + 1]) : 4173;
const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".ico": "image/svg+xml",
  ".woff2": "font/woff2",
  ".txt": "text/plain; charset=utf-8",
};

async function file(path) {
  try {
    const info = await stat(path);
    if (info.isDirectory()) return file(join(path, "index.html"));
    return path;
  } catch {
    return null;
  }
}

createServer(async (req, res) => {
  const url = new URL(req.url, "http://localhost");
  const path = decodeURIComponent(url.pathname);
  if (!path.startsWith(base)) {
    res.writeHead(302, { Location: base }).end();
    return;
  }
  const wanted = normalize(join(dist, path.slice(base.length)));
  const found = wanted.startsWith(dist) ? await file(wanted) : null;
  const served = found ?? join(dist, "index.html");
  res.writeHead(200, { "Content-Type": TYPES[extname(served)] ?? "application/octet-stream" });
  res.end(await readFile(served));
}).listen(port, "127.0.0.1", () => {
  console.log(`Demo: http://127.0.0.1:${port}${base}`);
});
