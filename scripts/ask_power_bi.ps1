# Run queries on the Power BI report that is open and save the answers. Changes nothing.
# scripts/check_dashboard.py uses this; there is no need to run it yourself.
param([string]$Queries, [string]$Out)
$ErrorActionPreference = 'Stop'

# The library that talks to Power BI comes with Power BI Desktop (from the Store, or from the installer).
$app = Get-AppxPackage | Where-Object { $_.Name -eq 'Microsoft.MicrosoftPowerBIDesktop' } | Select-Object -First 1
$bin = if ($app) { Join-Path $app.InstallLocation 'bin' } else { 'C:\Program Files\Microsoft Power BI Desktop\bin' }
[void][Reflection.Assembly]::LoadFrom((Join-Path $bin 'Microsoft.PowerBI.AdomdClient.dll'))

# Every open report has its own small database engine. Ours is the one that knows our main measure.
$connection = $null
foreach ($engine in @(Get-Process msmdsrv -ErrorAction SilentlyContinue)) {
    $port = (Get-NetTCPConnection -State Listen -OwningProcess $engine.Id -ErrorAction SilentlyContinue | Select-Object -First 1).LocalPort
    if (-not $port) { continue }
    $try = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection "Data Source=localhost:$port"
    try {
        $try.Open()
        $command = $try.CreateCommand(); $command.CommandText = 'EVALUATE ROW("x", [VaR 95%])'; $command.ExecuteReader().Close()
        $connection = $try; break
    } catch { $try.Dispose() }
}
if (-not $connection) { 'RiskDesk is not open in Power BI.'; exit 2 }

$answers = @{}
foreach ($query in (Get-Content $Queries -Raw -Encoding UTF8 | ConvertFrom-Json)) {
    try {
        $command = $connection.CreateCommand(); $command.CommandText = $query.dax
        $reader = $command.ExecuteReader(); $rows = New-Object System.Collections.ArrayList
        while ($reader.Read()) {
            $row = @()
            for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                $value = $reader.GetValue($i)
                if ($value -is [datetime]) { $value = $value.ToString('yyyy-MM-dd') } elseif ($value -is [DBNull]) { $value = $null }
                $row += , $value
            }
            [void]$rows.Add($row)
        }
        $reader.Close(); $answers[$query.name] = $rows
    } catch { $answers[$query.name] = 'ERROR ' + $_.Exception.Message }
}
$connection.Close()
$answers | ConvertTo-Json -Depth 5 -Compress | Out-File $Out -Encoding utf8
