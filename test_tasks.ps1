param([switch]$Live)
$ErrorActionPreference = 'Stop'
$project = $env:MOSS_PROJECT_ID
if (-not $project) { $project = Read-Host 'Project ID' }
$secure = Read-Host 'Project key (hidden)' -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
if (-not $project -or -not $key) { throw 'Both project ID and key are required.' }
$folder=Join-Path $PSScriptRoot ("results/tasks-"+[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ'))
New-Item -ItemType Directory -Force -Path $folder | Out-Null
$script:seq=0
function Call-Api([string]$Label,[string]$Method,[string]$Route,$Payload=$null) {
    $script:seq++; $timer=[Diagnostics.Stopwatch]::StartNew()
    $record=[ordered]@{case=$Label; utc=[DateTime]::UtcNow.ToString('o'); method=$Method; route=$Route; request=$Payload}
    try {
        $args=@{Uri=('https://inference.moss.dev/v1'+$Route);Method=$Method;Headers=@{Authorization="Bearer ${project}:$key"};TimeoutSec=40}
        if ($null -ne $Payload) {$args.ContentType='application/json';$args.Body=ConvertTo-Json -InputObject $Payload -Depth 30 -Compress}
        $args.UseBasicParsing=$true
        $response=Invoke-WebRequest @args
        $record.status=[int]$response.StatusCode
        try {$record.response=$response.Content | ConvertFrom-Json -AsHashtable} catch {$record.response=$response.Content}
    } catch {
        if ($_.Exception.Response) {
            $r=$_.Exception.Response; $record.status=[int]$r.StatusCode
            $reader=[IO.StreamReader]::new($r.GetResponseStream());$raw=$reader.ReadToEnd();$reader.Dispose()
            try {$record.response=$raw | ConvertFrom-Json -AsHashtable} catch {$record.response=$raw}
        } else {$record.transport_error=$_.Exception.Message}
    }
    $timer.Stop();$record.elapsed_ms=[math]::Round($timer.Elapsed.TotalMilliseconds,2)
    $out=(ConvertTo-Json -InputObject $record -Depth 50).Replace($key,'[REDACTED_KEY]').Replace($project,'[REDACTED_PROJECT]')
    $out | Set-Content -LiteralPath (Join-Path $folder ("{0:D3}-{1}.json" -f $script:seq,$Label)) -Encoding utf8
    Write-Host "$Label : HTTP $($record.status)"
    if ($record.transport_error -or $record.status -in 401,402,403,429) {throw 'Connectivity/auth/credits/throttling issue; check portal for active tasks before retrying.'}
    $body=$record.response
    if ($body -is [string]) { try {$body=$body | ConvertFrom-Json -AsHashtable} catch {} }
    return @{status=$record.status;body=$body}
}
function Poll-Task([string]$Route,[int]$Seconds=100) {
    $until=[DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        $r=Call-Api 'poll' 'GET' $Route
        if ($r.status -ne 200) {throw 'Unexpected polling status; inspect saved response.'}
        if ($r.body.status -in 'completed','failed','cancelled') {return $r.body}
        Start-Sleep -Seconds 3
    } while ([DateTime]::UtcNow -lt $until)
    return $null
}
function Task-Route($Body) {
    if (-not $Body.id) {throw 'No task id; inspect the response and portal.'}
    return '/tasks/'+[uri]::EscapeDataString([string]$Body.id)
}
$base=@{goal='Read the heading on https://example.com and report it.'; model='moss-fast'; environment=@{type='browser';start_url='https://example.com'}; limits=@{max_runtime_seconds=60;max_cost_usd=0.05}}
try {
    $invalid=@(
        @{name='invalid_environment';body=(@{goal=$base.goal;model=$base.model;environment=@{type='invalid-work-sample'};limits=$base.limits})},
        @{name='runtime_below_minimum';body=(@{goal=$base.goal;model=$base.model;environment=$base.environment;limits=@{max_runtime_seconds=59;max_cost_usd=0.05}})},
        @{name='budget_below_minimum';body=(@{goal=$base.goal;model=$base.model;environment=$base.environment;limits=@{max_runtime_seconds=60;max_cost_usd=0}})}
    )
    foreach ($c in $invalid) {
        $r=Call-Api $c.name 'POST' '/tasks' $c.body
        if ($r.status -ge 200 -and $r.status -lt 300) { $route=Task-Route $r.body; Call-Api 'cancel_unexpected_task' 'POST' ($route+'/cancel') @{} | Out-Null; Poll-Task $route 60 | Out-Null; throw 'Invalid request was accepted; cancellation requested; review evidence.' }
    }
    if ($Live) {
        $schema=@{type='object';properties=@{heading=@{type='string'}};required=@('heading')}
        foreach ($name in 'schema_task','cancel_task') {
            $payload=$base.Clone()
            if ($name -eq 'schema_task') {$payload.output_schema=$schema}
            $r=Call-Api $name 'POST' '/tasks' $payload
            if (-not $r.body.id) {throw 'Task creation failed; inspect evidence.'}
            $route=Task-Route $r.body
            if ($r.status -ne 202) {Call-Api 'cancel_unexpected_task' 'POST' ($route+'/cancel') @{} | Out-Null;throw 'Expected HTTP 202; cancellation requested.'}
            if ($name -eq 'cancel_task') {Call-Api 'cancel' 'POST' ($route+'/cancel') @{} | Out-Null}
            else {Call-Api 'files_while_active' 'GET' ($route+'/files') | Out-Null}
            $final=Poll-Task $route
            if (-not $final) {Call-Api 'cancel_after_timeout' 'POST' ($route+'/cancel') @{} | Out-Null;$final=Poll-Task $route 60}
            if (-not $final) {throw 'Cancellation not confirmed. Check portal.'}
            Call-Api 'files_after_terminal' 'GET' ($route+'/files') | Out-Null
            Call-Api 'cancel_terminal_task' 'POST' ($route+'/cancel') @{} | Out-Null
            Call-Api 'read_after_terminal_cancel' 'GET' $route | Out-Null
            Write-Host "$name terminal status: $($final.status); inspect result, verification, error, and usage."
        }
    }
} catch { Write-Host "Stopped: $_ . Check portal for active tasks before rerunning."; exit 1 }
Write-Host "Evidence saved to $folder"
