// Local live board: serves this folder and /api/state on 127.0.0.1, reading the
// Diagrid values from an env file that stays on this machine.
//
//   node local.js /path/to/.env [port]
const http = require("http");
const fs = require("fs");
const path = require("path");
const { read } = require("./api/state.js");

const envFile = process.argv[2];
const port = Number(process.argv[3] || 8793);
const env = {};
if (envFile) {
  for (const line of fs.readFileSync(envFile, "utf8").split("\n")) {
    const m = line.match(/^([A-Z_]+)=(.*)$/);
    if (m) env[m[1]] = m[2].trim().replace(/^["']|["']$/g, "");
  }
}
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".json": "application/json", ".png": "image/png", ".jpg": "image/jpeg" };
let cache = null, cachedAt = 0, inflight = null, lastAsk = 0;
// One read at a time. A failed or slow read never replaces a good answer, so the
// board keeps showing the last state it saw on a bad network.
function refresh() {
  if (!inflight) {
    inflight = read(env).then((r) => {
      if (r.live || !cache || !cache.live) { cache = r; }
      if (r.live) cachedAt = Date.now();
    }).catch(() => {}).finally(() => { inflight = null; });
  }
  return inflight;
}
setInterval(() => { if (Date.now() - lastAsk < 20000 && Date.now() - cachedAt > 1500) refresh(); }, 500);

http.createServer(async (req, res) => {
  const url = req.url.split("?")[0];
  if (url === "/api/state") {
    lastAsk = Date.now();
    if (!cache) await refresh();
    res.writeHead(200, { "Content-Type": "application/json", "Cache-Control": "no-store" });
    return res.end(JSON.stringify(cache));
  }
  const file = path.join(__dirname, url === "/" ? "index.html" : path.normalize(url).replace(/^(\.\.[/\\])+/, ""));
  if (!file.startsWith(__dirname) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) { res.writeHead(404); return res.end("not found"); }
  res.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream" });
  fs.createReadStream(file).pipe(res);
}).listen(port, "127.0.0.1", () => console.log("board on http://127.0.0.1:" + port));
