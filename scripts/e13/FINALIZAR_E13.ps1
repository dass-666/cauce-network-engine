<#
 Cauce E13 · CIERRE FINAL (única ventana de administrador). Lo único que pide: aceptar el aviso de Windows.
   1. Instala los filtros WFP v2 de la cuenta cauce_conector: 127.0.0.1 y ::1 DENEGADOS POR DEFECTO, salvo el portal
      propio (9370), Network Engine (9380), el proxy de salida (9399) y su rango propio 9400–9499, donde solo ella puede
      escuchar. Sin instantáneas: un servicio nuevo, abra el puerto que abra, queda fuera de su alcance.
   2. Programa, para el próximo inicio de sesión de MSIGF, la verificación tras el reinicio y la firma
      (VERIFICAR_Y_FIRMAR_E13.cmd). Esa tarea no necesita administrador.
   3. Ejecuta ya las pruebas de red R1–R18 y A1–A11 y muestra el resultado (todavía SIN firma).
 Después: reiniciar Windows. Al volver a entrar se abre sola la verificación tras el reinicio y, si todo pasa, la firma.
 Reversión de los filtros: WFP_CONECTOR_E13.ps1 -Quitar ; de la tarea: Unregister-ScheduledTask "Cauce E13 verificacion"
#>
#Requires -RunAsAdministrator
$Aqui = "$env:USERPROFILE\Cauce-AI-Center\cauce-lab-e13\aislamiento"
$Py = "C:\Program Files\Python313\python.exe"
Start-Transcript -Path "$Aqui\finalizar.log" -Append | Out-Null
try {
    Write-Host "== 1. Filtros WFP v2" -ForegroundColor Cyan
    & $Py "$Aqui\wfp_conector.py" instalar
    if ($LASTEXITCODE -ne 0) { throw "no se pudieron instalar los filtros WFP" }
    $v = & $Py "$Aqui\wfp_conector.py" ver | ConvertFrom-Json
    if (-not $v.instalados_y_persistentes) { throw "los filtros no constan como persistentes" }
    Write-Host "Filtros instalados y PERSISTENTES (sobreviven al reinicio)."
    @{ instalado = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss+00:00") } | ConvertTo-Json | Set-Content "$Aqui\instalacion_wfp.json" -Encoding utf8

    Write-Host "== 2. Verificación y firma al próximo inicio de sesión" -ForegroundColor Cyan
    $acc = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$Aqui\VERIFICAR_Y_FIRMAR_E13.cmd`""
    $trg = New-ScheduledTaskTrigger -AtLogOn -User "$env:COMPUTERNAME\MSIGF"
    $pri = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\MSIGF" -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName "Cauce E13 verificacion" -Action $acc -Trigger $trg -Principal $pri -Force | Out-Null
    Write-Host "Programada (sin privilegios de administrador)."

    Write-Host "== 3. Pruebas ahora (antes del reinicio)" -ForegroundColor Cyan
    Push-Location "$env:USERPROFILE\cauce-lab-e13\monitor"
    $env:PYTHONIOENCODING = "utf-8"
    & ".venv\Scripts\python.exe" "$Aqui\prueba_red_e13.py"
    & ".venv\Scripts\python.exe" "$Aqui\aceptacion_e13.py" | Out-Null
    Pop-Location
    Get-Content "$Aqui\resultado_red_e13.md"
    Get-Content "$Aqui\resultado_A1_A11.md" -TotalCount 12
    Write-Host ""
    Write-Host "LISTO. Ahora REINICIA Windows. Al volver a entrar se abrirá la verificación tras el reinicio y, si todo pasa, la firma." -ForegroundColor Green
} catch { Write-Host "SE DETUVO: $($_.Exception.Message)" -ForegroundColor Red }
finally { Stop-Transcript | Out-Null; Read-Host "Pulsa Enter para cerrar" }
