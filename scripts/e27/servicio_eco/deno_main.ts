// E27 · Alternativa en Deno Deploy (plan gratuito) del mismo servicio eco. Misma interfaz: GET /<CLAVE>/ip.
// La IP la da el propio Deno (info.remoteAddr). Variable de entorno ECO_CLAVE (24+ caracteres).
const CLAVE = Deno.env.get("ECO_CLAVE") ?? "";

function respuesta(status: number, cuerpo: unknown, ip?: string): Response {
  const h: Record<string, string> = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" };
  if (ip) h["x-cauce-observed-ip"] = ip;
  return new Response(cuerpo === null ? null : JSON.stringify(cuerpo), { status, headers: h });
}

Deno.serve((req, info) => {
  if (CLAVE.length < 24) return respuesta(503, { error: "servicio_sin_configurar" });
  const p = new URL(req.url).pathname.split("/").filter(Boolean);
  if (p.length !== 2 || p[1] !== "ip" || p[0] !== CLAVE) return respuesta(404, { error: "no_existe" });
  if (req.method !== "GET" && req.method !== "HEAD") return respuesta(405, { error: "solo_lectura" });
  const ip = (info.remoteAddr as Deno.NetAddr).hostname;
  return respuesta(200, req.method === "HEAD" ? null : { schema: "cauce.eco/1", ip, ts: new Date().toISOString() }, ip);
});
