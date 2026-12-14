import { createServer } from "node:http";
import { readFile } from "node:fs/promises";
import { extname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webDirectory = join(fileURLToPath(new URL(".", import.meta.url)), "src", "expense_splitter", "web");
const files = {
  "/": "index.html",
  "/assets/styles.css": "styles.css",
  "/assets/app.js": "app.js",
};
const mimeTypes = { ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8" };
const port = Number(process.env.PREVIEW_PORT || 8000);

const server = createServer(async (request, response) => {
  const pathname = new URL(request.url, `http://${request.headers.host}`).pathname;
  const file = files[pathname];
  if (!file) {
    response.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
    response.end("Not found");
    return;
  }
  try {
    const body = await readFile(join(webDirectory, file));
    response.writeHead(200, { "content-type": mimeTypes[extname(file)] || "application/octet-stream", "cache-control": "no-store" });
    response.end(body);
  } catch {
    response.writeHead(500, { "content-type": "text/plain; charset=utf-8" });
    response.end("Could not load preview files");
  }
});

server.listen(port, "127.0.0.1", () => {
  console.log(`Budget Splitter preview: http://127.0.0.1:${port}/?demo=1`);
  console.log("Sample data only; preview mode is read-only.");
});
