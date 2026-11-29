# E13 · Laboratorio integral independiente (solo laboratorio)

Combinación fijada en `versiones_e13.json`: Network Engine = este clon (rama `claude/e13-validacion-final`),
Monitor `1ffbb47`, Forms `e9f6672` (entrega final de Ronaldo). Red SIMULADA, portal PROPIO en 127.0.0.1 y
expedientes FICTICIOS. No es una prueba física salvo `PRUEBA_FISICA_E13.cmd`, que se hace en persona.

- Carpeta: `%USERPROFILE%\cauce-lab-e13`. Respaldos: `%USERPROFILE%\cauce-lab-e13-respaldos`.
- Puertos +500: Monitor 8600, Forms 9365, Network Engine 9380, portal propio 9370.
- No toca RC2 (+0), RC3 (+100), E10 (+200), `C:\cauce-msi` ni `%LOCALAPPDATA%\CauceNetworkEngine`. Se niega a
  arrancar si alguna de ellas está en marcha.

Uso: doble clic en `CAUCE_E13.cmd` (menú) o en cada `.cmd`. Instalar: `INSTALAR_E13.cmd COMMIT` con el commit
exacto del informe E13. Los mensajes internos de la instalación dicen «E10» porque E13 reutiliza ese guion.
