const cookieName = "__Host-relay-demo";
const lifetime = 12 * 60 * 60;
const encoder = new TextEncoder();

async function signature(expiry, secret) {
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const value = await crypto.subtle.sign("HMAC", key, encoder.encode("relay-demo:" + expiry));
  return Array.from(new Uint8Array(value), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function hasSession(request, secret, matches) {
  const cookie = (request.headers.get("Cookie") || "").split(";").map((part) => part.trim())
    .find((part) => part.startsWith(cookieName + "="))?.slice(cookieName.length + 1);
  const [expiry, mac] = cookie?.split(".") || [];
  if (!expiry || !mac || !/^\d{10}$/.test(expiry) || Number(expiry) <= Math.floor(Date.now() / 1000)) return false;
  return matches(mac, await signature(expiry, secret));
}

export async function signIn(secret) {
  const expiry = Math.floor(Date.now() / 1000) + lifetime;
  const token = expiry + "." + await signature(expiry, secret);
  return new Response(null, { status: 303, headers: {
    Location: "/",
    "Set-Cookie": cookieName + "=" + token + "; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=" + lifetime,
  } });
}

export function loginPage(failed = false) {
  return new Response(`<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in · Relay Desk</title><link rel="stylesheet" href="/style.css"></head>
<body><header class="top"><div class="masthead"><span class="mark" aria-hidden="true">↳</span> Relay Desk</div></header>
<main class="sign-in"><h1>Open the demo</h1><p>Use the demo password from the submission.</p>
<form method="post" action="/login">
<label for="password">Demo password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
${failed ? '<p class="sign-in-error" role="alert">That password didn’t match. Try again.</p>' : ""}
<button class="primary" type="submit">Sign in</button>
</form></main></body></html>`, {
    status: failed ? 401 : 200,
    headers: { "Content-Type": "text/html; charset=utf-8" },
  });
}
