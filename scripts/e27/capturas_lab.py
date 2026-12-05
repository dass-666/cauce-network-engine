"""E27 · Capturas de la pantalla «Conexiones» de Network Engine con los datos del laboratorio multinodo (SIMULACIÓN).

Arranca una API de Network Engine en 127.0.0.1 (puerto libre, motor simulado) cuyo ``data_dir`` es la carpeta central
del laboratorio, de modo que la pantalla muestra lo que publica el publicador real del laboratorio. Solo lectura.
"""
from __future__ import annotations

import os
import sys

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(RAIZ, "tests"))


class Capturador:
    def __init__(self, data_dir: str, out: str):
        from helpers import sim_engine           # motor SIMULADO: no toca adaptadores reales
        from cauce.api import CauceAPI
        self.out = out
        os.makedirs(out, exist_ok=True)
        self.eng, _ = sim_engine(data_dir=data_dir)
        self.api = CauceAPI(self.eng, "127.0.0.1", 0)
        self.api.start()

    def captura(self, nombre: str) -> str:
        """Captura con el Playwright de Node.js (el de Python puede no estar instalado). Solo 127.0.0.1."""
        import json
        import subprocess
        ruta = os.path.join(self.out, nombre)
        url = f"http://127.0.0.1:{self.api.port}/conexiones?t={self.api.token}"
        js = """
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1400, height: 1000 }, deviceScaleFactor: 2 });
  await p.goto(%s); await p.waitForTimeout(2500);
  const s = p.getByText('Domicilios, nodos y conexiones').first();
  let clip = null;
  try { const sec = await s.evaluateHandle(e => e.closest('section') || e.parentElement);
        await sec.scrollIntoViewIfNeeded(); await p.screenshot({ path: %s, fullPage: false });
        const bb = await sec.boundingBox(); if (bb) await sec.screenshot({ path: %s }); }
  catch (e) { await p.screenshot({ path: %s, fullPage: true }); }
  await b.close();
})();
""" % (json.dumps(url), json.dumps(ruta), json.dumps(ruta), json.dumps(ruta))
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-400:])
        return ruta

    def cerrar(self) -> None:
        self.api.stop()
