param(
    [Parameter(Mandatory=$true)][string]$TargetRoot,
    [switch]$DryRun,
    [int]$TimeoutSeconds = 8
)
# 双击快捷方式时，旧版本的宿主还占着单例互斥，新版本根本起不来，
# 用户看到的永远是那个旧进程。这里在启动新实例之前把不同版本的宿主停掉。
$ErrorActionPreference = 'Stop'
$target = [IO.Path]::GetFullPath($TargetRoot).TrimEnd('\')
$wanted = Split-Path $target -Leaf
$sessionId = (Get-Process -Id $PID).SessionId

$running = New-Object System.Collections.Generic.List[object]
# 两种启动方式都要认：快捷方式直接跑 app\Pet.ps1，Start.vbs/Start.cmd 跑安装目录下的 Launch.ps1。
$hostPattern = '(?i)WbPetScript\\([^\\"]+)\\(?:app\\Pet\.ps1|Launch\.ps1)'
foreach ($proc in @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue)) {
    if ($proc.ProcessId -eq $PID -or $proc.SessionId -ne $sessionId) { continue }
    $cmd = [string]$proc.CommandLine
    if (-not $cmd) { continue }
    if ($cmd -match $hostPattern) {
        $running.Add([pscustomobject]@{ Id = [int]$proc.ProcessId; Version = $Matches[1]; CommandLine = $cmd })
    }
}

$stale = @($running | Where-Object { $_.Version -ne $wanted })
if ($stale.Count -eq 0) {
    if ($running.Count -gt 0) { Write-Output ('current ' + $wanted) } else { Write-Output 'none' }
    return
}

foreach ($item in $stale) {
    if ($DryRun) {
        Write-Output ('would stop ' + $item.Version + ' pid ' + $item.Id)
        continue
    }
    Write-Output ('stopping ' + $item.Version + ' pid ' + $item.Id)
    try { Stop-Process -Id $item.Id -Force -ErrorAction Stop } catch { }
}

if ($DryRun) { return }

# 等旧宿主和它拉起的采集器真正退出：worker 每 0.8 秒查一次父进程，
# 宿主没了才自己退，端口释放后新实例才拿得到。
$stalePattern = '(?i)WbPetScript\\((' + (($stale | ForEach-Object { [regex]::Escape($_.Version) } | Select-Object -Unique) -join '|') + '))\\(?:app\\(?:Pet\.ps1|worker\.py)|Launch\.ps1)'
$deadline = [DateTime]::Now.AddSeconds($TimeoutSeconds)
while ([DateTime]::Now -lt $deadline) {
    $left = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine -match $stalePattern })
    if ($left.Count -eq 0) { break }
    Start-Sleep -Milliseconds 200
}
Write-Output ('stopped ' + ($stale.Version -join ', '))
