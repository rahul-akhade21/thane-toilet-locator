// Cloudflare Pages Function: forwards every /api/... request to the Python API on Render,
// so the app and the API share one address (no CORS, and phone GPS works over HTTPS).
// Set API_ORIGIN in Pages → Settings → Variables and Secrets, e.g. https://thane-toilets-api.onrender.com
// (Netlify does the same job with the redirect in netlify.toml.)
const DEFAULT_API_ORIGIN = "https://thane-toilets-api.onrender.com";

export async function onRequest({ request, env }) {
  const origin = (env.API_ORIGIN || DEFAULT_API_ORIGIN).replace(/\/$/, "");
  const url = new URL(request.url);
  const target = origin + url.pathname + url.search;

  const headers = new Headers(request.headers);
  headers.delete("host");
  // Pass the visitor's real IP so the API's spam limits work per person, not per Cloudflare.
  const ip = request.headers.get("CF-Connecting-IP");
  if (ip) headers.set("X-Forwarded-For", ip);

  const init = { method: request.method, headers, redirect: "manual" };
  if (!["GET", "HEAD"].includes(request.method)) init.body = await request.arrayBuffer();

  try {
    const res = await fetch(target, init);
    const out = new Response(res.body, res);
    out.headers.set("Cache-Control", "no-store");
    return out;
  } catch (err) {
    return new Response(JSON.stringify({ detail: "The toilet data server is waking up. Please try again in a minute." }),
      { status: 502, headers: { "Content-Type": "application/json" } });
  }
}
