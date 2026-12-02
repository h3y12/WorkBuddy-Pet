param(
    [string]$Python,
    [string]$DataRoot,
    [string]$ConfigPath,
    [string]$Snapshot,
    [switch]$Smoke,
    [switch]$Stay
)
$ErrorActionPreference = 'Stop'
$script:canWriteTestConfig = $PSBoundParameters.ContainsKey('ConfigPath')
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Windows.Forms, System.Drawing
$script:version = '0.3.7-script'
if (-not $Python) { $Python = Join-Path (Split-Path $PSScriptRoot -Parent) 'runtime\pythonw.exe' }
if (-not $DataRoot) { $DataRoot = Join-Path $env:LOCALAPPDATA 'WbPet' }
if (-not $ConfigPath) { $ConfigPath = Join-Path ([Environment]::GetFolderPath('ApplicationData')) 'WbPet\config.json' }
$script:dataRoot = $DataRoot
$script:configPath = $ConfigPath
$script:statePath = Join-Path $DataRoot 'state.json'
$script:worker = $null
$script:tray = $null
$script:settings = $null
$script:timer = $null
$script:mutex = $null
$script:ui = @{}
$script:cfg = [ordered]@{Left=0.0;Top=0.0;HasPosition=$false;PetScale=1.0;FontSize=11.0;PanelOpacity=95.0;Topmost=$true;ShowPanel=$true;LaunchWorkBuddy=$true;AutoHide=$true;AutoHideMinutes=30}
$script:lastSeq = $null
$script:lastPending = 0
$script:doneUntil = [DateTime]::MinValue
$script:lastProcessCheck = [DateTime]::MinValue
$script:lastWorkerAttempt = [DateTime]::MinValue
$script:hasSeenWorkBuddy = $false
$script:misses = 0
$script:kind = 'offline'
$script:lastError = ''
$script:graceUntil = [DateTime]::Now.AddMinutes(2)
$script:autoActivity = [DateTime]::Now
$script:autoPrevStatus = ''
$script:autoPrevPending = 0
$script:autoPrevTask = ''
$script:autoPrevRequest = ''

