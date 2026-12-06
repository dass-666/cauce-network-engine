// E27.1 · Servicio de SALUD propio y externo para las validaciones B y C (Cloudflare Workers, plan gratuito).
//
// Qué hace: responde a UNA sola ruta, GET/HEAD /v1/salud, si la petición trae una firma válida. Devuelve que está
// sano y la IP con la que llegó la petición (la que ve internet), en la cabecera X-Cauce-Observed-Ip y en el JSON.
//
// Qué NO hace (a propósito):
// - No es un proxy: no acepta destinos, ni cuerpos, ni parámetros (una URL con «?» se rechaza).
// - No guarda nada (sin KV, D1, R2 ni registros propios; no hay ningún console.*). No usa cookies ni CORS.
// - El secreto NUNCA viaja: el cliente envía «Authorization: CauceSalud t=<unix>,f=<HMAC-SHA256(secreto, mensaje)>»
//   con mensaje = "cauce.salud/1\n" + MÉTODO + "\n/v1/salud\n" + t. Una firma vale ±120 s. Aunque alguien leyera la
//   cabecera (un registro, una captura), no obtiene el secreto y la firma caduca en dos minutos.
// - Rotación: admite SALUD_SECRETO y, mientras se cambia, SALUD_SECRETO_ANTERIOR.
// E29 · CREDENCIAL INDIVIDUAL por domicilio (cabecera v2): «Authorization: CauceSalud id=<id>,t=<unix>,f=<HMAC>».
//   secreto_del_domicilio = HMAC-SHA256(SALUD_MAESTRO, "cauce.salud.cred/1\n" + id) en hexadecimal; el maestro nunca sale.
//   mensaje v2 = "cauce.salud/2\n" + id + "\n" + MÉTODO + "\n/v1/salud\n" + t. Revocar un domicilio = añadir su id a
//   SALUD_REVOCADOS (lista separada por comas, secreto de Cloudflare); los demás domicilios no cambian. Sin estado propio.
//   La cabecera v1 (sin id, SALUD_SECRETO) sigue valiendo solo para la continuidad local de la MSI.
// Nota: «Workers» aquí es el producto de Cloudflare; no tiene relación con el componente Workers de Diego.

export const RUTA = "/v1/salud";
export const VENTANA_S = 120;
const enc = new TextEncoder();

function respuesta(status, cuerpo, ip) {
  const h = { "content-type": "application/json; charset=utf-8", "cache-control": "no-store",
              "x-content-type-options": "nosniff", "referrer-policy": "no-referrer" };
  if (ip) h["x-cauce-observed-ip"] = ip;
  return new Response(cuerpo === null ? null : JSON.stringify(cuerpo), { status, headers: h });
}

function hex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function firmar(secreto, metodo, t) {
  const k = await crypto.subtle.importKey("raw", enc.encode(secreto), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(`cauce.salud/1\n${metodo}\n${RUTA}\n${t}`)));
}

function igualConstante(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

export async function derivar(maestro, id) {
  const k = await crypto.subtle.importKey("raw", enc.encode(maestro), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(`cauce.salud.cred/1\n${id}`)));
}

export async function firmarV2(secreto, id, metodo, t) {
  const k = await crypto.subtle.importKey("raw", enc.encode(secreto), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(`cauce.salud/2\n${id}\n${metodo}\n${RUTA}\n${t}`)));
}

async function autorizadaV2(request, env, ahora) {
  const m = /^CauceSalud id=([a-z0-9][a-z0-9-]{2,39}),t=(\d{9,11}),f=([0-9a-f]{64})$/.exec(request.headers.get("authorization") || "");
  if (!m || typeof env.SALUD_MAESTRO !== "string" || env.SALUD_MAESTRO.length < 32) return false;
  if (Math.abs(ahora - Number(m[2])) > VENTANA_S) return false;
  const revocados = String(env.SALUD_REVOCADOS || "").split(",").map((x) => x.trim()).filter(Boolean);
  if (revocados.includes(m[1])) return false;
  const secreto = await derivar(env.SALUD_MAESTRO, m[1]);
  return igualConstante(await firmarV2(secreto, m[1], request.method, m[2]), m[3]);
}

async function autorizada(request, env, ahora) {
  if (/^CauceSalud id=/.test(request.headers.get("authorization") || "")) return autorizadaV2(request, env, ahora);
  const m = /^CauceSalud t=(\d{9,11}),f=([0-9a-f]{64})$/.exec(request.headers.get("authorization") || "");
  if (!m) return false;
  const t = Number(m[1]);
  if (Math.abs(ahora - t) > VENTANA_S) return false;
  for (const s of [env.SALUD_SECRETO, env.SALUD_SECRETO_ANTERIOR]) {
    if (typeof s === "string" && s.length >= 32 && igualConstante(await firmar(s, request.method, m[1]), m[2])) return true;
  }
  return false;
}

export async function atender(request, env, ahora = Math.floor(Date.now() / 1000)) {
  const v1 = env && typeof env.SALUD_SECRETO === "string" && env.SALUD_SECRETO.length >= 32;
  const v2 = env && typeof env.SALUD_MAESTRO === "string" && env.SALUD_MAESTRO.length >= 32;
  if (!v1 && !v2)
    return respuesta(503, { error: "servicio_sin_configurar" });
  const url = new URL(request.url);
  if (url.pathname !== RUTA || url.search !== "" || url.username || url.password) return respuesta(404, { error: "no_existe" });
  if (request.method !== "GET" && request.method !== "HEAD") return respuesta(405, { error: "solo_lectura" });
  if (!(await autorizada(request, env, ahora))) return respuesta(401, { error: "no_autorizado" });
  const ip = request.headers.get("cf-connecting-ip") || "";
  const cuerpo = { schema: "cauce.salud/1", ok: true, ip, ts: new Date(ahora * 1000).toISOString() };
  return respuesta(200, request.method === "HEAD" ? null : cuerpo, ip);
}

export default { fetch: (request, env) => atender(request, env) };
