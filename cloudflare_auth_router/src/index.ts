export interface Env {
  REPLICA_ORIGIN: string;
  BETSY_AUTH_ROUTER_SECRET: string;
}

const encoder = new TextEncoder();

async function signClientIp(secret: string, clientIp: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const sigBuf = await crypto.subtle.sign("HMAC", key, encoder.encode(clientIp));
  return Array.from(new Uint8Array(sigBuf), (b) => b.toString(16).padStart(2, "0")).join("");
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const incomingUrl = new URL(request.url);
    const replicaBase = new URL(env.REPLICA_ORIGIN || "https://replica.gpt-bet.com");
    const replicaUrl = new URL(incomingUrl.pathname + incomingUrl.search, replicaBase);

    const headers = new Headers(request.headers);
    headers.set("X-Forwarded-Host", incomingUrl.host);
    headers.set("X-Forwarded-Proto", incomingUrl.protocol.replace(":", "") || "https");

    const clientIp = (request.headers.get("CF-Connecting-IP") || "").trim();
    if (clientIp && env.BETSY_AUTH_ROUTER_SECRET) {
      const sig = await signClientIp(env.BETSY_AUTH_ROUTER_SECRET, clientIp);
      headers.set("X-Betsy-Origin-IP", clientIp);
      headers.set("X-Betsy-Origin-Sig", sig);
    }

    const method = request.method.toUpperCase();
    const hasBody = method !== "GET" && method !== "HEAD";

    try {
      const replicaResp = await fetch(replicaUrl.toString(), {
        method,
        headers,
        body: hasBody ? request.body : undefined,
        redirect: "manual",
      });

      // Only fail back to Mac Studio on safe GET/HEAD if Modal replica tunnel is down (502/503/504/530).
      // Never spill POST auth/reset floods onto Mac Studio.
      if (!hasBody && [502, 503, 504, 530].includes(replicaResp.status)) {
        console.warn(
          JSON.stringify({
            event: "auth_router_studio_fallback",
            path: incomingUrl.pathname,
            method,
            replica_status: replicaResp.status,
          }),
        );
        const fallbackResp = await fetch(request, { redirect: "manual" });
        const outHeaders = new Headers(fallbackResp.headers);
        outHeaders.set("X-Betsy-Routed-Via", "studio-fallback");
        return new Response(fallbackResp.body, {
          status: fallbackResp.status,
          statusText: fallbackResp.statusText,
          headers: outHeaders,
        });
      }

      console.log(
        JSON.stringify({
          event: "auth_routed_to_replica",
          path: incomingUrl.pathname,
          method,
          status: replicaResp.status,
        }),
      );

      const outHeaders = new Headers(replicaResp.headers);
      outHeaders.set("X-Betsy-Routed-Via", "modal-replica");
      return new Response(replicaResp.body, {
        status: replicaResp.status,
        statusText: replicaResp.statusText,
        headers: outHeaders,
      });
    } catch (err) {
      console.error(
        JSON.stringify({
          event: "auth_router_replica_error",
          path: incomingUrl.pathname,
          method,
          error: err instanceof Error ? err.message : String(err),
        }),
      );
      if (!hasBody) {
        const fallbackResp = await fetch(request, { redirect: "manual" });
        const outHeaders = new Headers(fallbackResp.headers);
        outHeaders.set("X-Betsy-Routed-Via", "studio-fallback");
        return new Response(fallbackResp.body, {
          status: fallbackResp.status,
          statusText: fallbackResp.statusText,
          headers: outHeaders,
        });
      }
      return new Response("Authentication replica temporarily unavailable.", {
        status: 503,
        headers: {
          "Content-Type": "text/plain; charset=utf-8",
          "Retry-After": "15",
          "X-Betsy-Routed-Via": "modal-replica-error",
        },
      });
    }
  },
};