function Field($object, [string]$name, $default = $null) {
    if ($null -eq $object) { return $default }
    $property = $object.PSObject.Properties[$name]
    if ($null -eq $property -or $null -eq $property.Value) { return $default }
    return $property.Value
}
function Save-Configuration {
    try {
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($script:configPath)) | Out-Null
        $temporary = $script:configPath + '.script.tmp'
        [IO.File]::WriteAllText($temporary, ($script:cfg | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $script:configPath) {
            [IO.File]::Replace($temporary, $script:configPath, ($script:configPath+'.previous.json'), $true)
        } else { [IO.File]::Move($temporary, $script:configPath) }
    } catch {
        $problem='设置保存失败：' + $_.Exception.Message
        if ($script:lastError -ne $problem) { Notify '桌宠设置未保存' $problem }
        $script:lastError=$problem
    }
}
function Stop-Animation {
    $script:ui.BodyShift.BeginAnimation([System.Windows.Media.TranslateTransform]::YProperty, $null)
    foreach ($name in @('Dot1','Dot2','Dot3')) {
        $script:ui[$name].BeginAnimation([System.Windows.UIElement]::OpacityProperty, $null)
    }
}
function Apply-Animation {
    Stop-Animation
    if (-not $script:window.IsVisible -or -not [System.Windows.SystemParameters]::ClientAreaAnimation) { return }
    $motion = [System.Windows.Media.Animation.DoubleAnimation]::new(-2.0, 1.5, [System.Windows.Duration]::new([TimeSpan]::FromSeconds(1.8)))
    $motion.AutoReverse = $true
    $motion.RepeatBehavior = [System.Windows.Media.Animation.RepeatBehavior]::Forever
    [System.Windows.Media.Animation.Timeline]::SetDesiredFrameRate($motion, 20)
    $script:ui.BodyShift.BeginAnimation([System.Windows.Media.TranslateTransform]::YProperty, $motion)
    if ($script:kind -eq 'working') {
        $i = 0
        foreach ($name in @('Dot1','Dot2','Dot3')) {
            $fade = [System.Windows.Media.Animation.DoubleAnimation]::new(0.25, 1.0, [System.Windows.Duration]::new([TimeSpan]::FromSeconds(0.5)))
            $fade.AutoReverse=$true; $fade.RepeatBehavior=[System.Windows.Media.Animation.RepeatBehavior]::Forever
            $fade.BeginTime=[TimeSpan]::FromSeconds(0.15*$i)
            [System.Windows.Media.Animation.Timeline]::SetDesiredFrameRate($fade, 20)
            $script:ui[$name].BeginAnimation([System.Windows.UIElement]::OpacityProperty, $fade)
            $i++
        }
    }
}
function Apply-Configuration {
    $factor = [Math]::Max(10.0,[Math]::Min(18.0,[double]$script:cfg.FontSize))/11.0
    $script:ui.StatusText.FontSize=12.5*$factor
    $script:ui.ExtraText.FontSize=10.5*$factor
    $script:ui.TitleText.FontSize=11*$factor
    $script:ui.TitleText.MaxWidth=220*$factor
    $script:ui.UsageText.FontSize=10.5*$factor
    $script:ui.Bubble.Opacity=[Math]::Max(0.2,[Math]::Min(1.0,[double]$script:cfg.PanelOpacity/100.0))
    $scale=[Math]::Max(0.4,[Math]::Min(1.0,[double]$script:cfg.PetScale))
    $script:ui.PetScale.ScaleX=$scale; $script:ui.PetScale.ScaleY=$scale
    $script:window.Topmost=[bool]$script:cfg.Topmost
    $script:ui.MenuTopmost.IsChecked=$script:cfg.Topmost
    $script:ui.MenuLaunchWb.IsChecked=$script:cfg.LaunchWorkBuddy
    $script:ui.MenuAutoHide.IsChecked=[bool]$script:cfg.AutoHide
    if ($script:cfg.ShowPanel) { $script:ui.Bubble.Visibility='Visible'; $script:ui.MenuTogglePanel.Header='收起状态面板' }
    else { $script:ui.Bubble.Visibility='Collapsed'; $script:ui.MenuTogglePanel.Header='展开状态面板' }
    if ($script:settings) {
        $script:settings.FindName('FontLabel').Text='字号：'+$script:cfg.FontSize
        $script:settings.FindName('OpacityLabel').Text='面板不透明度：'+$script:cfg.PanelOpacity+'%'
        $script:settings.FindName('PetLabel').Text='角色大小：'+[int]($script:cfg.PetScale*100)+'%'
        $script:settings.FindName('AutoHideLabel').Text='空闲隐藏：'+[int]$script:cfg.AutoHideMinutes+' 分钟（1–240）'
    }
}
function Notify([string]$title, [string]$text) {
    if ($script:tray) {
        try { $script:tray.ShowBalloonTip(3000,$title,$text,[System.Windows.Forms.ToolTipIcon]::Info) } catch { }
    }
}
function Show-Pet([switch]$Automatic) {
    $script:autoActivity=[DateTime]::Now
    $script:window.ShowActivated=-not $Automatic
    $script:window.Show()
    if (-not $Automatic) { $script:window.Activate() | Out-Null }
}
function Hide-Pet { $script:window.Hide() }
function Normalize-AutoHideMinutes($value) {
    $minutes=30.0
    if (-not [double]::TryParse([string]$value,[ref]$minutes) -or [double]::IsNaN($minutes) -or [double]::IsInfinity($minutes)) { $minutes=30.0 }
    return [int][Math]::Max(1.0,[Math]::Min(240.0,$minutes))
}
function Get-AutoHideAction($state, [DateTime]$now) {
    if (-not [bool]$script:cfg.AutoHide) { $script:autoActivity=$now; return '' }
    $ts=[double](Field $state 'ts' 0)
    $nowMs=[DateTimeOffset]::new($now.ToUniversalTime()).ToUnixTimeMilliseconds()
    if ($ts -le 0 -or $ts -gt ($nowMs+30000) -or ($nowMs-$ts) -gt 10000 -or (Field $state 'stale' $false) -or (Field $state 'error' '') -or
        -not (Field $state 'db_ok' $true) -or -not (Field $state 'app_running' $false)) { $script:autoActivity=$now; return '' }
    $active=Field $state 'active'
    $status=[string](Field $active 'status' 'idle')
    $task=[string](Field $active 'id' '')
    $pending=Field $state 'pending'
    $count=[int](Field $pending 'count' 0)
    $request=@((Field $pending 'label' ''),(Field $pending 'since' '')) | ConvertTo-Json -Compress
    $newTask=($status -eq 'working') -and ($script:autoPrevStatus -ne 'working' -or ($task -and $task -ne $script:autoPrevTask))
    $newRequest=($count -gt 0) -and ($count -gt $script:autoPrevPending -or $request -ne $script:autoPrevRequest)
    $script:autoPrevStatus=$status; $script:autoPrevPending=$count
    $script:autoPrevTask=$task; $script:autoPrevRequest=$request
    if ($newTask -or $newRequest) { $script:autoActivity=$now; return 'show' }
    if ($status -eq 'working' -or $count -gt 0) { $script:autoActivity=$now; return '' }
    if (($now-$script:autoActivity).TotalMinutes -ge [double]$script:cfg.AutoHideMinutes) { return 'hide' }
    return ''
}
function Update-AutoHide($state) {
    if ($script:ui.Root.ContextMenu.IsOpen -or ($script:settings -and $script:settings.IsVisible) -or
        ($script:tray -and $script:tray.ContextMenuStrip.Visible)) { $script:autoActivity=[DateTime]::Now; return }
    $action=Get-AutoHideAction $state ([DateTime]::Now)
    if ($action -eq 'show') { if (-not $script:window.IsVisible) { Show-Pet -Automatic } }
    elseif ($action -eq 'hide') { if ($script:window.IsVisible) { Hide-Pet } }
}
function Show-State([string]$kind,[string]$label,[string]$title,[string]$usage,[double]$ratio=0,[string]$badge='') {
    $colors=@{working='#2F6FEB';done='#1B8A53';unread='#CC861C';confirm='#CC861C';error='#C64747';idle='#7D838C';offline='#7D838C'}
    $color=$colors[$kind]
    $brush=[System.Windows.Media.BrushConverter]::new().ConvertFromString($color)
    $script:ui.StatusText.Text=$label
    $script:ui.StatusText.Foreground=$brush
    $script:ui.StatusDot.Fill=$brush
    $script:ui.TitleText.Text=$title
    $script:ui.TitleText.ToolTip=$title
    $script:ui.UsageText.Text=$usage
    $script:ui.UsageText.Visibility= $(if ($usage) {'Visible'} else {'Collapsed'})
    $script:ui.ExtraText.Text=''
    # Integer bounds select Math's integer overload in PowerShell 5.1 and round fractions to 0/1.
    $ratio=[Math]::Max(0.0,[Math]::Min(1.0,$ratio))
    $script:ui.UsageCol.Width=[System.Windows.GridLength]::new($ratio,[System.Windows.GridUnitType]::Star)
    $script:ui.RestCol.Width=[System.Windows.GridLength]::new(1-$ratio,[System.Windows.GridUnitType]::Star)
    $script:ui.Badge.Visibility= $(if ($badge) {'Visible'} else {'Collapsed'})
    $script:ui.BadgeText.Text=$badge
    $script:ui.BadgeCircle.Fill=$brush
    $script:ui.Dots.Visibility= $(if ($kind -eq 'working') {'Visible'} else {'Collapsed'})
    if ($script:kind -ne $kind) { $script:kind=$kind; Apply-Animation }
}
function Apply-State($state) {
    $now=[DateTimeOffset]::Now.ToUnixTimeMilliseconds()
    $ts=[double](Field $state 'ts' 0)
    if ($ts -gt ($now+30000) -or $now-$ts -gt 10000 -or (Field $state 'stale' $false) -or (Field $state 'error' '') -or -not (Field $state 'db_ok' $true)) {
        $script:doneUntil=[DateTime]::MinValue
        Show-State 'offline' '读数暂时中断' ('等待恢复：'+(Field $state 'error' '数据超过 10 秒未更新')) ''
        return
    }
    if (-not (Field $state 'app_running' $false)) {
        $script:doneUntil=[DateTime]::MinValue
        Show-State 'offline' '等待 WorkBuddy' '请打开 WorkBuddy，或在右键菜单启用自动启动' ''
        return
    }
    $active=Field $state 'active'
    $status=Field $active 'status' 'idle'
    $title=Field $active 'title' '暂无任务'
    # 优先显示最近一条用户提问正文；读不到时回退到会话标题。
    $prompt=Field $active 'prompt' ''
    if (-not $prompt) { $prompt=$title }
    $usage=Field $state 'usage'
    $size=[double](Field $usage 'session_size' 0)
    $ratio=0.0
    if ($size -gt 0) { $ratio=[double](Field $usage 'session_used' 0)/$size }
    $accountLabel=[string](Field $usage 'account_label' '')
    $creditLabel=$(if ($accountLabel) { $accountLabel+'今日 ' } else { '已观测使用 ' })
    $usageText=('上下文 {0:0.0}%  ·  {1}{2:0.##} 积分' -f (100*$ratio),$creditLabel,[double](Field $usage 'credits_today' 0))
    $since=[string](Field $usage 'credits_since' '')
    $script:ui.UsageText.ToolTip=$(if ($since) { '统计起点 '+$since } else { $null })
    $event=Field $state 'event'
    if ($null -ne $event) {
        $seq=[long](Field $event 'seq' 0)
        if ($null -ne $script:lastSeq -and $seq -gt $script:lastSeq) {
            $script:doneUntil=[DateTime]::Now.AddSeconds(8)
            $script:eventType=Field $event 'type' 'done'
            $script:eventTitle=Field $event 'title' $title
            Notify $(if ($script:eventType -eq 'error') {'任务出错'} else {'任务完成'}) $script:eventTitle
        }
        $script:lastSeq=$seq
    } elseif ($null -eq $script:lastSeq) { $script:lastSeq=0L }
    $pending=Field $state 'pending'
    $count=[int](Field $pending 'count' 0)
    if ($count -gt $script:lastPending) { Notify 'WorkBuddy 等你确认' (Field $pending 'label' '有操作等待确认') }
    $script:lastPending=$count
    if ($count -gt 0) { Show-State 'confirm' '等你确认' (Field $pending 'label' $prompt) $usageText $ratio '?'; return }
    if ($status -eq 'working') { Show-State 'working' '正在干活' $prompt $usageText $ratio; return }
    if ($status -eq 'error') { Show-State 'error' '任务出错' $title $usageText $ratio '!'; return }
    if ([DateTime]::Now -lt $script:doneUntil) {
        if ($script:eventType -eq 'error') { Show-State 'error' '任务出错' $script:eventTitle $usageText $ratio '!' }
        else { Show-State 'done' '任务完成' $script:eventTitle $usageText $ratio '✓' }
        return
    }
    $unread=[int](Field $active 'unread' 0)
    if ($unread -gt 0) { Show-State 'unread' '有未读结果' $prompt $usageText $ratio $(if($unread -gt 9){'9+'}else{[string]$unread}); return }
    Show-State 'idle' '待命' ('上次：'+$prompt) $usageText $ratio
}
function Find-WorkBuddy {
    foreach ($key in @('HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WorkBuddy.exe','HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WorkBuddy.exe')) {
        if (Test-Path $key) {
            $value=(Get-Item $key).GetValue('')
            if ($value -and (Test-Path -LiteralPath $value.Trim('"'))) { return $value.Trim('"') }
        }
    }
    $candidates=@((Join-Path $env:LOCALAPPDATA 'Programs\WorkBuddy\WorkBuddy.exe'))
    foreach ($drive in [IO.DriveInfo]::GetDrives()) {
        if ($drive.IsReady -and $drive.DriveType -eq 'Fixed') { $candidates+=Join-Path $drive.RootDirectory.FullName 'Program Files\WorkBuddy\WorkBuddy.exe' }
    }
    foreach ($candidate in $candidates) { if (Test-Path -LiteralPath $candidate) { return $candidate } }
    return $null
}
function Start-Collector {
    if ($script:worker -and -not $script:worker.HasExited) { return }
    if (([DateTime]::Now-$script:lastWorkerAttempt).TotalSeconds -lt 5) { return }
    $script:lastWorkerAttempt=[DateTime]::Now
    if ($script:worker) {
        if ($script:worker.ExitCode -ne 0) { $script:lastError='采集器退出，代码 '+$script:worker.ExitCode }
        $script:worker.Dispose()
    }
    if (-not (Test-Path -LiteralPath $Python)) { throw '随包 Python 运行时缺失，请完整解压后从 Start.vbs 启动。' }
    $info=[Diagnostics.ProcessStartInfo]::new()
    $info.FileName=$Python
    $info.Arguments='-I -S "'+(Join-Path $PSScriptRoot 'worker.py')+'" --parent '+$PID+' --data "'+$script:dataRoot+'"'
    $info.UseShellExecute=$false; $info.CreateNoWindow=$true
    $info.WorkingDirectory=$PSScriptRoot
    $script:worker=[Diagnostics.Process]::Start($info)
}
function Tick {
    try {
        Start-Collector
        if (([DateTime]::Now-$script:lastProcessCheck).TotalSeconds -ge 2) {
            $script:lastProcessCheck=[DateTime]::Now
            # 5.12 起主进程名是 WorkBuddy-app，旧版是 WorkBuddy；两个都要认。
            $processes=@(Get-Process -Name WorkBuddy,WorkBuddy-app -ErrorAction SilentlyContinue)
            if ($processes.Count -gt 0) { $script:hasSeenWorkBuddy=$true; $script:misses=0 }
            elseif ($script:hasSeenWorkBuddy) { $script:misses++ }
            if (-not $Stay -and $script:misses -ge 3 -and [DateTime]::Now -gt $script:graceUntil) { $script:window.Close(); return }
            foreach ($process in $processes) { $process.Dispose() }
        }
        if (-not (Test-Path -LiteralPath $script:statePath)) {
            Show-State 'offline' '等待采集器' '正在读取 WorkBuddy 本地数据库' ''
            return
        }
        $state=Get-Content -LiteralPath $script:statePath -Raw -Encoding UTF8 | ConvertFrom-Json
        if (-not (Field $state 'error' '') -and -not (Field $state 'stale' $false)) { $script:lastError='' }
        Apply-State $state
        Update-AutoHide $state
    } catch {
        $script:lastError=$_.Exception.Message
        Show-State 'offline' '读数暂时中断' ('等待恢复：'+$script:lastError) ''
    }
}
function Show-Settings {
    if ($script:settings -and $script:settings.IsVisible) { $script:settings.Activate() | Out-Null; return }
    [xml]$markup=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Settings.xaml') -Raw -Encoding UTF8
    $script:settings=[System.Windows.Markup.XamlReader]::Load([Xml.XmlNodeReader]::new($markup))
    if (-not $Smoke) { $script:settings.Owner=$script:window }
    $script:fontSlider=$script:settings.FindName('FontSlider')
    $script:opacitySlider=$script:settings.FindName('OpacitySlider')
    $script:petSlider=$script:settings.FindName('PetSlider')
    $script:autoHideSlider=$script:settings.FindName('AutoHideSlider')
    $script:fontSlider.Value=$script:cfg.FontSize
    $script:opacitySlider.Value=$script:cfg.PanelOpacity
    $script:petSlider.Value=$script:cfg.PetScale*100
    $script:autoHideSlider.Value=[double]$script:cfg.AutoHideMinutes
    $script:fontSlider.Add_ValueChanged({ $script:cfg.FontSize=$script:fontSlider.Value; Apply-Configuration; Save-Configuration })
    $script:opacitySlider.Add_ValueChanged({ $script:cfg.PanelOpacity=$script:opacitySlider.Value; Apply-Configuration; Save-Configuration })
    $script:petSlider.Add_ValueChanged({ $script:cfg.PetScale=$script:petSlider.Value/100; Apply-Configuration; Save-Configuration })
    $script:autoHideSlider.Add_ValueChanged({ $script:cfg.AutoHideMinutes=[int]$script:autoHideSlider.Value; $script:autoActivity=[DateTime]::Now; Apply-Configuration; Save-Configuration })
    $script:settings.FindName('CloseButton').Add_Click({ $script:settings.Close() })
    if (-not $Smoke) { $script:settings.Show() }
}
function Write-Diagnostics([string]$path) {
        $report=[ordered]@{version=$script:version;host=$PSVersionTable.PSVersion.ToString();application=$PSScriptRoot;worker_running=($script:worker -and -not $script:worker.HasExited);last_error=$script:lastError;database_exists=(Test-Path (Join-Path $env:USERPROFILE '.workbuddy\workbuddy.db'));workbuddy_path=(Find-WorkBuddy)}
        $workerStatus=Join-Path $script:dataRoot 'script-worker.json'
        if (Test-Path $workerStatus) { $report.worker=Get-Content $workerStatus -Raw -Encoding UTF8 | ConvertFrom-Json }
        Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
        $file=[IO.File]::Open($path,[IO.FileMode]::Create)
        $zip=[IO.Compression.ZipArchive]::new($file,[IO.Compression.ZipArchiveMode]::Create)
        try {
            $writer=[IO.StreamWriter]::new($zip.CreateEntry('diagnostic.json').Open(),[Text.UTF8Encoding]::new($false))
            try { $writer.Write(($report | ConvertTo-Json -Depth 8)) } finally { $writer.Dispose() }
        } finally { $zip.Dispose(); $file.Dispose() }
}
function Export-Diagnostics {
    $dialog=[System.Windows.Forms.SaveFileDialog]::new()
    $dialog.Filter='ZIP 文件|*.zip'; $dialog.FileName='WbPet-script-diagnostic.zip'
    if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { $dialog.Dispose(); return }
    try {
        Write-Diagnostics $dialog.FileName
        [System.Windows.MessageBox]::Show('诊断包已保存，不含会话正文。','WorkBuddy 桌宠') | Out-Null
    } catch { [System.Windows.MessageBox]::Show($_.Exception.Message,'诊断导出失败') | Out-Null }
    finally { $dialog.Dispose() }
}
function Save-Snapshot([string]$path) {
    $root=$script:ui.Root
    $root.Measure([System.Windows.Size]::new(1000,1000))
    $root.Arrange([System.Windows.Rect]::new(0,0,$root.DesiredSize.Width,$root.DesiredSize.Height))
    $root.UpdateLayout()
    $bitmap=[System.Windows.Media.Imaging.RenderTargetBitmap]::new([int][Math]::Ceiling($root.ActualWidth),[int][Math]::Ceiling($root.ActualHeight),96,96,[System.Windows.Media.PixelFormats]::Pbgra32)
    $bitmap.Render($script:ui.Root)
    $encoder=[System.Windows.Media.Imaging.PngBitmapEncoder]::new()
    $encoder.Frames.Add([System.Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
    $stream=[IO.File]::Create($path)
    try { $encoder.Save($stream) } finally { $stream.Dispose() }
}

try {
    if (-not $Snapshot -and -not $Smoke) {
        $created=$false
        $script:mutex=[Threading.Mutex]::new($true,'Local\WbPet.SingleInstance.v1',[ref]$created)
        if (-not $created) {
            [System.Windows.MessageBox]::Show(('桌宠已经在运行（'+$script:version+'）。要重启请先从托盘菜单退出，再双击快捷方式。'),'WorkBuddy 桌宠') | Out-Null
            return
        }
        [IO.Directory]::CreateDirectory($DataRoot) | Out-Null
        $probe=Join-Path $DataRoot ('write-check-'+[guid]::NewGuid().ToString('N'))
        [IO.File]::WriteAllText($probe,'ok'); [IO.File]::Delete($probe)
        if (Test-Path -LiteralPath $ConfigPath) {
            try {
                $existing=Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
                foreach ($name in @($script:cfg.Keys)) {
                    $property=$existing.PSObject.Properties[$name]
                    if ($null -ne $property) { $script:cfg[$name]=$property.Value }
                }
            } catch { }
        }
    }
    $script:cfg.AutoHideMinutes=Normalize-AutoHideMinutes $script:cfg.AutoHideMinutes
    [xml]$markup=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Main.xaml') -Raw -Encoding UTF8
    $script:window=[System.Windows.Markup.XamlReader]::Load([Xml.XmlNodeReader]::new($markup))
    foreach ($element in $markup.SelectNodes('//*[@*[local-name()="Name"]]')) {
        $attribute=$element.Attributes | Where-Object { $_.LocalName -eq 'Name' } | Select-Object -First 1
        $script:ui[$attribute.Value]=$script:window.FindName($attribute.Value)
    }
    $asset=Join-Path $PSScriptRoot 'Assets\mascot.local.png'
    if (-not (Test-Path $asset)) { $asset=Join-Path $PSScriptRoot 'Assets\mascot.png' }
    $bitmap=[System.Windows.Media.Imaging.BitmapImage]::new()
    $bitmap.BeginInit(); $bitmap.CacheOption='OnLoad'; $bitmap.UriSource=[uri]$asset; $bitmap.EndInit(); $bitmap.Freeze()
    $script:ui.Mascot.Source=$bitmap
    Apply-Configuration
    if ($Snapshot -or $Smoke) {
        $passed=[Collections.Generic.List[string]]::new()
        $state=[pscustomobject]@{ts=[DateTimeOffset]::Now.ToUnixTimeMilliseconds();db_ok=$true;app_running=$true;active=[pscustomobject]@{title='脚本版测试任务';status='working';unread=0};usage=[pscustomobject]@{session_used=250;session_size=1000;credits_today=1.25};pending=[pscustomobject]@{count=0;label=''}}
        Apply-State $state
        if ($script:kind -ne 'working') { throw 'working state failed' }; $passed.Add('working')
        $state.active | Add-Member -NotePropertyName prompt -NotePropertyValue '桌宠显示提问正文'
        Apply-State $state
        if ($script:ui.TitleText.Text -ne '桌宠显示提问正文' -or $script:ui.TitleText.ToolTip -ne '桌宠显示提问正文') { throw 'prompt display failed' }
        $passed.Add('prompt overrides title')
        $state.active.prompt=''
        Apply-State $state
        if ($script:ui.TitleText.Text -ne '脚本版测试任务') { throw 'prompt fallback failed' }
        $passed.Add('prompt fallback to title')
        $state.active.PSObject.Properties.Remove('prompt')
        $state.usage | Add-Member -NotePropertyName account_label -NotePropertyValue '教育公益版'
        $state.usage.credits_today=12.5
        Apply-State $state
        if (-not $script:ui.UsageText.Text.Contains('教育公益版今日 12.5 积分')) { throw 'per-account credit label failed' }
        $passed.Add('per-account credit label')
        $state.usage.PSObject.Properties.Remove('account_label')
        $state.usage.credits_today=1.25
        foreach ($fontSize in @(10.0,11.0,18.0)) {
            $script:cfg.FontSize=$fontSize
            Apply-Configuration
            foreach ($fraction in @(0.0,0.263,0.5,0.56,1.0)) {
                $state.usage.session_used=$fraction*1000
                Apply-State $state
                $root=$script:ui.Root
                $root.Measure([System.Windows.Size]::new(1000,1000))
                $root.Arrange([System.Windows.Rect]::new(0,0,$root.DesiredSize.Width,$root.DesiredSize.Height))
                $root.UpdateLayout()
                $width=$script:ui.UsageCol.ActualWidth+$script:ui.RestCol.ActualWidth
                if ($width -le 0) { throw 'progress track has no width' }
                $actual=$script:ui.UsageFill.ActualWidth/$width
                if ([Math]::Abs($actual-$fraction) -gt 0.01) {
                    throw ('progress layout failed: font={0}, expected={1}, drawn={2}' -f $fontSize,$fraction,$actual)
                }
                $expectedText='{0:0.0}%' -f (100*$fraction)
                if (-not $script:ui.UsageText.Text.Contains($expectedText)) { throw 'progress text mismatch' }
                $passed.Add(('progress {0:P1}, font {1}' -f $fraction,$fontSize))
            }
        }
        $script:cfg.FontSize=11.0; Apply-Configuration
        $state.usage.session_used=250; Apply-State $state
        $state.active.status='done'; Apply-State $state
        if ($script:kind -ne 'idle') { throw 'idle state failed' }; $passed.Add('idle')
        $state.active.unread=2; Apply-State $state
        if ($script:kind -ne 'unread') { throw 'unread state failed' }; $passed.Add('unread')
        $state.pending.count=1; $state.pending.label='待确认文件'; Apply-State $state
        if ($script:kind -ne 'confirm') { throw 'pending state failed' }; $passed.Add('pending')
        $state.pending.count=0; $state.active.unread=0; $state.active.status='error'; Apply-State $state
        if ($script:kind -ne 'error') { throw 'error state failed' }; $passed.Add('error')
        $state | Add-Member -NotePropertyName stale -NotePropertyValue $true
        Apply-State $state
        if ($script:kind -ne 'offline' -or $script:ui.UsageText.Visibility -ne 'Collapsed') { throw 'stale state failed' }; $passed.Add('stale hides usage')
        $state.PSObject.Properties.Remove('stale'); $state.active.status='working'; Apply-State $state
        if ($script:kind -ne 'working') { throw 'recovery failed' }; $passed.Add('recovery')
        $state.active.status='completed'
        $state | Add-Member -NotePropertyName event -NotePropertyValue ([pscustomobject]@{seq=1;type='done';title='完成测试'})
        Apply-State $state
        if ($script:kind -ne 'done') { throw 'completion event failed' }; $passed.Add('completion event')
        $state.event.seq=2; $state.event.type='error'; Apply-State $state
        if ($script:kind -ne 'error') { throw 'error event failed' }; $passed.Add('error event')
        if ($Smoke -and $script:canWriteTestConfig) {
            Show-Settings
            $script:fontSlider.Value=16; $script:opacitySlider.Value=70; $script:petSlider.Value=60; $script:autoHideSlider.Value=45
            if ($script:cfg.FontSize -ne 16 -or $script:cfg.PanelOpacity -ne 70 -or [Math]::Abs($script:cfg.PetScale-0.6) -gt 0.001) { throw 'settings controls failed' }
            if ($script:cfg.AutoHideMinutes -ne 45) { throw 'auto hide slider failed' }
            if (-not $script:settings.FindName('AutoHideLabel').Text.Contains('45')) { throw 'auto hide label failed' }
            $passed.Add('auto hide slider 45 min')
            if ([Math]::Abs($script:ui.Bubble.Opacity-0.7) -gt 0.001) { throw 'rendered panel opacity failed' }
            $passed.Add('rendered panel opacity 70%')
            if ([Math]::Abs($script:ui.PetScale.ScaleX-0.6) -gt 0.001 -or [Math]::Abs($script:ui.PetScale.ScaleY-0.6) -gt 0.001) { throw 'rendered pet scale failed' }
            $passed.Add('rendered pet scale 60%')
            $saved=Get-Content -LiteralPath $script:configPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($saved.FontSize -ne 16 -or $saved.PanelOpacity -ne 70 -or $saved.AutoHideMinutes -ne 45) { throw ('settings persistence failed: '+$script:lastError) }
            $passed.Add('settings sliders and persistence')
            $script:settings.Close(); $script:settings=$null
            $script:cfg.FontSize=11; $script:cfg.PanelOpacity=95; $script:cfg.PetScale=1; $script:cfg.AutoHideMinutes=30; Apply-Configuration
            $diagnosticPath=$script:configPath+'.diagnostic.zip'
            Write-Diagnostics $diagnosticPath
            $archive=[IO.Compression.ZipFile]::OpenRead($diagnosticPath)
            try {
                if ($archive.Entries.Count -ne 1 -or $archive.Entries[0].FullName -ne 'diagnostic.json') { throw 'diagnostic archive failed' }
            } finally { $archive.Dispose() }
            $passed.Add('diagnostic ZIP export')
        }
        $testIcon=[System.Drawing.Icon]::new((Join-Path $PSScriptRoot 'Assets\pet.ico'))
        $testIcon.Dispose(); $passed.Add('tray icon load')
        Stop-Animation
        if ($script:ui.BodyShift.HasAnimatedProperties) { throw 'hidden animation not stopped' }; $passed.Add('hidden animation stops')
        # 自动隐藏：空闲超时才藏，新任务与待确认自动露面，读数不可用时不判定。
        $script:cfg.AutoHide=$true; $script:cfg.AutoHideMinutes=30
        $script:autoActivity=[DateTime]::Now; $script:autoPrevStatus=''; $script:autoPrevPending=0
        $later=[DateTime]::Now.AddMinutes(31)
        $laterMs=[DateTimeOffset]::new($later.ToUniversalTime()).ToUnixTimeMilliseconds()
        $probe=[pscustomobject]@{ts=[DateTimeOffset]::Now.ToUnixTimeMilliseconds();db_ok=$true;app_running=$true;active=[pscustomobject]@{id='probe';title='探针任务';status='idle';unread=0};pending=[pscustomobject]@{count=0;label=''}}
        if ((Get-AutoHideAction $probe ([DateTime]::Now)) -ne '') { throw 'auto hide: fresh idle should stay visible' }
        $probe.ts=$laterMs
        if ((Get-AutoHideAction $probe $later) -ne 'hide') { throw 'auto hide: idle past threshold should hide' }
        $probe.active.status='working'
        if ((Get-AutoHideAction $probe $later) -ne 'show') { throw 'auto hide: new task should show the pet' }
        if ((Get-AutoHideAction $probe $later) -ne '') { throw 'auto hide: running task should keep it visible' }
        $probe.active.id='next-task'
        if ((Get-AutoHideAction $probe $later) -ne 'show') { throw 'auto hide: consecutive task should show' }
        $passed.Add('auto hide consecutive task')
        $probe.active.status='idle'; $probe.pending.count=1
        if ((Get-AutoHideAction $probe $later) -ne 'show') { throw 'auto hide: new request should show the pet' }
        $probe.pending.label='next request'
        if ((Get-AutoHideAction $probe $later) -ne 'show') { throw 'auto hide: changed request should show' }
        $passed.Add('auto hide changed request')
        $probe.pending.count=0
        $probe | Add-Member -NotePropertyName stale -NotePropertyValue $true
        if ((Get-AutoHideAction $probe $later) -ne '') { throw 'auto hide: stale samples must not decide' }
        $probe.PSObject.Properties.Remove('stale')
        $probe.ts=$laterMs+60000
        if ((Get-AutoHideAction $probe $later) -ne '') { throw 'auto hide: future sample must not decide' }
        $probe.ts=$laterMs
        if ((Get-AutoHideAction $probe $later) -ne '') { throw 'auto hide: invalid period must reset idle timer' }
        $passed.Add('auto hide invalid timestamps pause timer')
        foreach ($case in @(@(-1,1),@(999,240),@('bad',30),@('NaN',30),@(45,45))) {
            if ((Normalize-AutoHideMinutes $case[0]) -ne $case[1]) { throw 'auto hide: invalid duration normalization' }
        }
        $passed.Add('auto hide duration normalization')
        $script:cfg.AutoHide=$false
        if ((Get-AutoHideAction $probe $later) -ne '') { throw 'auto hide: disabled must not decide' }
        $script:cfg.AutoHide=$true
        $passed.Add('auto hide rules')
        $script:doneUntil=[DateTime]::MinValue; $state.active.status='working'; Apply-State $state
        if ($Snapshot) { Save-Snapshot ([IO.Path]::GetFullPath($Snapshot)) }
        $passed | ConvertTo-Json
        return
    }
    $script:ui.Root.Add_MouseLeftButtonDown({
        try { $script:window.DragMove() } catch { }
        $script:cfg.Left=$script:window.Left; $script:cfg.Top=$script:window.Top; $script:cfg.HasPosition=$true
        Save-Configuration
    })
    $script:ui.MenuTogglePanel.Add_Click({ $script:cfg.ShowPanel=-not $script:cfg.ShowPanel; Apply-Configuration; Save-Configuration })
    $script:ui.MenuLaunchWb.Add_Click({ $script:cfg.LaunchWorkBuddy=[bool]$script:ui.MenuLaunchWb.IsChecked; Save-Configuration })
    $script:ui.MenuTopmost.Add_Click({ $script:cfg.Topmost=[bool]$script:ui.MenuTopmost.IsChecked; Apply-Configuration; Save-Configuration })
    $script:ui.MenuAutoHide.Add_Click({ $script:cfg.AutoHide=[bool]$script:ui.MenuAutoHide.IsChecked; $script:autoActivity=[DateTime]::Now; Save-Configuration })
    $script:ui.MenuSettings.Add_Click({ Show-Settings })
    $script:ui.MenuHide.Add_Click({ Hide-Pet })
    $script:ui.MenuExit.Add_Click({ $script:window.Close() })
    $script:ui.MenuExport.Add_Click({ Export-Diagnostics })
    $script:window.Add_IsVisibleChanged({ Apply-Animation })
    $script:window.Add_KeyDown({ if ($args[1].Key -eq 'Escape') { $script:window.Close() } })
    $script:window.Add_Loaded({
        $workArea=[System.Windows.SystemParameters]::WorkArea
        if ($script:cfg.HasPosition) { $script:window.Left=$script:cfg.Left; $script:window.Top=$script:cfg.Top }
        else { $script:window.Left=$workArea.Right-$script:window.ActualWidth-40; $script:window.Top=$workArea.Bottom-$script:window.ActualHeight-20 }
        $script:window.Left=[Math]::Max($workArea.Left,[Math]::Min($script:window.Left,$workArea.Right-$script:window.ActualWidth))
        $script:window.Top=[Math]::Max($workArea.Top,[Math]::Min($script:window.Top,$workArea.Bottom-$script:window.ActualHeight))
        if ($script:cfg.LaunchWorkBuddy -and -not (Get-Process -Name WorkBuddy -ErrorAction SilentlyContinue)) {
            try {
                $path=Find-WorkBuddy
                if ($path) { Start-Process -FilePath $path | Out-Null }
            } catch { $script:lastError='WorkBuddy 启动失败：'+$_.Exception.GetType().Name }
        }
        Tick
    })
    $script:tray=[System.Windows.Forms.NotifyIcon]::new()
    $script:trayIcon=[System.Drawing.Icon]::new((Join-Path $PSScriptRoot 'Assets\pet.ico'))
    $script:tray.Icon=$script:trayIcon; $script:tray.Text='WorkBuddy 桌宠 '+$script:version
    $trayMenu=[System.Windows.Forms.ContextMenuStrip]::new()
    $trayMenu.Items.Add('版本 '+$script:version).Enabled=$false
    $show=$trayMenu.Items.Add('显示 / 隐藏'); $show.Add_Click({ if ($script:window.IsVisible) {Hide-Pet} else {Show-Pet} })
    $export=$trayMenu.Items.Add('导出诊断…'); $export.Add_Click({ Export-Diagnostics })
    $exitItem=$trayMenu.Items.Add('退出'); $exitItem.Add_Click({ $script:window.Close() })
    $script:tray.ContextMenuStrip=$trayMenu; $script:tray.Visible=$true
    $script:tray.Add_DoubleClick({ Show-Pet })
    $script:timer=[System.Windows.Threading.DispatcherTimer]::new()
    $script:timer.Interval=[TimeSpan]::FromMilliseconds(350)
    $script:timer.Add_Tick({ Tick }); $script:timer.Start()
    # 不能用 ShowDialog：模态循环遇到 Hide() 会直接返回，收起桌宠等于把进程退掉。
    # Application.Run 的循环只在窗口 Close 时结束，隐藏/显示都能正常工作。
    $script:app=[System.Windows.Application]::new()
    $script:app.ShutdownMode=[System.Windows.ShutdownMode]::OnMainWindowClose
    $script:app.Run($script:window) | Out-Null
}
catch {
    try { [IO.File]::WriteAllText((Join-Path $DataRoot 'script-startup-error.txt'),($_ | Out-String)) } catch { }
    if ($Smoke -or $Snapshot) { throw }
    [System.Windows.MessageBox]::Show(('启动失败：'+$_.Exception.Message),'WorkBuddy 桌宠（脚本版）') | Out-Null
}
finally {
    if ($script:timer) { $script:timer.Stop() }
    if ($script:tray) { $script:tray.Visible=$false; $script:tray.Dispose(); $script:trayIcon.Dispose() }
    if ($script:worker) {
        try { if (-not $script:worker.HasExited) { $script:worker.Kill(); $script:worker.WaitForExit(3000) | Out-Null } } catch { }
        $script:worker.Dispose()
    }
    if ($script:mutex) { $script:mutex.Dispose() }
}
