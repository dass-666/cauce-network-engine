<#
 Cauce E14 · PROPUESTA de corrección de permisos (NO se ejecuta sola). Requiere que Diego la apruebe y la lance como administrador.
 Diagnóstico (29-11-2026, solo lectura con icacls):
  1. %TEMP% (C:\Users\MSIGF\AppData\Local\Temp) tiene una entrada EXPLÍCITA «Todos: control total» (no heredada; la
     carpeta padre está bien). Cualquier cuenta local puede escribir y reemplazar archivos que otros programas ejecutan
     desde ahí. Probable origen: otro programa (aparece también «CodexSandboxUsers»). Riesgo: si ese programa la
     necesita, quitarla podría afectarle.
  2. C:\cauce-coincidencia (candidata 1.0, instalación OPERATIVA) hereda de C:\ «Usuarios autentificados: Modificar»:
     cualquier cuenta local puede leer la base con expedientes y cambiar el código que se ejecuta como MSIGF. Solo
     cauce_conector tiene denegación explícita.
 Qué hace (cada bloque por separado, con -Temp o -Coincidencia):
  -Temp          quita SOLO la entrada explícita de «Todos» en %TEMP% (lo heredado queda igual).
  -Coincidencia  corta la herencia en C:\cauce-coincidencia y deja: MSIGF, SYSTEM y Administradores con control total,
                 conservando la denegación de cauce_conector. No toca archivos ni el servicio.
 Reversión: icacls "<carpeta>" /restore "<archivo .acl guardado al lado de este script>"
#>
#Requires -RunAsAdministrator
param([switch]$Temp, [switch]$Coincidencia)
$Aqui = Split-Path -Parent $MyInvocation.MyCommand.Path
if ($Temp) {
    $t = "$env:USERPROFILE\AppData\Local\Temp"
    icacls $t /save "$Aqui\acl_temp_antes.acl" | Out-Null
    icacls $t /remove:g "*S-1-1-0"
}
if ($Coincidencia) {
    $c = "C:\cauce-coincidencia"
    icacls $c /save "$Aqui\acl_coincidencia_antes.acl" /t /q | Out-Null
    icacls $c /inheritance:r /grant:r "$env:COMPUTERNAME\MSIGF:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /t /q
    icacls $c /deny "$env:COMPUTERNAME\cauce_conector:(OI)(CI)(N)"
}
if (-not ($Temp -or $Coincidencia)) { Write-Host "Nada hecho. Usa -Temp y/o -Coincidencia tras revisar el diagnóstico de arriba." }
