<#
Cauce E14 · instalador de la versión candidata (laboratorio, datos ficticios). Lo llaman INSTALAR_CANDIDATA.cmd y
ACTUALIZAR_CANDIDATA.cmd; no se usa a mano.

DOS operaciones distintas, que NO se mezclan:
  nueva        Instala en una carpeta DESTINO que usted elige (obligatoria, vacía). TODO va dentro de ella: clon, laboratorio,
               Monitor, Forms, coordinador, navegadores, respaldos y las cachés de pip/npm (carpeta «perfil»; las
               variables USERPROFILE y LOCALAPPDATA NO se cambian: rompen el python de la Tienda).
               No toca E14 existente, sus respaldos, procesos, accesos directos ni C:\CauceConector.
               Se NIEGA si el destino ya tiene algo, está dentro de un laboratorio o instalación conocidos, o coincide con E14.
  actualizar   Actualiza una instalación EXISTENTE que usted indica (-Lab y -Clon, ambos obligatorios). Muestra qué cambiará y
               exige escribir ACTUALIZAR. Detiene esa instalación, hace UN respaldo y la actualiza. Nunca toca otra.

-Simular: no cambia nada (ni clona en el destino ni instala); verifica el paquete y los puertos, resuelve las rutas y
muestra lo que haría. Para comprobar los puertos clona el bundle en una carpeta TEMPORAL que borra al terminar.
Ninguna ruta de E14 está escrita aquí: la instalación existente solo se actúa si usted la nombra.
#>
param(
    [Parameter(Mandatory = $true)][ValidateSet('nueva', 'actualizar')][string]$Modo,
    [string]$Destino, [string]$Lab, [string]$Clon, [string]$Confirmo = '',
    [switch]$Simular
)
$ErrorActionPreference = 'Stop'
$Paquete = $PSScriptRoot
function Falla([string]$m, [int]$c = 2) { Write-Host "ERROR: $m"; exit $c }
function Ruta([string]$p) { [IO.Path]::GetFullPath($p).TrimEnd('\') }
function Dentro([string]$a, [string]$b) { $a = (Ruta $a).ToLower(); $b = (Ruta $b).ToLower(); $a -eq $b -or $a.StartsWith($b + '\') }
function GitCmd { param([Parameter(ValueFromRemainingArguments)]$a) $ErrorActionPreference = 'Continue'; $ErrorActionPreference = 'Continue'; $o = & git @a 2>&1; if ($LASTEXITCODE -ne 0) { Falla "git $($a -join ' '): $o" }; ($o | Out-String).Trim() }

$man = Get-Content -Raw -Encoding UTF8 (Join-Path $Paquete 'manifiesto.json') | ConvertFrom-Json
$commit = $man.network_engine.commit; $rama = $man.network_engine.rama
$bundle = Join-Path $Paquete $man.network_engine.incluido_como
if (-not (Test-Path $bundle)) { Falla 'falta el bundle de Network Engine en el paquete' }
$sha = (Get-FileHash -Algorithm SHA256 $bundle).Hash.ToLower()
if ($sha -ne $man.network_engine.sha256) { Falla 'el bundle no coincide con la huella del manifiesto: paquete dañado' }
foreach ($h in 'git', 'python') { if (-not (Get-Command $h -ErrorAction SilentlyContinue)) { Falla "hace falta $h" } }
if ((& python -c "import sys; print(int(sys.version_info[:2] >= (3, 10)))").Trim() -ne '1') { Falla 'hace falta Python 3.10 o superior' }

# rutas que ninguna instalación NUEVA puede usar ni contener (lista de protección; no es la ruta de ninguna instalación a actuar)
$perfilReal = $env:USERPROFILE
$protegidas = @((Join-Path $perfilReal 'cauce-lab-e14'), (Join-Path $perfilReal 'cauce-lab-e14-respaldos'), (Join-Path $perfilReal 'cauce-lab-e13'),
    (Join-Path $perfilReal 'cauce-lab-e12'), (Join-Path $perfilReal 'cauce-lab-e11'), (Join-Path $perfilReal 'Cauce-AI-Center'),
    'C:\CauceConector', 'C:\cauce-msi', (Join-Path $env:LOCALAPPDATA 'CauceNetworkEngine'), (Join-Path $perfilReal 'Desktop'))

# E30: el manifiesto puede fijar la instalación paralela (desplazamiento de puertos, portal de citas y archivo de
# versiones dentro del clon). Sin «instalacion» se comporta como E27.2 (+400, versiones_e14.json).
$inst30 = $man.instalacion
$desp = if ($inst30 -and $inst30.desplazamiento) { "$($inst30.desplazamiento)" } else { '400' }
function Entorno([string]$lab, [string]$resp, [string]$perfil, [bool]$aislado, [string]$clonV = '') {
    # Variables SOLO para el proceso instalador (no cambian nada del equipo)
    $env:CAUCE_E14_LAB = $lab
    $env:CAUCE_E10_RESPALDOS = $resp
    # E31: una instalación SIN puesto aislado nunca debe poder tocar lo compartido de E14 (C:\CauceConector): su raíz apunta a una carpeta que no existe
    if (-not $aislado) { $env:CAUCE_CONECTOR_RAIZ = Join-Path (Split-Path $lab -Parent) 'sin-conector' }
    if ($perfil) { $env:PIP_CACHE_DIR = Join-Path $perfil 'pip'; $env:npm_config_cache = Join-Path $perfil 'npm'; $env:CAUCE_E14_SIN_MIGRAR = '1' }   # cachés propias; USERPROFILE NO se cambia (rompe el python de la Tienda)
    if (-not $aislado -and $perfil) {
        $env:CAUCE_E10_DESPLAZAMIENTO = $desp
        # +400 pone el portal de citas en 8100 (= Monitor de RC2): solo entonces se omite mirar los puertos de RC2/RC3
        if ($desp -eq '400') { $env:CAUCE_E10_OMITIR_PUERTOS_RC = '1' } else { Remove-Item Env:CAUCE_E10_OMITIR_PUERTOS_RC -ErrorAction SilentlyContinue }
        if ($inst30 -and $inst30.puerto_citas) { $env:CAUCE_E14_PUERTO_CITAS = "$($inst30.puerto_citas)" }
    }
    if ($inst30 -and $inst30.versiones -and $clonV) { $env:CAUCE_E10_VERSIONES = Join-Path $clonV $inst30.versiones }
    if ($aislado) { Remove-Item Env:CAUCE_E14_SIN_AISLAR -ErrorAction SilentlyContinue } else { $env:CAUCE_E14_SIN_AISLAR = '1' }
}
# E31.1: los puertos de la candidata se comprueban ANTES de nada (también con -Simular) con comprobar_puertos.py del
# paquete: desplazamiento válido, declarados = los que usará cada motor del commit, fuera de 9400–9499, sin coincidir con
# E14 ni con otra instalación y que esta cuenta pueda abrirlos de verdad (sockets temporales; no conecta con E14).
# Falla cerrado: si el manifiesto fija una instalación y falta la comprobación, o esta rechaza, no se instala nada.
function ComprobarPuertos([string]$raiz, [string]$destino = '', [switch]$SinSockets) {
    if (-not $inst30) { return }
    foreach ($f in 'comprobar_puertos.py', 'puertos.py') {
        if (-not (Test-Path (Join-Path $Paquete $f))) { Falla "falta $f en el paquete: no se pueden comprobar los puertos (no se instala nada)" }
    }
    $a = @('-I', (Join-Path $Paquete 'comprobar_puertos.py'), '--manifiesto', (Join-Path $Paquete 'manifiesto.json'), '--raiz', $raiz)
    if ($destino) { $a += @('--destino', $destino) }
    if ($SinSockets) { $a += '--sin-sockets' }
    $env:PYTHONIOENCODING = 'utf-8'
    & python @a | Out-Host
    if ($LASTEXITCODE -ne 0) { Falla "puertos de la candidata RECHAZADOS (código $LASTEXITCODE): no se instala ni se arranca nada" }
}
function ComprobarPuertosAntes([switch]$SinSockets) {
    if (-not $inst30) { return }
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ("cauce-puertos-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
    try { PrepararClon $tmp; ComprobarPuertos $tmp -SinSockets:$SinSockets }
    finally { if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue } }
}
function E14([string]$clon, [string[]]$args2) { & python (Join-Path $clon 'scripts\e14\e14.py') @args2 | Out-Host; return $LASTEXITCODE }
function PrepararClon([string]$clon) {
    if (-not (Test-Path (Join-Path $clon '.git'))) { GitCmd clone --quiet $bundle $clon | Out-Null }
    if (GitCmd -C $clon status --short --untracked-files=no) { Falla "el clon $clon tiene cambios sin guardar" }
    GitCmd -C $clon bundle verify $bundle | Out-Null
    GitCmd -C $clon fetch --quiet $bundle "refs/heads/$rama" | Out-Null
    GitCmd -C $clon checkout --quiet --detach $commit | Out-Null
    if ((GitCmd -C $clon rev-parse HEAD) -ne $commit) { Falla 'el clon no quedó en el commit del manifiesto' }
}

if ($Modo -eq 'nueva') {
    if (-not $Destino) { Falla 'indique la carpeta DESTINO (obligatoria): INSTALAR_CANDIDATA.cmd <carpeta>' }
    if ($Lab -or $Clon) { Falla 'una instalación nueva no admite -Lab ni -Clon: use ACTUALIZAR_CANDIDATA.cmd para actualizar una existente' }
    $dest = Ruta $Destino
    if (-not [IO.Path]::IsPathRooted($Destino)) { Falla 'el destino debe ser una ruta completa' }
    foreach ($p in $protegidas) { if ((Dentro $dest $p) -or (Dentro $p $dest)) { Falla "el destino ($dest) coincide con o contiene una instalación conocida ($p). Elija otra carpeta; para actualizar una existente use ACTUALIZAR_CANDIDATA.cmd" } }
    if ((Test-Path $dest) -and (Get-ChildItem -Force $dest | Select-Object -First 1)) { Falla "el destino ($dest) no está vacío: una instalación nueva solo se hace en una carpeta vacía o inexistente" }
    $lab = Join-Path $dest 'cauce-lab-e14'; $resp = Join-Path $dest 'cauce-lab-e14-respaldos'
    $clon2 = Join-Path $dest 'ne-src'; $perfil = Join-Path $dest 'perfil'
    Write-Host "INSTALACIÓN NUEVA de la candidata $($commit.Substring(0,7)) (todo dentro de $dest)"
    Write-Host "  clon Network Engine : $clon2"; Write-Host "  laboratorio         : $lab"; Write-Host "  respaldos           : $resp"
    Write-Host "  perfil del instalador: $perfil (cachés de pip/npm solo para este proceso; no se migran datos del coordinador del equipo)"
    Write-Host "  se omiten a propósito: accesos directos, Forms aislado (C:\CauceConector), migración del coordinador del equipo, E14 existente"
    ComprobarPuertosAntes
    if ($Simular) { Write-Host 'SIMULACIÓN: no se ha creado ni instalado nada.'; exit 0 }
    New-Item -ItemType Directory -Force $dest, $perfil | Out-Null
    PrepararClon $clon2
    Entorno $lab $resp $perfil $false $clon2
    $rc = E14 $clon2 @('instalar', '--esperado', $commit, '--sin-acceso')
    if ($rc -ne 0) { Falla "la instalación terminó con código $rc (lo instalado queda solo dentro de $dest)" $rc }
    # lanzador con el MISMO entorno para usar esta instalación después (iniciar, detener, respaldar, …)
    $cmd = "@echo off`r`nrem Ejecuta e14.py de ESTA instalación con su propio entorno. Ejemplo: ejecutar.cmd iniciar --real`r`nsetlocal`r`n" +
        "set `"CAUCE_E14_LAB=$lab`"`r`nset `"CAUCE_E10_RESPALDOS=$resp`"`r`nset `"PIP_CACHE_DIR=$perfil\pip`"`r`nset `"npm_config_cache=$perfil\npm`"`r`nset `"CAUCE_E14_SIN_MIGRAR=1`"`r`nset `"CAUCE_E14_SIN_AISLAR=1`"`r`nset `"CAUCE_CONECTOR_RAIZ=$dest\sin-conector`"`r`nset `"CAUCE_E10_DESPLAZAMIENTO=$desp`"`r`n" +
        $(if ($inst30 -and $inst30.puerto_citas) { "set `"CAUCE_E14_PUERTO_CITAS=$($inst30.puerto_citas)`"`r`n" } else { '' }) +
        $(if ($inst30 -and $inst30.versiones) { "set `"CAUCE_E10_VERSIONES=$clon2\$($inst30.versiones -replace '/', '\')`"`r`n" } else { '' }) +
        "python `"$clon2\scripts\e14\e14.py`" %*`r`n"
    [IO.File]::WriteAllText((Join-Path $dest 'ejecutar.cmd'), $cmd, (New-Object Text.UTF8Encoding($false)))
    # E31.1: lo instalado (lanzador y configuración) usa SOLO los puertos de la candidata
    ComprobarPuertos $clon2 $dest
    Write-Host "`nInstalación nueva lista en $dest. Para usarla: $dest\ejecutar.cmd iniciar --real  ."
    exit 0
}

# ---------------------------------------------------------------- actualizar
if (-not $Lab -or -not $Clon) { Falla 'indique la instalación a actualizar: ACTUALIZAR_CANDIDATA.cmd <laboratorio> <clon de Network Engine>' }
if ($Destino) { Falla 'actualizar no admite -Destino (instalación nueva): nombre el laboratorio y el clon existentes' }
$lab = Ruta $Lab; $clon2 = Ruta $Clon
if (-not (Test-Path (Join-Path $lab 'estado.json'))) { Falla "$lab no es un laboratorio instalado (falta estado.json): para una instalación nueva use INSTALAR_CANDIDATA.cmd" }
if (-not (Test-Path (Join-Path $clon2 '.git'))) { Falla "$clon2 no es un clon de Network Engine" }
$estado = Get-Content -Raw -Encoding UTF8 (Join-Path $lab 'estado.json') | ConvertFrom-Json
$inst = $estado.resultados.instalacion.commits
# ¿instalación hecha por una «nueva» (tiene su perfil al lado) o la original del usuario?
$padre = Split-Path $lab -Parent; $perfilProp = Join-Path $padre 'perfil'
$propio = Test-Path (Join-Path $padre 'ejecutar.cmd')
$esDelUsuario = (Ruta $lab) -eq (Ruta (Join-Path $perfilReal 'cauce-lab-e14'))
$resp = if ($propio) { Join-Path $padre 'cauce-lab-e14-respaldos' } else { "$lab-respaldos" }
Write-Host "ACTUALIZACIÓN de una instalación EXISTENTE a la candidata $($commit.Substring(0,7))"
Write-Host "  laboratorio : $lab"; Write-Host "  clon        : $clon2"; Write-Host "  respaldos   : $resp"
Write-Host ("  instalado ahora: NE {0} · Monitor {1} · Forms {2}" -f "$($inst.network_engine)".Substring(0, 7), "$($inst.monitor)".Substring(0, 7), "$($inst.forms)".Substring(0, 7))
Write-Host ("  quedará       : NE {0} · Monitor {1} · Forms {2} · coordinador {3}" -f $commit.Substring(0, 7), $man.monitor.commit.Substring(0, 7), $man.forms.commit.Substring(0, 7), $man.coordinador_nodos.commit.Substring(0, 7))
Write-Host "  se hará: DETENER esta instalación, UN respaldo de sus datos, actualizar. Los datos se conservan; si falla, se restaura la anterior."
Write-Host ("  Forms aislado (C:\CauceConector): " + $(if ($esDelUsuario -and -not $propio) { 'se mantiene el de esta instalación' } else { 'NO se toca (esta no es la instalación original del usuario)' }))
if ($inst30 -and $propio) { ComprobarPuertosAntes -SinSockets }   # puede estar en marcha: se detiene después
if ($Simular) { Write-Host 'SIMULACIÓN: no se ha detenido ni cambiado nada.'; exit 0 }
if ($Confirmo -cne 'ACTUALIZAR') {
    if (-not [Environment]::UserInteractive) { Falla 'sin confirmación: pase -Confirmo ACTUALIZAR' 3 }
    $r = Read-Host 'Esto DETENDRÁ y ACTUALIZARÁ la instalación indicada. Escriba ACTUALIZAR (en mayúsculas) para continuar'
    if ($r -cne 'ACTUALIZAR') { Write-Host 'Cancelado: no se ha cambiado nada.'; exit 3 }
}
$perfil = if ($propio) { $perfilProp } else { $null }
Entorno $lab $resp $perfil ($esDelUsuario -and -not $propio) $clon2
PrepararClon $clon2
Write-Host '1/2 Deteniendo la instalación indicada…'; [void](E14 $clon2 @('detener'))
Write-Host '2/2 Actualizando (el propio instalador hace UN respaldo previo de los datos y restaura la anterior si falla)…'
$rc = E14 $clon2 @('instalar', '--esperado', $commit, '--sin-acceso')
if ($rc -ne 0) { Falla "la actualización terminó con código $rc (se restaura la anterior; hay un respaldo en $resp)" $rc }
Write-Host "`nActualizada. Inicie con: python `"$clon2\scripts\e14\e14.py`" iniciar --real  y compruebe con compatibilidad_e14.py."
exit 0
