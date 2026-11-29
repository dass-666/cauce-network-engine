<#
 Cauce E13 · Preparación del aislamiento del conector (UNA sola sesión de administrador).
 Lo único que pide a la persona: aceptar la elevación (UAC) y escribir DOS veces la contraseña de la cuenta nueva.

 Qué hace, en este orden (cada paso se salta si ya está hecho, así que se puede repetir sin daño):
   1. Python 3.13.17 para TODOS los usuarios en C:\Program Files\Python313, desde el instalador oficial ya descargado
      (se comprueba la firma de la Python Software Foundation y su SHA-256). No toca el Python que ya existe, no cambia
      el PATH, no asocia archivos y no instala el lanzador «py».
   2. Cuenta local «cauce_conector»: sin privilegios (solo grupo Usuarios), oculta en la pantalla de inicio, contraseña
      que escribe la persona. La contraseña se guarda CIFRADA con DPAPI de la cuenta MSIGF (solo MSIGF en este equipo la
      puede descifrar) en ...\cauce-lab-e13\datos\claves\conector.dpapi. No se muestra ni se escribe en claro.
   3. Carpeta propia del conector C:\CauceConector (sin herencia): la cuenta solo LEE su código y solo ESCRIBE en
      C:\CauceConector\trabajo.
   4. Restricciones ESPECÍFICAS para esa cuenta (una entrada «Denegar» solo para cauce_conector) en las carpetas de C:\ y
      D:\ que tienen datos de Cauce, Jarvis o respaldos y que hoy dan acceso amplio a cualquier cuenta. No se cambia
      ningún permiso de otras cuentas ni de la unidad, y no se toca ninguna carpeta de juegos o del sistema.
   5. Cortafuegos: la cuenta no puede salir a la red (solo 127.0.0.1).
   6. Arranca el servicio «Inicio de sesión secundario» (seclogon), necesario para lanzar procesos como otra cuenta.
 Registro: ...\cauce-lab-e13\aislamiento\preparar_admin.log (sin contraseñas).
 Reversión: ver REVERTIR_AISLAMIENTO_E13.ps1.
