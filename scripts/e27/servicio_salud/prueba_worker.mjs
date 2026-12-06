// Prueba local del servicio de salud con Node 18+ (Request/Response/crypto nativos). No usa red.
import assert from "node:assert/strict";
import { atender, firmar, firmarV2, derivar, RUTA } from "./worker.js";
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
// E29: credencial individual. Vector de referencia calculado con Python (tests/test_e29_salud_auth.py) para que ambos coincidan.
const M = "m".repeat(40), sec = await derivar(M, "casa-ronaldo-g1");
ok(sec === "985ce45f2e28dff70b2840e302299385d131ba83e18fd1fe9ab6af7f7ea95549");
ok(await firmarV2(sec, "casa-ronaldo-g1", "GET", 1800000000) === "94e2cba113ac686ec2f6558a9e9ebff90898c8fb1003b9e42078c943f26ddcb6");
const v2 = async (id, { m = "GET", t = T, maestro = M } = {}) => `CauceSalud id=${id},t=${t},f=${await firmarV2(await derivar(maestro, id), id, m, t)}`;
const e2 = { SALUD_MAESTRO: M };
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1") }), e2, T)).status === 200);
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1") }), { ...e2, SALUD_SECRETO: S }, T)).status === 200);  // conviven v1 y v2
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1", { t: T - 121 }) }), e2, T)).status === 401);           // caducada
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1", { m: "HEAD" }) }), e2, T)).status === 401);             // otro método
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1", { maestro: "x".repeat(40) }) }), e2, T)).status === 401);  // otro maestro
const otra = `CauceSalud id=casa-otra-g1,t=${T},f=${await firmarV2(await derivar(M, "casa-ronaldo-g1"), "casa-otra-g1", "GET", T)}`;
ok((await atender(req(RUTA, { auth: otra }), e2, T)).status === 401);            // el secreto de un domicilio NO sirve para otro id
ok((await atender(req(RUTA, { auth: await v2("casa-otra-g1") }), e2, T)).status === 200);   // pero cada domicilio válido sí
const rev = { ...e2, SALUD_REVOCADOS: "casa-ronaldo-g1, casa-vieja-g1" };
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1") }), rev, T)).status === 401);   // revocado
ok((await atender(req(RUTA, { auth: await v2("casa-otra-g1") }), rev, T)).status === 200);      // los demás siguen
ok((await atender(req(RUTA, { auth: "CauceSalud id=casa-ronaldo-g1,t=1,f=zz" }), e2, T)).status === 401);
ok((await atender(req(RUTA, { auth: await v2("casa-ronaldo-g1") }), { SALUD_MAESTRO: "corto" }, T)).status === 503);
ok((await atender(req(RUTA, { auth: await firma() }), e2, T)).status === 401);   // sin SALUD_SECRETO, la firma v1 no entra
const src = (await import("node:fs")).readFileSync(new URL("./worker.js", import.meta.url), "utf8");
const codigo = src.split("\n").filter((l) => !l.trim().startsWith("//")).join("\n").replace("fetch: (request, env)", "");
ok(!/console\.|fetch\(/.test(codigo));            // sin registros ni subpeticiones
console.log(`worker.js: ${n}/${n} comprobaciones OK`);
