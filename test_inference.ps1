param([string]$Index)
$ErrorActionPreference = 'Stop'
$project = $env:MOSS_PROJECT_ID
if (-not $project) { $project = Read-Host 'Project ID' }
$secure = Read-Host 'Project key (hidden)' -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
if (-not $project -or -not $key) { throw 'Both project ID and key are required.' }
$stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$folder = Join-Path $PSScriptRoot "results/$stamp"
New-Item -ItemType Directory -Force -Path $folder | Out-Null
$base = @{ model='moss/fastlane-1'; instructions='You are the support agent for Acme.' }
$cases = @(
    @{name='basic'; body=($base + @{input='Do you ship to Canada?'}); headers=@{}},
    @{name='stream'; body=($base + @{input='Reply with exactly: hello'; stream=$true}); headers=@{}},
    @{name='missing_input'; body=$base; headers=@{}},
    @{name='invalid_input_type'; body=($base + @{input=42}); headers=@{}},
    @{name='unknown_model'; body=(@{model='work-sample/nonexistent-model'; instructions=$base.instructions; input='Hello'}); headers=@{}}
)
if ($Index) {
    $cases += @{name='grounded'; body=($base + @{input='Do you ship to Canada?'}); headers=@{'X-Moss-Indexes'=$Index}}
    $cases += @{name='grounded_unknown'; body=(@{model=$base.model; instructions='Answer only from the supplied company documents. If unknown, say so.'; input='Do you offer free overnight shipping to Japan?'}); headers=@{'X-Moss-Indexes'=$Index}}
}
foreach ($case in $cases) {
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $record = [ordered]@{case=$case.name; utc=[DateTime]::UtcNow.ToString('o'); request=$case.body; index=$(if($case.headers.Count){$Index}else{$null})}
    $headers = @{Authorization="Bearer ${project}:$key"; 'Content-Type'='application/json'}
    foreach ($h in $case.headers.Keys) { $headers[$h]=$case.headers[$h] }
    try {
        $json = ConvertTo-Json -InputObject $case.body -Depth 30 -Compress
        $response = Invoke-WebRequest -UseBasicParsing -Uri 'https://inference.moss.dev/v1/responses' -Method Post -Headers $headers -ContentType 'application/json' -Body $json -TimeoutSec 90
        $record.status=[int]$response.StatusCode; $record.content_type=$response.Headers['Content-Type']
        if ($case.name -eq 'stream') { $record.response_sse=$response.Content; $record.note='Invoke-WebRequest buffers the stream; elapsed time is total response time, not time to first token.' }
        else { try {$record.response=$response.Content | ConvertFrom-Json -AsHashtable} catch {$record.response=$response.Content} }
    } catch {
        $resp=$_.Exception.Response
        if ($resp) {
            $record.status=[int]$resp.StatusCode
            $reader=[IO.StreamReader]::new($resp.GetResponseStream()); $raw=$reader.ReadToEnd(); $reader.Dispose()
            try {$record.response=$raw | ConvertFrom-Json -AsHashtable} catch {$record.response=$raw}
        } else { $record.transport_error=$_.Exception.Message }
    }
    $watch.Stop(); $record.elapsed_ms=[math]::Round($watch.Elapsed.TotalMilliseconds,2)
    $serialized=ConvertTo-Json -InputObject $record -Depth 50
    $serialized=$serialized.Replace($key,'[REDACTED_KEY]').Replace($project,'[REDACTED_PROJECT]')
    $serialized | Set-Content -LiteralPath (Join-Path $folder "$($case.name).json") -Encoding utf8
    Write-Host "$($case.name): HTTP $($record.status) / $($record.elapsed_ms) ms"
    if ($record.status -in 401,402,403,429 -or $record.transport_error) { Write-Host 'Stopped. Resolve auth, credits, throttling, or connectivity before retrying.'; break }
}
Write-Host "Results saved to $folder. Review before publishing."
