<#
 Cauce E14 · PROPUESTA de corrección de permisos. Por defecto SOLO SIMULA (muestra lo que haría). Nada cambia sin
 -Aplicar, y -Aplicar exige administrador y la autorización expresa de Diego.

 DIAGNÓSTICO (29-11-2026, solo lectura)
  1. %TEMP% (C:\Users\MSIGF\AppData\Local\Temp): entrada EXPLÍCITA «Todos: control total» (no heredada). En el equipo
     existen las cuentas locales activas CodexSandboxOffline y CodexSandboxOnline (grupo CodexSandboxUsers, que también
     aparece en esa ACL): casi seguro la puso la aplicación Codex para que su espacio aislado use ese TEMP.
     → EFECTO EN OTROS PROGRAMAS: quitarla probablemente ROMPE el espacio aislado de Codex. Cauce no la necesita (no
       instala código ahí; su prueba de aislamiento lo detecta). Recomendación: NO aplicar -Temp salvo que Codex no se
       use; si se usa, preguntar antes a su configuración. Por eso -Temp exige además -AceptoAfectarCodex.
  2. C:\cauce-coincidencia (instalación OPERATIVA de la candidata 1.0): hereda de C:\ «Usuarios autentificados:
     Modificar». Riesgo concreto, no hipotético: las cuentas CodexSandbox* son cuentas locales autentificadas y pueden
     leer la base con expedientes y cambiar el código que se ejecuta como MSIGF. No hay servicios ni tareas programadas
     que la usen con otra cuenta (comprobado): el cambio no afecta a otros programas; la candidata corre como MSIGF.

 QUÉ HACE CON -Aplicar
  -Coincidencia  1) guarda la ACL completa (carpeta y todo su contenido) y COMPRUEBA que el respaldo existe y no está
                 vacío; si no, se detiene sin cambiar nada. 2) corta la herencia SOLO en la carpeta raíz y concede
                 MSIGF, SYSTEM y Administradores (los hijos lo heredan); la denegación explícita de cauce_conector se
                 conserva. 3) verifica que MSIGF puede leer y escribir y que «Usuarios autentificados» ya no aparece.
  -Temp          lo mismo para %TEMP%, quitando SOLO la entrada explícita de «Todos».

 REVERSIÓN (deja la ACL exactamente como estaba; el respaldo se nombra con fecha junto a este script):
   icacls C:\ /restore "<respaldo_coincidencia_*.acl>"
   icacls "C:\Users\MSIGF\AppData\Local" /restore "<respaldo_temp_*.acl>"
   (icacls /restore se lanza desde la carpeta PADRE: el respaldo guarda los nombres relativos a ella.)
#>
param([switch]$Coincidencia, [switch]$Temp, [switch]$Aplicar, [switch]$AceptoAfectarCodex)
$ErrorActionPreference = "Stop"
$Aqui = Split-Path -Parent $MyInvocation.MyCommand.Path
$Marca = Get-Date -Format "yyyyMMdd-HHmmss"

function Respaldar([string]$Carpeta, [string]$Nombre) {
    $padre = Split-Path -Parent $Carpeta
    $f = Join-Path $Aqui "respaldo_${Nombre}_$Marca.acl"
    Push-Location $padre
    try { icacls (Split-Path -Leaf $Carpeta) /save $f /t /c /q | Out-Null } finally { Pop-Location }
    if (-not (Test-Path $f) -or (Get-Item $f).Length -lt 100) { throw "El respaldo de la ACL de $Carpeta no se pudo verificar: no se cambia nada." }
    Write-Host "  Respaldo verificado: $f ($((Get-Item $f).Length) bytes). Reversión: icacls `"$padre`" /restore `"$f`""
    return $f
}

function Verificar([string]$Carpeta) {
    $acl = icacls $Carpeta
    $prueba = Join-Path $Carpeta "cauce_prueba_permisos_$Marca.tmp"
    Set-Content $prueba "ok"; Remove-Item $prueba
    if ($acl -match "Usuarios autentificados|Authenticated Users|Todos:|Everyone:") { throw "Tras el cambio sigue habiendo acceso general en $Carpeta" }
    Write-Host "  Verificado: MSIGF lee y escribe; sin acceso general."
}

if (-not ($Coincidencia -or $Temp)) { Write-Host "Indica -Coincidencia y/o -Temp. Sin -Aplicar solo se simula."; exit 0 }
if ($Aplicar) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) { throw "-Aplicar necesita una ventana de administrador." }
}
if ($Coincidencia) {
    $c = "C:\cauce-coincidencia"
    Write-Host "== $c"
    Write-Host "  Ahora:"; icacls $c | Select-Object -First 8 | ForEach-Object { "    $_" }
    Write-Host "  Haría: respaldo + icacls `"$c`" /inheritance:r /grant:r MSIGF:(OI)(CI)F SYSTEM:(OI)(CI)F Administradores:(OI)(CI)F (solo la raíz; se conserva la denegación de cauce_conector)"
    if ($Aplicar) {
        Respaldar $c "coincidencia" | Out-Null
        icacls $c /inheritance:r /grant:r "$env:COMPUTERNAME\MSIGF:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
        Verificar $c
    }
}
if ($Temp) {
    $t = "$env:USERPROFILE\AppData\Local\Temp"
    Write-Host "== $t"
    Write-Host "  AVISO: probablemente rompe el espacio aislado de Codex (cuentas CodexSandbox*)."
    Write-Host "  Haría: respaldo + icacls `"$t`" /remove:g *S-1-1-0 (solo la entrada explícita de «Todos»)"
    if ($Aplicar) {
        if (-not $AceptoAfectarCodex) { throw "Para -Temp añade -AceptoAfectarCodex (afecta a Codex)." }
        Respaldar $t "temp" | Out-Null
        icacls $t /remove:g "*S-1-1-0" | Out-Null
        Verificar $t
    }
}
if (-not $Aplicar) { Write-Host "`nSIMULACIÓN: no se cambió nada. Para aplicar: ventana de administrador + -Aplicar." }
