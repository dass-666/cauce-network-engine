<#
E18d · Wi-Fi y anclaje USB a la vez (REVERSIBLE). Por defecto SOLO SIMULA: lee y dice qué cambiaría.

Por qué: Windows desconectó la Wi-Fi al enchufar el teléfono (registro WLAN-AutoConfig, evento 8003: «la red está
desconectada debido a una directiva que deshabilita la conexión automática en esta interfaz»). Es la directiva
«Minimizar el número de conexiones simultáneas a Internet o a un dominio de Windows» (Administrador de conexiones de
Windows). Sin valor en el registro, Windows aplica su comportamiento por omisión (minimizar = sí): al ver un enlace
«cableado» (el teléfono por USB se presenta como Ethernet RNDIS) suelta la Wi-Fi.

Qué hace con -Aplicar (requiere PowerShell como administrador):
  1. Guarda una copia de los valores actuales en %USERPROFILE%\cauce-lab-e14-respaldos\conexiones_simultaneas.json.
  2. Directiva: HKLM\SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy\fMinimizeConnections = 0
     (permitir conexiones simultáneas). No reinicia ningún servicio: Windows la aplica en su próxima evaluación.
  3. Preferencia de la Wi-Fi para el tráfico habitual: métrica de la Wi-Fi 10 y del teléfono 50 (antes automáticas,
     35 y 25). No borra rutas ni desactiva adaptadores: las dos conexiones siguen activas; solo cambia cuál prefiere
     Windows. Las conexiones abiertas (control remoto incluido) siguen por la interfaz en la que empezaron.
Qué hace con -Revertir: devuelve exactamente lo guardado (borra el valor si no existía; métricas automáticas).

Uso:
  powershell -ExecutionPolicy Bypass -File CONEXIONES_SIMULTANEAS.ps1            # simular (no cambia nada)
  powershell -ExecutionPolicy Bypass -File CONEXIONES_SIMULTANEAS.ps1 -Aplicar   # como administrador
  powershell -ExecutionPolicy Bypass -File CONEXIONES_SIMULTANEAS.ps1 -Revertir  # como administrador
#>
param([switch]$Aplicar, [switch]$Revertir)
$ErrorActionPreference = 'Stop'
$Pol = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WcmSvc\GroupPolicy'
$Respaldo = Join-Path $env:USERPROFILE 'cauce-lab-e14-respaldos\conexiones_simultaneas.json'
$MetricaWifi, $MetricaTelefono = 10, 50

function Buscar-Telefono {
    Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'Remote NDIS|RNDIS|UsbNcm|NCM Host|Mobile USB' -and $_.PnPDeviceID -like 'USB\*' }
}
function Leer-Estado {
    $wifi = Get-NetAdapter | Where-Object { $_.NdisPhysicalMedium -eq 9 -and $_.PnPDeviceID -notlike 'SWD\*' } | Select-Object -First 1
    $tel = Buscar-Telefono | Select-Object -First 1
    $v = $null; if (Test-Path $Pol) { $v = (Get-ItemProperty $Pol -ErrorAction SilentlyContinue).fMinimizeConnections }
    $m = { param($a) if ($a) { $i = Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue
            if ($i) { @{alias = $a.Name; descripcion = $a.InterfaceDescription; estado = "$($a.Status)"; metrica = $i.InterfaceMetric; automatica = "$($i.AutomaticMetric)"} } } }
    [ordered]@{ fMinimizeConnections = $v; wifi = (& $m $wifi); telefono = (& $m $tel); fecha = (Get-Date).ToString('s') }
}
function Es-Admin { ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) }

$e = Leer-Estado
Write-Host "Estado actual:"
Write-Host ("  directiva fMinimizeConnections: " + $(if ($null -eq $e.fMinimizeConnections) { 'sin valor (Windows minimiza conexiones por omisión)' } else { $e.fMinimizeConnections }))
foreach ($k in 'wifi', 'telefono') { $x = $e[$k]; if ($x) { Write-Host ("  {0}: {1} [{2}] métrica {3} (automática: {4})" -f $k, $x.alias, $x.estado, $x.metrica, $x.automatica) } else { Write-Host "  ${k}: no encontrado" } }

if (-not $Aplicar -and -not $Revertir) {
    Write-Host ""
    Write-Host "SIMULACIÓN (no se cambia nada). Con -Aplicar se haría:"
    Write-Host "  - copia de estos valores en $Respaldo"
    Write-Host "  - fMinimizeConnections = 0 (permitir Wi-Fi y teléfono a la vez)"
    Write-Host "  - métrica Wi-Fi = $MetricaWifi y teléfono = $MetricaTelefono (Windows prefiere la Wi-Fi; el teléfono queda de respaldo)"
    Write-Host "  Ni se desactiva ningún adaptador ni se borra ninguna ruta. Reversible con -Revertir."
    exit 0
}
if (-not (Es-Admin)) { Write-Host "ERROR: ejecútelo en una PowerShell abierta como administrador."; exit 2 }

if ($Aplicar) {
    if (-not $e.wifi -or -not $e.telefono) { Write-Host "ERROR: hacen falta la Wi-Fi y el teléfono enchufado para aplicar."; exit 3 }
    New-Item -ItemType Directory -Force (Split-Path $Respaldo) | Out-Null
    if (-not (Test-Path $Respaldo)) {      # la PRIMERA copia es la buena: aplicar dos veces no pisa el estado original
        [IO.File]::WriteAllText($Respaldo, ($e | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding($false)))
    }
    if (-not (Test-Path $Pol)) { New-Item -Path $Pol -Force | Out-Null }
    New-ItemProperty -Path $Pol -Name fMinimizeConnections -PropertyType DWord -Value 0 -Force | Out-Null
    Set-NetIPInterface -InterfaceAlias $e.wifi.alias -AddressFamily IPv4 -InterfaceMetric $MetricaWifi
    Set-NetIPInterface -InterfaceAlias $e.telefono.alias -AddressFamily IPv4 -InterfaceMetric $MetricaTelefono
    Write-Host "Aplicado. Copia del estado anterior: $Respaldo"
    exit 0
}
if ($Revertir) {
    if (-not (Test-Path $Respaldo)) { Write-Host "No hay copia guardada: no hay nada que revertir."; exit 4 }
    $r = Get-Content $Respaldo -Raw | ConvertFrom-Json
    if ($null -eq $r.fMinimizeConnections) { Remove-ItemProperty -Path $Pol -Name fMinimizeConnections -ErrorAction SilentlyContinue }
    else { New-ItemProperty -Path $Pol -Name fMinimizeConnections -PropertyType DWord -Value ([int]$r.fMinimizeConnections) -Force | Out-Null }
    foreach ($k in 'wifi', 'telefono') {
        $x = $r.$k
        if ($x -and (Get-NetAdapter -Name $x.alias -ErrorAction SilentlyContinue)) {
            if ($x.automatica -eq 'Enabled') { Set-NetIPInterface -InterfaceAlias $x.alias -AddressFamily IPv4 -AutomaticMetric Enabled }
            else { Set-NetIPInterface -InterfaceAlias $x.alias -AddressFamily IPv4 -InterfaceMetric ([int]$x.metrica) }
        }
    }
    Remove-Item $Respaldo
    Write-Host "Revertido al estado guardado."
    exit 0
}
