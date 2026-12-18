// Cloudflare Worker (Workers & Pages → Worker with static assets).
// Serves the app from web/ and forwards /api/... to the Python API on Render,
// so the app and its data share one HTTPS address.
// API_ORIGIN comes from "vars" in wrangler.jsonc (change it there, not in the dashboard).
const DEFAULT_API_ORIGIN = "https://thane-toilets-api.onrender.com";

async function proxyToApi(request, env) {
  const origin = (env.API_ORIGIN || DEFAULT_API_ORIGIN).replace(/\/$/, "");
  const url = new URL(request.url);
  const headers = new Headers(request.headers);
  headers.delete("host");
  const ip = request.headers.get("CF-Connecting-IP");
  if (ip) headers.set("X-Forwarded-For", ip); // real visitor IP for the API's spam limits
  const init = { method: request.method, headers, redirect: "manual" };
  if (!["GET", "HEAD"].includes(request.method)) init.body = await request.arrayBuffer();
  try {
    const res = await fetch(origin + url.pathname + url.search, init);
    const out = new Response(res.body, res);
    out.headers.set("Cache-Control", "no-store");
    return out;
  } catch {
    return new Response(JSON.stringify({ detail: "The toilet data server is waking up. Please try again in a minute." }),
      { status: 502, headers: { "Content-Type": "application/json" } });
  }
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === "/api" || pathname.startsWith("/api/")) return proxyToApi(request, env);
    return env.ASSETS.fetch(request); // index.html, app.js, icons... from web/
  },
};
