<#
 Cauce E13 · Cierra 127.0.0.1 a la cuenta cauce_conector salvo los puertos que necesita Forms en el laboratorio:
   9370 portal propio · 9380 Network Engine (exige su credencial) · 9399 proxy de salida de Monitor (exige su credencial).
 Reglas SOLO para esa cuenta (no afectan a ninguna otra cuenta ni programa). Si Windows no aplica reglas a loopback,
 las pruebas de Claude lo detectarán y se evaluará otra vía; no se debilita nada.
 Reversión: Get-NetFirewallRule -DisplayName "cauce-conector-loopback*" | Remove-NetFirewallRule
#>
#Requires -RunAsAdministrator
$Cuenta = "cauce_conector"
Start-Transcript -Path "$env:USERPROFILE\Cauce-AI-Center\cauce-lab-e13\aislamiento\loopback_conector.log" -Append | Out-Null
try {
    $sid = (Get-LocalUser -Name $Cuenta).SID.Value
    $sddl = "D:(A;;CC;;;$sid)"
    $puertos = "1-9369", "9371-9379", "9381-9398", "9400-65535"
    Get-NetFirewallRule -DisplayName "cauce-conector-loopback*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName "cauce-conector-loopback-tcp" -Direction Outbound -Action Block -LocalUser $sddl `
        -Protocol TCP -RemoteAddress "127.0.0.0/8", "::1" -RemotePort $puertos | Out-Null
    New-NetFirewallRule -DisplayName "cauce-conector-loopback-udp" -Direction Outbound -Action Block -LocalUser $sddl `
        -Protocol UDP -RemoteAddress "127.0.0.0/8", "::1" | Out-Null
    Write-Host "Reglas de loopback creadas para $Cuenta." -ForegroundColor Green
    Write-Host "LISTO."
} catch { Write-Host "SE DETUVO: $($_.Exception.Message)" -ForegroundColor Red }
finally { Stop-Transcript | Out-Null; Start-Sleep -Seconds 3 }
