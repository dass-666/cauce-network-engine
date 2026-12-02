<#
 Cauce E13 · Instala los filtros WFP que cierran 127.0.0.1 a cauce_conector (salvo portal propio 9370, Network Engine
 9380 y proxy 9399). Sustituye a las reglas «cauce-conector-loopback*» del Firewall, que Windows no aplica a loopback.
 Solo afecta a la cuenta cauce_conector. Reversión: este mismo archivo con -Quitar.
#>
#Requires -RunAsAdministrator
param([switch]$Quitar)
Start-Transcript -Path "$env:USERPROFILE\Cauce-AI-Center\cauce-lab-e13\aislamiento\wfp_conector.log" -Append | Out-Null
try {
    $py = "C:\Program Files\Python313\python.exe"
    $script = "$env:USERPROFILE\Cauce-AI-Center\cauce-lab-e13\aislamiento\wfp_conector.py"
    & $py $script ($(if ($Quitar) { "quitar" } else { "instalar" }))
    if ($LASTEXITCODE -ne 0) { throw "wfp_conector.py terminó con código $LASTEXITCODE" }
    Get-NetFirewallRule -DisplayName "cauce-conector-loopback*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    & $py $script ver
    Write-Host "LISTO."
} catch { Write-Host "SE DETUVO: $($_.Exception.Message)" -ForegroundColor Red }
finally { Stop-Transcript | Out-Null; Start-Sleep -Seconds 3 }
