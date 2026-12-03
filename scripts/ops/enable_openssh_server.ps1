<#
    Turn on the built-in OpenSSH Server on this Windows machine so the operator
    can connect to it over the LAN.

    USAGE (must be an ELEVATED PowerShell - right click -> Run as administrator):

        powershell -ExecutionPolicy Bypass -File .\enable_openssh_server.ps1

    Recommended: also authorize a public key so nobody has to type a password:

        powershell -ExecutionPolicy Bypass -File .\enable_openssh_server.ps1 `
            -PublicKey "ssh-ed25519 AAAA... operator@devpc"

    The script is idempotent (safe to run again). At the end it prints a small
    block of connection details to copy back to the operator.

    ASCII only on purpose: Windows PowerShell 5.1 misreads UTF-8 without BOM.
#>
[CmdletBinding()]
param(
    [string]$PublicKey = "",
    [int]$Port = 22,
    [switch]$AllowAnyRemoteAddress
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$msg) { Write-Host "[*] $msg" -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host "[+] $msg" -ForegroundColor Green }
function Write-Warn2([string]$msg){ Write-Host "[!] $msg" -ForegroundColor Yellow }
function Write-Fail([string]$msg) { Write-Host "[x] $msg" -ForegroundColor Red }

# ---------------------------------------------------------------- 0. preflight
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Fail "Not elevated. Close this window, then: Start -> type 'PowerShell' -> right click -> 'Run as administrator'."
    exit 1
}

$os = Get-CimInstance Win32_OperatingSystem
Write-Step ("Host : {0}" -f $env:COMPUTERNAME)
Write-Step ("OS   : {0} build {1}" -f $os.Caption, $os.BuildNumber)
Write-Step ("User : {0}" -f (whoami))

# ------------------------------------------------------- 1. install sshd (capability)
$cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' | Select-Object -First 1
if (-not $cap) {
    Write-Warn2 "OpenSSH.Server capability not listed; trying a GitHub install instead."
    $cap = $null
}

if ($cap -and $cap.State -eq 'Installed') {
    Write-Ok "OpenSSH Server capability is already installed."
} else {
    Write-Step "Installing OpenSSH Server (this may download from Windows Update)..."
    $installed = $false
    try {
        Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 -ErrorAction Stop | Out-Null
        $installed = $true
        Write-Ok "OpenSSH Server installed from the Windows capability store."
    } catch {
        Write-Warn2 ("Capability install failed: {0}" -f $_.Exception.Message)
    }

    if (-not $installed) {
        Write-Step "Falling back to the Win32-OpenSSH release from GitHub..."
        try {
            $url = 'https://github.com/PowerShell/Win32-OpenSSH/releases/download/v9.5.0.0p1-Beta/OpenSSH-Win64.zip'
            $zip = Join-Path $env:TEMP 'OpenSSH-Win64.zip'
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 120
            $dest = Join-Path $env:ProgramFiles 'OpenSSH'
            if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
            Expand-Archive -Path $zip -DestinationPath $env:ProgramFiles -Force
            Rename-Item -Path (Join-Path $env:ProgramFiles 'OpenSSH-Win64') -NewName 'OpenSSH' -ErrorAction SilentlyContinue
            & (Join-Path $dest 'Install-sshd.ps1')
            Write-Ok "Win32-OpenSSH installed to $dest."
        } catch {
            Write-Fail "Could not install OpenSSH Server automatically."
            Write-Fail ("Reason: {0}" -f $_.Exception.Message)
            Write-Fail "Manual route: Settings -> System -> Optional features -> Add a feature -> 'OpenSSH Server', then re-run this script."
            exit 2
        }
    }
}

# ------------------------------------------------------------- 2. service + port
Write-Step "Configuring the sshd service..."
Set-Service -Name sshd -StartupType Automatic
Start-Service sshd
$svc = Get-Service sshd
Write-Ok ("sshd: status={0} start={1}" -f $svc.Status, $svc.StartType)

$sshdConfig = Join-Path $env:ProgramData 'ssh\sshd_config'
if ($Port -ne 22) {
    Write-Step "Setting sshd to listen on port $Port ..."
    $cfgText = Get-Content -LiteralPath $sshdConfig -Raw
    if ($cfgText -match '(?m)^\s*#?\s*Port\s+\d+') {
        $cfgText = [regex]::Replace($cfgText, '(?m)^\s*#?\s*Port\s+\d+', "Port $Port")
    } else {
        $cfgText = "Port $Port`r`n" + $cfgText
    }
    Set-Content -LiteralPath $sshdConfig -Value $cfgText -Encoding ascii
    Restart-Service sshd
    Write-Ok "sshd now listens on $Port."
}

$cfg = Get-Content -LiteralPath $sshdConfig -Raw
if ($cfg -notmatch '(?im)^\s*PubkeyAuthentication\s+no') {
    if ($cfg -notmatch '(?im)^\s*PubkeyAuthentication\s+yes') {
        Add-Content -LiteralPath $sshdConfig -Value "`r`nPubkeyAuthentication yes" -Encoding ascii
    }
}
if ($cfg -match '(?im)^\s*PasswordAuthentication\s+no') {
    Write-Warn2 "sshd_config currently says 'PasswordAuthentication no' - password login will be refused."
    Write-Warn2 "If that was not intentional, set it to 'yes' in $sshdConfig and restart sshd."
}

# ---------------------------------------------------------- 3. default shell = PS
Write-Step "Making PowerShell the default shell for SSH sessions..."
New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShell `
    -Value "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -PropertyType String -Force | Out-Null
