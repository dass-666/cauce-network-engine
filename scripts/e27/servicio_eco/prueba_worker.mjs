// Prueba local del worker con Node 18+ (Request/Response nativos). No usa red.
import assert from "node:assert/strict";
import { atender } from "./worker.js";
const env = { ECO_CLAVE: "k".repeat(30) };
const req = (path, m = "GET", ip = "203.0.113.7") => new Request("https://eco.example" + path, { method: m, headers: { "cf-connecting-ip": ip } });
let r = atender(req(`/${env.ECO_CLAVE}/ip`), env);
assert.equal(r.status, 200); assert.equal(r.headers.get("x-cauce-observed-ip"), "203.0.113.7");
assert.equal((await r.json()).ip, "203.0.113.7");
assert.equal(atender(req("/otra/ip"), env).status, 404);
assert.equal(atender(req(`/${env.ECO_CLAVE}/ip`, "POST"), env).status, 405);
assert.equal(atender(req(`/${env.ECO_CLAVE}/ip`), { ECO_CLAVE: "corta" }).status, 503);
assert.equal(atender(req(`/${env.ECO_CLAVE}/otra`), env).status, 404);
r = atender(req(`/${env.ECO_CLAVE}/ip`, "HEAD"), env); assert.equal(r.status, 200); assert.equal(r.headers.get("x-cauce-observed-ip"), "203.0.113.7");
console.log("worker.js: 6/6 comprobaciones OK");
