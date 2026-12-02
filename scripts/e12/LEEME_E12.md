# E12 · Laboratorio integral independiente (solo laboratorio)

Combinación fijada en `versiones_e12.json`: Network Engine = este clon (rama `claude/e12-validacion-final`),
Monitor `1ffbb47`, Forms `e9f6672` (entrega final de Ronaldo). Red SIMULADA, portal PROPIO en 127.0.0.1 y
expedientes FICTICIOS. No es una prueba física salvo `PRUEBA_FISICA_E12.cmd`, que se hace en persona.

- Carpeta: `%USERPROFILE%\cauce-lab-e12`. Respaldos: `%USERPROFILE%\cauce-lab-e12-respaldos`.
- Puertos +400: Monitor 8500, Forms 9265, Network Engine 9280, portal propio 9270.
- No toca RC2 (+0), RC3 (+100), E10 (+200), `C:\cauce-msi` ni `%LOCALAPPDATA%\CauceNetworkEngine`. Se niega a
  arrancar si alguna de ellas está en marcha.

Uso: doble clic en `CAUCE_E12.cmd` (menú) o en cada `.cmd`. Instalar: `INSTALAR_E12.cmd COMMIT` con el commit
exacto del informe E12. Los mensajes internos de la instalación dicen «E10» porque E12 reutiliza ese guion.