New-ItemProperty -Path 'HKLM:\SOFTWARE\OpenSSH' -Name DefaultShellCommandOption `
    -Value '-c' -PropertyType String -Force | Out-Null
Write-Ok "SSH sessions will start PowerShell."

# ------------------------------------------------------------- 4. firewall rule
if (-not $AllowAnyRemoteAddress) {
    $remoteScope = 'LocalSubnet'
} else {
    $remoteScope = 'Any'
}

$ruleName = 'OpenSSH-Server-In-TCP'
$rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
if ($rule) {
    Write-Step "Firewall rule '$ruleName' exists; updating scope and port."
    Set-NetFirewallRule -Name $ruleName -Enabled True -Direction Inbound -Action Allow -Profile Any
    Set-NetFirewallPortFilter -Protocol TCP -LocalPort $Port -AssociatedNetFirewallRule (Get-NetFirewallRule -Name $ruleName) | Out-Null
    Set-NetFirewallAddressFilter -RemoteAddress $remoteScope -AssociatedNetFirewallRule (Get-NetFirewallRule -Name $ruleName) | Out-Null
} else {
    Write-Step "Creating firewall rule '$ruleName' (scope: $remoteScope, port: $Port)."
    New-NetFirewallRule -Name $ruleName -DisplayName 'OpenSSH Server (sshd)' `
        -Enabled True -Direction Inbound -Protocol TCP -Action Allow `
        -LocalPort $Port -Profile Any -RemoteAddress $remoteScope | Out-Null
}
Write-Ok "Inbound TCP $Port allowed from $remoteScope."

# ------------------------------------------------------ 5. optional public key
if ($PublicKey -and $PublicKey.Trim().Length -gt 0) {
    Write-Step "Authorizing the supplied public key..."
    $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $isAdminUser = (whoami /groups | Select-String -SimpleMatch 'S-1-5-32-544') -ne $null

    if ($isAdminUser) {
        $keyFile = Join-Path $env:ProgramData 'ssh\administrators_authorized_keys'
        Write-Step "Admin account -> writing to $keyFile"
    } else {
        $keyFile = Join-Path $env:USERPROFILE '.ssh\authorized_keys'
        Write-Step "Standard account -> writing to $keyFile"
    }

    $keyDir = Split-Path -Parent $keyFile
    if (-not (Test-Path $keyDir)) { New-Item -ItemType Directory -Path $keyDir -Force | Out-Null }

    $existing = @()
    if (Test-Path $keyFile) { $existing = Get-Content -LiteralPath $keyFile }
    if ($existing -notcontains $PublicKey.Trim()) {
        Add-Content -LiteralPath $keyFile -Value $PublicKey.Trim() -Encoding ascii
    }

    if ($isAdminUser) {
        & icacls.exe $keyFile /inheritance:r /grant 'Administrators:F' /grant 'SYSTEM:F' | Out-Null
    } else {
        & icacls.exe $keyFile /inheritance:r /grant ("{0}:F" -f $env:USERNAME) | Out-Null
    }
    Write-Ok "Public key added ($keyFile)."
} elseif ($cap) {
    Write-Step "No -PublicKey supplied; leaving password authentication as the way in."
}

# ------------------------------------------------------------ 6. diagnostics
Write-Step "Collecting diagnostics..."

$listen = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listen) {
    Write-Ok ("Port {0} is listening ({1} entries)." -f $Port, @($listen).Count)
} else {
    Write-Warn2 ("Port {0} is NOT listening yet - check 'Get-Service sshd'." -f $Port)
}

$lanIps = Get-NetIPAddress -AddressFamily IPv4 |
    Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } |
    Select-Object -ExpandProperty IPAddress -Unique

$pyLines = @()
foreach ($probe in @('py -3.14 -V', 'py -V', 'python -V')) {
    try {
        $out = (& cmd /c "$probe 2>&1") -join ' '
        if ($out -match 'Python \d') { $pyLines += ("{0}  ->  {1}" -f $probe, $out.Trim()) }
    } catch { }
}
if ($pyLines.Count -eq 0) {
    $pyLines += 'no python found on PATH (install Python 3.12+ before deploying)'
}

$disk = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Name -eq 'C' }
$freeGb = if ($disk) { [math]::Round($disk.Free / 1GB, 1) } else { 0 }
$ramGb = [math]::Round($os.TotalVisibleMemorySize / 1MB, 1)
$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name

$shortUser = $env:USERNAME

# ---------------------------------------------------------------- 7. summary
Write-Host ''
Write-Host '============================================================' -ForegroundColor White
Write-Host ' Connection details - copy this block back to the operator'    -ForegroundColor White
Write-Host '============================================================' -ForegroundColor White
Write-Host ("HOST     = {0}" -f ($lanIps -join ','))
Write-Host ("PORT     = {0}" -f $Port)
Write-Host ("USER     = {0}" -f $shortUser)
Write-Host ("HOSTNAME = {0}" -f $env:COMPUTERNAME)
Write-Host ("CPU      = {0}" -f $cpu)
Write-Host ("RAM_GB   = {0}" -f $ramGb)
Write-Host ("DISK_C_GB= {0}" -f $freeGb)
Write-Host ("PYTHON   = {0}" -f ($pyLines -join ' | '))
Write-Host ("SSHD     = {0}" -f (Get-Service sshd).Status)
Write-Host ("AUTH     = {0}" -f $(if ($PublicKey) { 'password + key' } else { 'password' }))
Write-Host '------------------------------------------------------------' -ForegroundColor White
Write-Host ' From this machine, test with:' -ForegroundColor White
foreach ($ip in $lanIps) { Write-Host ("   ssh {0}@{1}" -f $shortUser, $ip) -ForegroundColor White }
Write-Host '============================================================' -ForegroundColor White
