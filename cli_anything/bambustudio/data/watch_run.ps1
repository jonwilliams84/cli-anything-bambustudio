# Watch ONE Bambu Studio run, found by the unique run-directory token on its command line.
# Emits one JSON object per line. Never touches any process: it only reads.
param([string]$Token, [string]$ExeName = 'bambu-studio.exe', [int]$FindSeconds = 30, [int]$MaxSeconds = 7200)
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
function Emit($o) { [Console]::Out.WriteLine(($o | ConvertTo-Json -Compress)); [Console]::Out.Flush() }
$target = $null
$until = (Get-Date).AddSeconds($FindSeconds)
while (-not $target -and (Get-Date) -lt $until) {
    $target = Get-CimInstance Win32_Process -Filter "Name='$ExeName'" |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains('--slice') -and $_.CommandLine.Contains($Token) } | Select-Object -First 1
    if (-not $target) { Start-Sleep -Milliseconds 300 }
}
if (-not $target) { Emit @{ event = 'not-found' }; exit 0 }
$id = [int]$target.ProcessId
Emit @{ event = 'found'; pid = $id }
$told = ''
$end = (Get-Date).AddSeconds($MaxSeconds)
while ((Get-Date) -lt $end) {
    $p = Get-Process -Id $id
    if (-not $p -or $p.HasExited) { Emit @{ event = 'exit'; pid = $id }; exit 0 }
    $title = [string]$p.MainWindowTitle
    $o = @{ event = 'tick'; pid = $id; cpu = [math]::Round($p.TotalProcessorTime.TotalSeconds, 2); mb = [int]($p.WorkingSet64 / 1MB); title = $title }
    if ($title -and $title -ne $told) {
        $told = $title
        try {
            Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
            $w = [Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
            $o.window_class = $w.Current.ClassName
            $all = $w.FindAll([Windows.Automation.TreeScope]::Descendants, [Windows.Automation.Condition]::TrueCondition)
            $o.text = (@($all | Where-Object { $_.Current.ClassName -eq 'Static' } | ForEach-Object { $_.Current.Name } | Where-Object { $_ }) -join ' ')
        } catch { }
    }
    Emit $o
    Start-Sleep -Milliseconds 1000
}
