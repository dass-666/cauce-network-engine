// E27 · Servicio eco PROPIO para las validaciones B y C (Cloudflare Workers, plan gratuito).
// Devuelve la IP pública con la que llegó la petición (la que ve internet), en la cabecera X-Cauce-Observed-Ip y en JSON.
// - Solo responde en /<CLAVE>/ip (la CLAVE es un secreto de 24+ caracteres configurado como variable ECO_CLAVE).
// - Solo GET/HEAD. Sin registros propios, sin almacenamiento, sin cookies, sin reenviar nada a otro sitio.
// - No es un proxy: no acepta destinos ni cuerpos. No toca nada de Cauce ni de terceros.
// Nota: «Workers» aquí es el producto de Cloudflare; no tiene relación con el componente Workers de Diego.

function respuesta(status, cuerpo, ip) {
  const h = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" };
  if (ip) h["x-cauce-observed-ip"] = ip;
  return new Response(cuerpo === null ? null : JSON.stringify(cuerpo), { status, headers: h });
}

function igualConstante(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

export function atender(request, env) {
  const clave = (env && env.ECO_CLAVE) || "";
  if (clave.length < 24) return respuesta(503, { error: "servicio_sin_configurar" });
  const url = new URL(request.url);
  const partes = url.pathname.split("/").filter(Boolean);
  if (partes.length !== 2 || partes[1] !== "ip" || !igualConstante(partes[0], clave)) return respuesta(404, { error: "no_existe" });
  if (request.method !== "GET" && request.method !== "HEAD") return respuesta(405, { error: "solo_lectura" });
  const ip = request.headers.get("cf-connecting-ip") || "";
  const cuerpo = { schema: "cauce.eco/1", ip, ts: new Date().toISOString() };
  return respuesta(200, request.method === "HEAD" ? null : cuerpo, ip);
}

export default { fetch: (request, env) => atender(request, env) };
