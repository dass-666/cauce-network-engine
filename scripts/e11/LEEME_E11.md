# E11 · Laboratorio integral independiente (solo laboratorio)

Combinación fijada en `versiones_e11.json`: Network Engine = este clon (rama `claude/e11-validacion-final`),
Monitor `1ffbb47`, Forms `e9f6672` (entrega final de Ronaldo). Red SIMULADA, portal PROPIO en 127.0.0.1 y
expedientes FICTICIOS. No es una prueba física salvo `PRUEBA_FISICA_E11.cmd`, que se hace en persona.

- Carpeta: `%USERPROFILE%\cauce-lab-e11`. Respaldos: `%USERPROFILE%\cauce-lab-e11-respaldos`.
- Puertos +300: Monitor 8400, Forms 9165, Network Engine 9180, portal propio 9170.
- No toca RC2 (+0), RC3 (+100), E10 (+200), `C:\cauce-msi` ni `%LOCALAPPDATA%\CauceNetworkEngine`. Se niega a
  arrancar si alguna de ellas está en marcha.

Uso: doble clic en `CAUCE_E11.cmd` (menú) o en cada `.cmd`. Instalar: `INSTALAR_E11.cmd COMMIT` con el commit
exacto del informe E11. Los mensajes internos de la instalación dicen «E10» porque E11 reutiliza ese guion.
