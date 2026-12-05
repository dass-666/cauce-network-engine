// Prueba local del servicio de salud con Node 18+ (Request/Response/crypto nativos). No usa red.
import assert from "node:assert/strict";
import { atender, firmar, RUTA } from "./worker.js";
const S = "s".repeat(40), env = { SALUD_SECRETO: S };
const T = 1_800_000_000;
const req = (path, { m = "GET", auth } = {}) => new Request("https://salud.example" + path,
  { method: m, headers: { "cf-connecting-ip": "203.0.113.7", ...(auth ? { authorization: auth } : {}) } });
const firma = async (m = "GET", t = T, s = S) => `CauceSalud t=${t},f=${await firmar(s, m, t)}`;
let n = 0; const ok = (c) => { assert.ok(c); n++; };
let r = await atender(req(RUTA, { auth: await firma() }), env, T);
ok(r.status === 200 && r.headers.get("x-cauce-observed-ip") === "203.0.113.7");
const j = await r.json(); ok(j.schema === "cauce.salud/1" && j.ok === true && j.ip === "203.0.113.7");
ok((await atender(req(RUTA), env, T)).status === 401);                                        // sin firma
ok((await atender(req(RUTA, { auth: "Bearer " + S }), env, T)).status === 401);                // el secreto en claro NO sirve
ok((await atender(req(RUTA, { auth: await firma("GET", T, "x".repeat(40)) }), env, T)).status === 401);  // otro secreto
ok((await atender(req(RUTA, { auth: await firma("GET", T - 121) }), env, T)).status === 401);  // firma caducada
ok((await atender(req(RUTA, { auth: await firma("HEAD") }), env, T)).status === 401);          // firma de otro método
ok((await atender(req(RUTA + "?destino=https://otro", { auth: await firma() }), env, T)).status === 404);  // sin parámetros
ok((await atender(req("/v1/otra", { auth: await firma() }), env, T)).status === 404);
ok((await atender(req(RUTA, { m: "POST", auth: await firma("POST") }), env, T)).status === 405);
ok((await atender(req(RUTA, { auth: await firma() }), { SALUD_SECRETO: "corto" }, T)).status === 503);
r = await atender(req(RUTA, { m: "HEAD", auth: await firma("HEAD") }), env, T); ok(r.status === 200);
const rot = { SALUD_SECRETO: "n".repeat(40), SALUD_SECRETO_ANTERIOR: S };                  // rotación del secreto
ok((await atender(req(RUTA, { auth: await firma() }), rot, T)).status === 200);
const src = (await import("node:fs")).readFileSync(new URL("./worker.js", import.meta.url), "utf8");
const codigo = src.split("\n").filter((l) => !l.trim().startsWith("//")).join("\n").replace("fetch: (request, env)", "");
ok(!/console\.|fetch\(/.test(codigo));            // sin registros ni subpeticiones
console.log(`worker.js: ${n}/${n} comprobaciones OK`);
