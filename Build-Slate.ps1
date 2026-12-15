<#
.SYNOPSIS
  Builds slate.iso from Windows: WSL Debian does the Linux part, this script does the rest.

.DESCRIPTION
  1. Makes sure WSL 2 and a Debian 13 (trixie) distro are ready (installs them if needed).
  2. Copies slate-shell and slate-live into the Linux filesystem (live-build can't work under /mnt/c).
  3. Runs slate-live/build.sh as root inside WSL.
  4. Copies slate.iso and build.log back to .\out
  5. Optionally boots the ISO in a Hyper-V VM (-TestVM) and/or opens Rufus to write a USB stick (-Usb).

  Put this script in the folder that holds slate-shell and slate-live (the v0.3 zip's "slate" folder).

.EXAMPLE
  .\Build-Slate.ps1                    # build only
  .\Build-Slate.ps1 -TestVM            # build, then boot it in Hyper-V
  .\Build-Slate.ps1 -SkipBuild -Usb    # reuse the last ISO, open Rufus
#>
[CmdletBinding()]
param(
  [string]$Source = '',                      # folder containing slate-shell and slate-live (default: this script's folder)
  [string]$Distro = 'Debian',                # WSL distro used for building
  [string]$OutDir = '',                      # default: .\out next to this script
  [switch]$TestVM,                           # create/refresh Hyper-V VM "Slate-Test" and boot the ISO
  [switch]$Usb,                              # download Rufus (portable) and open it with the ISO selected
  [switch]$SkipBuild,                        # reuse out\slate.iso
  [switch]$CleanCache,                       # throw away cached Electron + Debian packages and rebuild from scratch
  [switch]$Yes                               # answer yes to prompts (e.g. upgrading the distro to trixie)
)

$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 leaves $PSScriptRoot empty in param defaults when started with -File
# (as the Administrator relaunch does), so work the defaults out here instead.
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Source) { $Source = $here }
if (-not $OutDir) { $OutDir = Join-Path $here 'out' }
$env:WSL_UTF8 = '1'                          # make wsl.exe print UTF-8 instead of UTF-16
$VMName = 'Slate-Test'
$LinuxRoot = '/root/slate'

function Step($msg)  { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Info($msg)  { Write-Host "    $msg" }
function Warn($msg)  { Write-Host "    $msg" -ForegroundColor Yellow }
function Fail($msg)  { Write-Host "`nERROR: $msg" -ForegroundColor Red; exit 1 }
function Test-Admin  { ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) }
function Confirm-Step($q) {
  if ($Yes) { return $true }
  return ((Read-Host "$q [y/N]") -match '^(y|yes)$')
}
function Get-Lines([object[]]$lines) { @($lines | ForEach-Object { ("$_" -replace "`0", '').Trim() } | Where-Object { $_ }) }
function To-LinuxPath([string]$p) {
  $full = (Resolve-Path $p).Path
  if ($full -notmatch '^([A-Za-z]):\\') { Fail "Source must be on a local drive (got $full)." }
  '/mnt/' + $Matches[1].ToLower() + '/' + ($full.Substring(3) -replace '\\', '/')
}
function Sh-Quote([string]$s) { "'" + ($s -replace "'", "'\''") + "'" }   # single-quote for bash
function Wsl([string]$cmd) {
  # Runs a bash command as root in the build distro, streaming output. Throws on failure.
  & wsl.exe -d $Distro -u root --exec bash -lc $cmd
  if ($LASTEXITCODE -ne 0) { throw "WSL command failed (exit $LASTEXITCODE)" }
}
function Wsl-Out([string]$cmd) { Get-Lines (& wsl.exe -d $Distro -u root --exec bash -lc $cmd 2>$null) }

# ---------------------------------------------------------------- admin, only when needed
$wslReady = $false
& wsl.exe --status *> $null
if ($LASTEXITCODE -eq 0) { $wslReady = $true }

if ((-not $wslReady -or $TestVM) -and -not (Test-Admin)) {
  Step 'Restarting as Administrator (needed to install WSL or manage Hyper-V)'
  $argList = @('-NoProfile', '-NoExit', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Source', "`"$Source`"", '-OutDir', "`"$OutDir`"")
  foreach ($kv in $PSBoundParameters.GetEnumerator()) {
    if ($kv.Key -in 'Source', 'OutDir') { continue }
    if ($kv.Value -is [switch]) { if ($kv.Value) { $argList += "-$($kv.Key)" } }
    else { $argList += "-$($kv.Key)"; $argList += "`"$($kv.Value)`"" }
  }
  Start-Process powershell.exe -Verb RunAs -ArgumentList $argList
  exit
}

$timer = [Diagnostics.Stopwatch]::StartNew()
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$iso = Join-Path $OutDir 'slate.iso'

if (-not $SkipBuild) {
  # ---------------------------------------------------------------- source check
  Step 'Checking the Slate source'
  foreach ($f in 'slate-shell\main.js', 'slate-shell\renderer\index.html', 'slate-live\build.sh', 'slate-live\auto\config') {
    if (-not (Test-Path (Join-Path $Source $f))) { Fail "Missing $f under $Source. Put this script in the folder that holds slate-shell and slate-live." }
  }
  Info "Source: $Source"
  $freeGB = [math]::Round((Get-PSDrive ($env:SystemDrive.TrimEnd(':'))).Free / 1GB, 1)
  if ($freeGB -lt 12) { Warn "Only $freeGB GB free on $env:SystemDrive. The build needs roughly 5-10 GB inside WSL." }

  # ---------------------------------------------------------------- WSL
  Step 'Checking WSL'
  if (-not $wslReady) {
    Info 'WSL is not installed. Installing it now...'
    & wsl.exe --install --no-distribution
    Warn 'WSL was installed. Restart Windows, then run this script again.'
    exit 0
  }

  $distros = Get-Lines (& wsl.exe -l -q)
  if ($distros -notcontains $Distro) {
    Step "Installing the $Distro WSL distro"
    Warn 'A Debian setup will ask you to pick a username and password (any will do).'
    Warn 'When you see the Linux prompt, type  exit  and this script carries on.'
    & wsl.exe --install -d $Distro
    $distros = Get-Lines (& wsl.exe -l -q)
    if ($distros -notcontains $Distro) { Fail "$Distro didn't install. Try  wsl --install -d $Distro  by hand, then rerun." }
  }

  $verLine = Get-Lines (& wsl.exe -l -v) | Where-Object { ($_ -replace '^\*\s*', '') -match "^$([regex]::Escape($Distro))\s" }
  if ($verLine -match '\s1$') {
    Info "$Distro runs under WSL 1. Converting it to WSL 2 (needed for the chroot build)..."
    & wsl.exe --set-version $Distro 2
  }

  $codename = (Wsl-Out '. /etc/os-release; echo $VERSION_CODENAME') | Select-Object -Last 1
  Info "$Distro release: $codename"
  if ($codename -ne 'trixie') {
    Warn "Slate builds on Debian 13 (trixie); this distro is '$codename'."
    if ($codename -eq 'bookworm' -and (Confirm-Step "Upgrade the $Distro WSL distro to trixie now? (takes a few minutes; affects anything else you use it for)")) {
      Wsl "sed -i 's/bookworm/trixie/g' /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources 2>/dev/null; apt-get update && DEBIAN_FRONTEND=noninteractive apt-get -y -o Dpkg::Options::=--force-confnew full-upgrade"
    } else {
      Fail "Use a trixie distro: run with -Distro <name>, or let this script upgrade a bookworm one."
    }
  }

  # ---------------------------------------------------------------- copy into Linux
  Step "Copying the project into WSL ($LinuxRoot)"
  $src = Sh-Quote (To-LinuxPath $Source)
  $keep = if ($CleanCache) { '' } else { "! -name .cache ! -name cache" }
  # One line, no double quotes: Windows PowerShell 5.1 mangles those when calling wsl.exe
  $copy = @(
    "mkdir -p $LinuxRoot/slate-live",
    "rm -rf $LinuxRoot/slate-shell",
    "find $LinuxRoot/slate-live -mindepth 1 -maxdepth 1 $keep -exec rm -rf {} +",
    "tar -C $src --exclude=node_modules --exclude=package-lock.json --exclude=out -cf - slate-shell slate-live | tar -C $LinuxRoot -xf -",
    # Windows editors and git can add CRLF line endings, which break shell scripts
    "{ grep -rIl `$'\r' $LinuxRoot/slate-live $LinuxRoot/slate-shell --exclude-dir=.cache --exclude-dir=cache || true; } | xargs -r sed -i 's/\r`$//'",
    "chmod +x $LinuxRoot/slate-live/build.sh $LinuxRoot/slate-live/auto/config",
    "echo copied"
  ) -join ' && '
  Wsl $copy

  # ---------------------------------------------------------------- build
  Step 'Building slate.iso (15-40 minutes the first time, faster after)'
  $buildOk = $true
  try { Wsl "cd $LinuxRoot/slate-live && bash ./build.sh" } catch { $buildOk = $false }

  $outLinux = Sh-Quote (To-LinuxPath $OutDir)
  & wsl.exe -d $Distro -u root --exec bash -lc "cp -f $LinuxRoot/slate-live/build.log $outLinux/ 2>/dev/null"
  if (-not $buildOk) { Fail "The build failed. The log is at $OutDir\build.log (the last 40 lines show the cause)." }

  Step 'Copying slate.iso to Windows'
  Wsl "cp -f $LinuxRoot/slate-live/slate.iso $outLinux/"
}

if (-not (Test-Path $iso)) { Fail "No ISO at $iso. Run without -SkipBuild first." }
$sizeMB = [math]::Round((Get-Item $iso).Length / 1MB)
Info "ISO: $iso ($sizeMB MB)"
$hash = (Get-FileHash $iso -Algorithm SHA256).Hash.ToLower()
Set-Content -Path (Join-Path $OutDir 'SHA256SUMS') -Value "$hash  slate.iso" -Encoding Ascii
Info "SHA-256: $hash  (saved to out\SHA256SUMS)"

# ---------------------------------------------------------------- Hyper-V test VM
if ($TestVM) {
  Step "Booting the ISO in Hyper-V VM '$VMName'"
  if (-not (Get-Command New-VM -ErrorAction SilentlyContinue)) {
    Warn 'Hyper-V is not enabled. Enable it with (then restart):'
    Warn '  Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All'
  } else {
    $old = Get-VM -Name $VMName -ErrorAction SilentlyContinue
    if ($old) {
      if ($old.HardDrives.Count -gt 0) { Fail "A VM named '$VMName' with a disk already exists and isn't this script's. Rename or remove it first." }
      Info 'Replacing the previous test VM (it has no disk, nothing is lost)'
      Stop-VM -Name $VMName -TurnOff -Force -ErrorAction SilentlyContinue
      Remove-VM -Name $VMName -Force
    }
    $switch = (Get-VMSwitch -Name 'Default Switch' -ErrorAction SilentlyContinue)
    $vm = New-VM -Name $VMName -Generation 2 -MemoryStartupBytes 4GB -NoVHD
    if ($switch) { Connect-VMNetworkAdapter -VMName $VMName -SwitchName 'Default Switch' } else { Warn "No 'Default Switch': the VM will boot without network." }
    Set-VMProcessor -VMName $VMName -Count 2
    Set-VMMemory -VMName $VMName -DynamicMemoryEnabled $false
    $dvd = Add-VMDvdDrive -VMName $VMName -Path $iso -Passthru
    Set-VMFirmware -VMName $VMName -FirstBootDevice $dvd -EnableSecureBoot On -SecureBootTemplate MicrosoftUEFICertificateAuthority
    try { Set-VMVideo -VMName $VMName -HorizontalResolution 1600 -VerticalResolution 900 -ResolutionType Single } catch { }
    Start-VM -Name $VMName
    Start-Process vmconnect.exe -ArgumentList 'localhost', $VMName
    Info 'VM started. The Slate desktop should appear within about a minute.'
  }
}

# ---------------------------------------------------------------- USB stick via Rufus
if ($Usb) {
  Step 'Opening Rufus to write the USB stick'
  $toolDir = Join-Path $env:LOCALAPPDATA 'Slate'
  $rufus = Join-Path $toolDir 'rufus.exe'
  if (-not (Test-Path $rufus)) {
    New-Item -ItemType Directory -Force -Path $toolDir | Out-Null
    Info 'Downloading Rufus (portable) from its official GitHub releases...'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $rel = Invoke-RestMethod 'https://api.github.com/repos/pbatard/rufus/releases/latest' -Headers @{ 'User-Agent' = 'Build-Slate' }
    $asset = $rel.assets | Where-Object { $_.name -match '^rufus-[\d.]+p\.exe$' } | Select-Object -First 1
    if (-not $asset) { $asset = $rel.assets | Where-Object { $_.name -match '^rufus-[\d.]+\.exe$' } | Select-Object -First 1 }
    if (-not $asset) { Fail 'Could not find the Rufus download. Get it from https://rufus.ie and open slate.iso with it.' }
    Invoke-WebRequest $asset.browser_download_url -OutFile $rufus -UseBasicParsing
    Info "Saved $($asset.name)"
  }
  Warn 'In Rufus: pick your USB stick under "Device", click START, and choose "Write in ISO Image mode".'
  Warn 'That keeps the stick FAT32, so slate\config.json stays editable. Rufus erases the stick.'
  Start-Process $rufus -ArgumentList '-i', "`"$iso`""
}

$timer.Stop()
Step ("Done in {0:mm\:ss}" -f $timer.Elapsed)
Info "ISO:  $iso"
if (Test-Path (Join-Path $OutDir 'build.log')) { Info "Log:  $(Join-Path $OutDir 'build.log')" }
if (-not $TestVM -and -not $Usb) { Info 'Next: .\Build-Slate.ps1 -SkipBuild -TestVM   (try it in a VM)   or   -SkipBuild -Usb   (write a stick)' }
