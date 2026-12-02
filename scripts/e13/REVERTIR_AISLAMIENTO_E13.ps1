<#
 Cauce E13 · Deshace PREPARAR_AISLAMIENTO_E13.ps1 (como administrador). No toca Python para todos los usuarios
 (se desinstala aparte desde «Aplicaciones», si se quiere) ni ningún dato.
#>
#Requires -RunAsAdministrator
param([string]$Cuenta = "cauce_conector")
foreach ($u in "C:\", "D:\") {
    Get-ChildItem $u -Directory -Force -ErrorAction SilentlyContinue | ForEach-Object {
        if ((icacls $_.FullName 2>&1 | Out-String) -match [regex]::Escape($Cuenta)) { icacls $_.FullName /remove:d $Cuenta /c /q | Out-Null; "quitado: $($_.FullName)" }
    }
}
Get-NetFirewallRule -DisplayName "cauce-conector-sin-red*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Remove-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList" -Name $Cuenta -ErrorAction SilentlyContinue
Remove-LocalUser -Name $Cuenta -ErrorAction SilentlyContinue
"Cuenta, reglas y denegaciones retiradas. C:\CauceConector y la clave cifrada se borran a mano si se desea."
Read-Host "Pulsa Enter para cerrar"
