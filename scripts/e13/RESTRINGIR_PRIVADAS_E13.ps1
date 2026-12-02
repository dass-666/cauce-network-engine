<#
 Cauce E13 · Restringe a cauce_conector (y SOLO a esa cuenta) las carpetas privadas que quedaban a su alcance:
 Jarvis Personal, Guardian y B1. Añade una entrada «Denegar» para la cuenta; no cambia ningún permiso de otras cuentas,
 no toca archivos ni servicios de esos proyectos y no altera su funcionamiento (siguen con los mismos permisos para
 MSIGF, SYSTEM y Administradores). Reversión: icacls <carpeta> /remove:d cauce_conector
#>
#Requires -RunAsAdministrator
$Cuenta = "cauce_conector"
Start-Transcript -Path "$env:USERPROFILE\Cauce-AI-Center\cauce-lab-e13\aislamiento\restringir_privadas.log" -Append | Out-Null
try {
    if (-not (Get-LocalUser -Name $Cuenta -ErrorAction SilentlyContinue)) { throw "No existe la cuenta $Cuenta" }
    foreach ($c in "C:\jarvis-personal-e7-5", "D:\jarvis-b1-validacion", "D:\jarvis-saturno-guardian", "D:\jarvis-saturno-guardian-fix") {
        if (Test-Path $c) {
            icacls $c /deny "${Cuenta}:(OI)(CI)F" /c /q | Out-Null
            Write-Host "denegado a ${Cuenta}: $c"
        }
    }
    Write-Host "LISTO." -ForegroundColor Green
} catch { Write-Host "SE DETUVO: $($_.Exception.Message)" -ForegroundColor Red }
finally { Stop-Transcript | Out-Null; Start-Sleep -Seconds 3 }