#>
#Requires -RunAsAdministrator
param([string]$Cuenta = "cauce_conector")
$ErrorActionPreference = "Stop"
$Usuario = "MSIGF"
$Perfil = "C:\Users\$Usuario"
$Base = "$Perfil\Cauce-AI-Center\cauce-lab-e13\aislamiento"
$Instalador = "$Base\descargas\python-3.13.17-amd64.exe"
$Sha = "5da012101ba2e17113a9a1cd901e9ce1441086f2b7ecb5de06ec94163899a190"
$Clave = "$Perfil\cauce-lab-e13\datos\claves\conector.dpapi"
$Raiz = "C:\CauceConector"
Start-Transcript -Path "$Base\preparar_admin.log" -Append | Out-Null
function Paso($t) { Write-Host ""; Write-Host "== $t" -ForegroundColor Cyan }
try {
    # 1. Python para todos los usuarios ------------------------------------------------------------------
    Paso "1. Python 3.13.17 para todos los usuarios"
    if (Test-Path "C:\Program Files\Python313\python.exe") { Write-Host "Ya instalado." }
    else {
        $f = Get-AuthenticodeSignature $Instalador
        if ($f.Status -ne "Valid" -or $f.SignerCertificate.Subject -notmatch "O=Python Software Foundation") { throw "Firma del instalador no válida" }
        if ((Get-FileHash $Instalador -Algorithm SHA256).Hash.ToLower() -ne $Sha) { throw "SHA-256 del instalador distinto del descargado" }
        $a = '/quiet InstallAllUsers=1 TargetDir="C:\Program Files\Python313" PrependPath=0 AssociateFiles=0 Shortcuts=0 ' +
             'Include_launcher=0 InstallLauncherAllUsers=0 Include_test=0 Include_doc=0 Include_tcltk=0'
        $p = Start-Process $Instalador -ArgumentList $a -Wait -PassThru
        if ($p.ExitCode -ne 0) { throw "El instalador de Python terminó con código $($p.ExitCode)" }
        & "C:\Program Files\Python313\python.exe" --version
    }

    # 2. Cuenta del conector -----------------------------------------------------------------------------
    Paso "2. Cuenta $Cuenta"
    if (Get-LocalUser -Name $Cuenta -ErrorAction SilentlyContinue) { Write-Host "Ya existe: no se cambia su contraseña." }
    else {
        do {
            $c1 = Read-Host -AsSecureString "Escribe la contraseña NUEVA de $Cuenta (mínimo 14 caracteres; no se muestra)"
            $c2 = Read-Host -AsSecureString "Repítela"
            $t1 = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($c1))
            $t2 = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($c2))
            $ok = ($t1 -ceq $t2) -and $t1.Length -ge 14
            if (-not $ok) { Write-Host "No coinciden o es demasiado corta. Otra vez." -ForegroundColor Yellow }
        } until ($ok)
        New-LocalUser -Name $Cuenta -Password $c1 -PasswordNeverExpires -AccountNeverExpires `
            -Description "Cauce: conector Forms aislado, sin privilegios" | Out-Null
        Add-LocalGroupMember -SID "S-1-5-32-545" -Member $Cuenta
        $reg = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList"
        New-Item -Path $reg -Force | Out-Null
        New-ItemProperty -Path $reg -Name $Cuenta -Value 0 -PropertyType DWord -Force | Out-Null
        # contraseña cifrada con DPAPI de MSIGF (este proceso es MSIGF elevado): la lee Monitor, nunca en el .env
        Add-Type -AssemblyName System.Security
        $cif = [Security.Cryptography.ProtectedData]::Protect([Text.Encoding]::UTF8.GetBytes($t1),
               [Text.Encoding]::UTF8.GetBytes("cauce-cuenta-conector-v1"), [Security.Cryptography.DataProtectionScope]::CurrentUser)
        New-Item -ItemType Directory -Force -Path (Split-Path $Clave) | Out-Null
        [IO.File]::WriteAllBytes($Clave, $cif)
        $t1 = $null; $t2 = $null; [GC]::Collect()
        Write-Host "Cuenta creada y contraseña guardada cifrada."
    }
    $admins = (Get-LocalGroupMember -SID "S-1-5-32-544" | ForEach-Object { $_.Name.Split("\")[-1] })
    if ($admins -contains $Cuenta) { throw "$Cuenta NO puede ser administradora" }

    # 3. Carpeta propia del conector ---------------------------------------------------------------------
    Paso "3. Carpeta $Raiz"
    New-Item -ItemType Directory -Force -Path "$Raiz\trabajo" | Out-Null
    icacls $Raiz /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "${Usuario}:(OI)(CI)F" "${Cuenta}:(OI)(CI)RX" | Out-Null
    icacls "$Raiz\trabajo" /grant:r "${Cuenta}:(OI)(CI)M" | Out-Null
    icacls $Raiz

    # 4. Restricciones específicas para la cuenta ---------------------------------------------------------
    Paso "4. Denegar a $Cuenta las carpetas con datos de Cauce, Jarvis o respaldos"
    $patron = '^(cauce|jarvis|bandejacauce|caucediario|tailscale-backups|movidos_desde_c|laboratorio-privado|motor-monitoreo|ai_choir|compago|csi|docker|wsl|nueva carpeta|microsoft|tmp|onedrivetemp)'
    $objetivos = @()
    foreach ($u in "C:\", "D:\") {
        if (Test-Path $u) {
            $objetivos += Get-ChildItem $u -Directory -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -match $patron } |
                          Select-Object -ExpandProperty FullName
        }
    }
    # solo las que HOY dan acceso amplio: las que ya están cerradas (C:\cauce-msi, respaldos...) no se tocan
    $amplio = "(Usuarios autentificados|Usuarios autenticados|BUILTIN\\Usuarios|Todos|Authenticated Users|BUILTIN\\Users|Everyone)"
    # Guardian, B1 y Jarvis Personal no se tocan (restricción vigente): quedan anotados como exposición pendiente
    $objetivos = @($objetivos | Where-Object { (Split-Path $_ -Leaf) -notmatch 'guardian|-b1-|personal' } |
                   Where-Object { (icacls $_ 2>&1 | Out-String) -match $amplio })
    Write-Host "  carpetas con acceso amplio y datos de Cauce/Jarvis: $($objetivos.Count)"
    foreach ($o in $objetivos) {
        icacls $o /deny "${Cuenta}:(OI)(CI)F" /c /q | Out-Null
        Write-Host "  denegado a ${Cuenta}: $o"
    }

    # 5. Cortafuegos -------------------------------------------------------------------------------------
    Paso "5. Cortafuegos: $Cuenta sin red (salvo 127.0.0.1)"
    $sid = (Get-LocalUser -Name $Cuenta).SID.Value
    $sddl = "D:(A;;CC;;;$sid)"
    Get-NetFirewallRule -DisplayName "cauce-conector-sin-red*" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName "cauce-conector-sin-red-v4" -Direction Outbound -Action Block -LocalUser $sddl `
        -RemoteAddress "0.0.0.0-126.255.255.255", "128.0.0.0-255.255.255.255" | Out-Null
    New-NetFirewallRule -DisplayName "cauce-conector-sin-red-v6" -Direction Outbound -Action Block -LocalUser $sddl `
        -RemoteAddress "::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff" | Out-Null
    Write-Host "Reglas creadas."

    # 6. seclogon ----------------------------------------------------------------------------------------
    Paso "6. Servicio de inicio de sesión secundario"
    Start-Service seclogon
    (Get-Service seclogon).Status

    Write-Host ""; Write-Host "LISTO. Ya puedes cerrar esta ventana; Claude sigue con las pruebas A1–A11." -ForegroundColor Green
} catch {
    Write-Host ""; Write-Host "SE DETUVO: $($_.Exception.Message)" -ForegroundColor Red
} finally {
    Stop-Transcript | Out-Null
    Read-Host "Pulsa Enter para cerrar"
}
