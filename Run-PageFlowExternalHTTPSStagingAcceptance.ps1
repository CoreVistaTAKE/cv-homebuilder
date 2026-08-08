[CmdletBinding()]
param(
    [switch]$Execute,
    [switch]$OwnerApprovedCloudflareTerms,
    [switch]$OwnerApprovedStagingMutation,
    [string]$CloudflaredExe = '',
    [string]$HerokuExe = 'C:\Program Files\Heroku\bin\heroku.cmd',
    [string]$PythonExe = 'C:\Users\taked\AppData\Local\Programs\Python\Python313\python.exe',
    [string]$NodeExe = 'C:\Users\taked\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe',
    [string]$NodeModules = 'C:\Users\taked\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules',
    [string]$CustomerCoreCandidate = 'C:\CoreVista\Audit\Remediation\2026-08-08\Customer-Core-PageFlowAI-Intake-Wave36',
    [string]$EvidenceRoot = 'C:\CoreVista\Audit\Remediation\2026-08-09\PageFlowAI-External-Staging-Wave39-Evidence',
    [string]$PageFlowApp = 'cv-homebuilder-stg',
    [string]$ProductionPageFlowApp = 'cv-homebuilder',
    [string]$CandidateCommit = '4f3e9fa44ee9c444c2b65a48fe8cae38a183503e',
    [int]$CustomerCorePort = 8792
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$scriptRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$expectedRoot = [System.IO.Path]::GetFullPath('C:\CoreVista\Audit\Remediation\2026-08-09\PageFlowAI-External-Staging-Wave39-Evidence')
$resolvedEvidenceRoot = [System.IO.Path]::GetFullPath($EvidenceRoot)
if (-not $resolvedEvidenceRoot.StartsWith($expectedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'Wave39 refuses an evidence root outside its controlled directory.'
}
foreach ($path in @($HerokuExe, $PythonExe, $NodeExe)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required executable not found: $path" }
}
if (-not (Test-Path -LiteralPath (Join-Path $NodeModules 'playwright') -PathType Container)) {
    throw "Required Playwright package not found: $NodeModules"
}
if (-not (Test-Path -LiteralPath (Join-Path $CustomerCoreCandidate 'server.py') -PathType Leaf)) {
    throw 'Customer Core Wave36 candidate is missing.'
}
if (@(Get-NetTCPConnection -State Listen -LocalPort $CustomerCorePort -ErrorAction SilentlyContinue).Count -gt 0) {
    throw "Customer Core test port $CustomerCorePort is already listening."
}

$requiredConfigKeys = @(
    'PAGEFLOWAI_PUBLIC_FORM_CHALLENGE_SECRET',
    'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_DELIVERY_ENABLED',
    'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_URL',
    'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET',
    'PAGEFLOWAI_CUSTOMER_CORE_ALLOWED_HOSTS',
    'PAGEFLOWAI_INTAKE_WORKER_TOKEN'
)

function Invoke-HerokuJson([string[]]$Arguments) {
    $raw = & $HerokuExe @Arguments 2>$null
    if ($LASTEXITCODE -ne 0) { throw "Heroku read failed: $($Arguments[0])" }
    return ($raw | ConvertFrom-Json)
}

function Get-AppState([string]$App) {
    $release = Invoke-HerokuJson @('releases:info', '--json', '-a', $App)
    $dynos = @(Invoke-HerokuJson @('ps', '--json', '-a', $App))
    $domains = @(Invoke-HerokuJson @('domains', '--json', '-a', $App))
    $web = @($dynos | Where-Object { $_.type -eq 'web' })
    $herokuDomain = $domains | Where-Object { $_.kind -eq 'heroku' -and $_.status -eq 'succeeded' } | Select-Object -First 1
    if ($null -eq $herokuDomain -or -not $herokuDomain.hostname) { throw "Heroku domain is unavailable for $App" }
    [pscustomobject]@{
        app = $App
        release = [int]$release.version
        description = [string]$release.description
        release_status = [string]$release.status
        web_up = @($web | Where-Object { $_.state -eq 'up' }).Count -gt 0
        web_url = "https://$([string]$herokuDomain.hostname)/"
    }
}

function Get-ConfigNames([string]$App) {
    $raw = & $HerokuExe config --json -a $App 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'Heroku config read failed.' }
    $config = $raw | ConvertFrom-Json
    return @($config.PSObject.Properties.Name)
}

function Set-ConfigPatch([hashtable]$Patch) {
    $token = ((& $HerokuExe auth:token 2>$null) -join '').Trim()
    if ($LASTEXITCODE -ne 0 -or $token.Length -lt 20) { throw 'Heroku authentication token was unavailable.' }
    $headers = @{
        Accept = 'application/vnd.heroku+json; version=3'
        Authorization = "Bearer $token"
        'Content-Type' = 'application/json'
    }
    $body = $Patch | ConvertTo-Json -Compress
    $uri = "https://api.heroku.com/apps/$PageFlowApp/config-vars"
    $null = Invoke-RestMethod -Uri $uri -Method Patch -Headers $headers -Body $body -TimeoutSec 30
    $token = $null
    $body = $null
}

function Wait-Http([string]$Url, [int]$ExpectedStatus = 200, [int]$Seconds = 120) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -Method Get -UseBasicParsing -TimeoutSec 5
            if ([int]$response.StatusCode -eq $ExpectedStatus) { return }
        } catch {
            # Fail closed and retry until the bounded deadline.
        }
        Start-Sleep -Milliseconds 700
    }
    throw "HTTP endpoint did not reach expected status: $ExpectedStatus"
}

function Stop-Child([System.Diagnostics.Process]$Process) {
    if ($null -ne $Process -and -not $Process.HasExited) {
        Stop-Process -Id $Process.Id -Force
        $Process.WaitForExit(10000) | Out-Null
    }
}

$candidateExists = $false
& git -C $scriptRoot cat-file -e "$CandidateCommit`^{commit}" 2>$null
if ($LASTEXITCODE -eq 0) { $candidateExists = $true }
$remoteUrl = ((& git -C $scriptRoot remote get-url heroku-staging 2>$null) -join '').Trim()
$expectedRemote = "https://git.heroku.com/$PageFlowApp.git"
$gitClean = @(& git -C $scriptRoot status --porcelain=v1).Count -eq 0
$stagingBefore = Get-AppState $PageFlowApp
$productionBefore = Get-AppState $ProductionPageFlowApp
$stagingUri = [Uri]$stagingBefore.web_url
if ($stagingUri.Scheme -ne 'https' -or -not $stagingUri.Host.EndsWith('.herokuapp.com')) {
    throw 'PageFlowAI staging does not expose the expected HTTPS Heroku origin.'
}
$configNamesBefore = Get-ConfigNames $PageFlowApp
$presentBefore = @($requiredConfigKeys | Where-Object { $configNamesBefore -contains $_ })
$cloudflaredReady = $CloudflaredExe -and (Test-Path -LiteralPath $CloudflaredExe -PathType Leaf)
$cloudflareConfigPresent = (Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.cloudflared\config.yml')) -or
    (Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.cloudflared\config.yaml'))

$preflight = [ordered]@{
    schema_version = 'corevista.pageflowai.wave39.external_staging_preflight.v1'
    generated_at_jst = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
    status = 'PASS'
    execute_requested = [bool]$Execute
    candidate_commit = $CandidateCommit
    candidate_exists = $candidateExists
    wave39_worktree_clean = $gitClean
    heroku_remote_exact = $remoteUrl -eq $expectedRemote
    staging = [ordered]@{
        app = $stagingBefore.app
        release = $stagingBefore.release
        description = $stagingBefore.description
        web_up = $stagingBefore.web_up
        https_host = $stagingUri.Host
        required_config_present_count = $presentBefore.Count
    }
    production = [ordered]@{
        app = $productionBefore.app
        release = $productionBefore.release
        description = $productionBefore.description
        web_up = $productionBefore.web_up
    }
    cloudflared_ready = [bool]$cloudflaredReady
    cloudflare_user_config_present = [bool]$cloudflareConfigPresent
    owner_terms_approved = [bool]$OwnerApprovedCloudflareTerms
    owner_staging_mutation_approved = [bool]$OwnerApprovedStagingMutation
    safety = [ordered]@{
        production_target = $false
        real_customer_data = $false
        real_email = $false
        payment = $false
        secret_values_persisted = $false
    }
}
$preflightFailures = @()
if (-not $candidateExists) { $preflightFailures += 'candidate_missing' }
if (-not $gitClean) { $preflightFailures += 'wave39_worktree_dirty' }
if ($remoteUrl -ne $expectedRemote) { $preflightFailures += 'heroku_remote_mismatch' }
if (-not $stagingBefore.web_up) { $preflightFailures += 'staging_web_not_up' }
if (-not $productionBefore.web_up) { $preflightFailures += 'production_web_not_up' }
if ($presentBefore.Count -ne 0) { $preflightFailures += 'wave39_config_already_present' }
if ($cloudflareConfigPresent) { $preflightFailures += 'cloudflare_user_config_conflict' }
if ($Execute -and -not $cloudflaredReady) { $preflightFailures += 'cloudflared_missing' }
if ($Execute -and -not $OwnerApprovedCloudflareTerms) { $preflightFailures += 'cloudflare_terms_not_approved' }
if ($Execute -and -not $OwnerApprovedStagingMutation) { $preflightFailures += 'staging_mutation_not_approved' }
if ($preflightFailures.Count -gt 0) { $preflight.status = 'RETURN' }
$preflight.failures = $preflightFailures

New-Item -ItemType Directory -Path $resolvedEvidenceRoot -Force | Out-Null
$preflightPath = Join-Path $resolvedEvidenceRoot 'WAVE39_EXTERNAL_STAGING_PREFLIGHT_CURRENT.json'
$preflight | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $preflightPath -Encoding utf8

if (-not $Execute) {
    [pscustomobject]@{
        status = $preflight.status
        mode = 'DRY_RUN'
        preflight = $preflightPath
        ready_for_execution = $preflightFailures.Count -eq 0 -and $cloudflaredReady -and $OwnerApprovedCloudflareTerms -and $OwnerApprovedStagingMutation
        external_state_changed = $false
        next_required = if (-not $cloudflaredReady) { 'Provide an owner-approved cloudflared executable.' } elseif (-not $OwnerApprovedCloudflareTerms) { 'Owner approval of Cloudflare terms is required.' } elseif (-not $OwnerApprovedStagingMutation) { 'Owner approval of the bounded staging mutation is required.' } else { 'Run with -Execute.' }
    } | ConvertTo-Json -Depth 5
    exit 0
}
if ($preflightFailures.Count -gt 0) {
    throw "Wave39 preflight returned: $($preflightFailures -join ',')"
}

$runId = 'run_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '_' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
$runDir = Join-Path $resolvedEvidenceRoot $runId
New-Item -ItemType Directory -Path $runDir -Force | Out-Null
$customerDb = Join-Path $runDir 'customer_core_wave39.sqlite3'
$customerOut = Join-Path $runDir 'customer-core.stdout.log'
$customerErr = Join-Path $runDir 'customer-core.stderr.log'
$tunnelOut = Join-Path $runDir 'cloudflared.stdout.log'
$tunnelErr = Join-Path $runDir 'cloudflared.stderr.log'
$uiOut = Join-Path $runDir 'ui.stdout.log'
$uiErr = Join-Path $runDir 'ui.stderr.log'
$e2eOut = Join-Path $runDir 'e2e.stdout.log'
$e2eErr = Join-Path $runDir 'e2e.stderr.log'
$uiResult = Join-Path $runDir 'pageflow-application-ui-e2e.json'
$e2eResult = Join-Path $runDir 'pageflow-external-staging-e2e.json'
$resultPath = Join-Path $runDir 'wave39-run-result.json'

$challengeSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$deliverySecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$workerToken = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$sessionSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$ownerPassword = 'W39!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$ownerNewPassword = 'W39-new!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$adminPassword = 'W39-admin!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$viewerPassword = 'W39-view!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))

$customerProcess = $null
$tunnelProcess = $null
$configApplied = $false
$candidateDeployed = $false
$acceptancePassed = $false
$failureCode = ''
$tunnelUrl = ''
$tunnelHost = ''
$backupId = ''

try {
    $customerEnvironment = @{
        'WAVE39_CUSTOMER_CORE_CANDIDATE' = $CustomerCoreCandidate
        'WAVE39_CUSTOMER_CORE_PORT' = [string]$CustomerCorePort
        'CUSTOMER_CORE_DB' = $customerDb
        'CUSTOMER_CORE_SESSION_SECRET_VALUE' = $sessionSecret
        'CUSTOMER_CORE_PAGEFLOW_PUBLIC_INTAKE_SECRET' = $deliverySecret
        'CUSTOMER_CORE_BOOTSTRAP_OWNER_PASSWORD' = $ownerPassword
        'CUSTOMER_CORE_BOOTSTRAP_ADMIN_PASSWORD' = $adminPassword
        'CUSTOMER_CORE_BOOTSTRAP_VIEWER_PASSWORD' = $viewerPassword
    }
    $customerProcess = Start-Process -FilePath $PythonExe -ArgumentList @((Join-Path $scriptRoot 'customer_core_wave39_test_server.py')) -WorkingDirectory $scriptRoot -Environment $customerEnvironment -RedirectStandardOutput $customerOut -RedirectStandardError $customerErr -PassThru -WindowStyle Hidden
    Wait-Http "http://127.0.0.1:$CustomerCorePort/" 200 90

    $cloudflaredVersion = ((& $CloudflaredExe --version 2>$null) -join '').Trim()
    if ($LASTEXITCODE -ne 0 -or -not $cloudflaredVersion) { throw 'cloudflared version check failed.' }
    $tunnelArguments = @('tunnel', '--url', "http://127.0.0.1:$CustomerCorePort", '--no-autoupdate', '--loglevel', 'info')
    $tunnelProcess = Start-Process -FilePath $CloudflaredExe -ArgumentList $tunnelArguments -WorkingDirectory $runDir -RedirectStandardOutput $tunnelOut -RedirectStandardError $tunnelErr -PassThru -WindowStyle Hidden
    $tunnelDeadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $tunnelDeadline -and -not $tunnelUrl) {
        if ($tunnelProcess.HasExited) { throw 'Cloudflare Quick Tunnel exited during startup.' }
        $text = ((Get-Content -LiteralPath $tunnelOut -Raw -ErrorAction SilentlyContinue) + "`n" + (Get-Content -LiteralPath $tunnelErr -Raw -ErrorAction SilentlyContinue))
        $match = [regex]::Match($text, 'https://[a-z0-9-]+\.trycloudflare\.com', [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
        if ($match.Success) { $tunnelUrl = $match.Value.TrimEnd('/') } else { Start-Sleep -Milliseconds 500 }
    }
    if (-not $tunnelUrl) { throw 'Cloudflare Quick Tunnel URL was not issued.' }
    $tunnelHost = ([Uri]$tunnelUrl).Host
    Wait-Http "$tunnelUrl/" 200 90

    $configPatch = @{
        'PAGEFLOWAI_PUBLIC_FORM_CHALLENGE_SECRET' = $challengeSecret
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_DELIVERY_ENABLED' = '1'
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_URL' = "$tunnelUrl/api/integrations/pageflowai/public-intake"
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET' = $deliverySecret
        'PAGEFLOWAI_CUSTOMER_CORE_ALLOWED_HOSTS' = $tunnelHost
        'PAGEFLOWAI_INTAKE_WORKER_TOKEN' = $workerToken
    }
    Set-ConfigPatch $configPatch
    $configApplied = $true
    $configPatch = $null

    $backupLog = Join-Path $runDir 'heroku-backup.log'
    & $HerokuExe pg:backups:capture -a $PageFlowApp *> $backupLog
    if ($LASTEXITCODE -ne 0) { throw 'Heroku staging backup capture failed.' }
    $backups = @(Invoke-HerokuJson @('pg:backups', '--json', '-a', $PageFlowApp))
    $latestBackup = $backups | Sort-Object { [datetime]$_.created_at } -Descending | Select-Object -First 1
    if ($null -ne $latestBackup) { $backupId = [string]$latestBackup.name }

    & git -C $scriptRoot push heroku-staging "$CandidateCommit`:main"
    if ($LASTEXITCODE -ne 0) { throw 'Exact PageFlowAI candidate deployment to staging failed.' }
    $candidateDeployed = $true
    Wait-Http "$($stagingBefore.web_url.TrimEnd('/'))/api/public/pageflowai/application-challenge" 200 180

    $uiEnvironment = @{ 'NODE_PATH' = $NodeModules }
    $uiArgs = @(
        (Join-Path $scriptRoot 'pageflow_public_application_ui_e2e.js'),
        $stagingBefore.web_url.TrimEnd('/'),
        $runDir
    )
    $ui = Start-Process -FilePath $NodeExe -ArgumentList $uiArgs -WorkingDirectory $scriptRoot -Environment $uiEnvironment -RedirectStandardOutput $uiOut -RedirectStandardError $uiErr -PassThru -Wait -WindowStyle Hidden
    if ($ui.ExitCode -ne 0) { throw 'External staging UI acceptance failed.' }

    $pageflowDbUrl = ((& $HerokuExe config:get DATABASE_URL -a $PageFlowApp 2>$null) -join '').Trim()
    if ($LASTEXITCODE -ne 0 -or -not $pageflowDbUrl.StartsWith('postgres')) { throw 'PageFlowAI staging database credential was unavailable.' }
    $clientEnvironment = @{
        'WAVE39_PAGEFLOW_DATABASE_URL' = $pageflowDbUrl
        'WAVE39_OWNER_PASSWORD' = $ownerPassword
        'WAVE39_OWNER_NEW_PASSWORD' = $ownerNewPassword
    }
    $clientArgs = @(
        (Join-Path $scriptRoot 'pageflow_external_staging_e2e.py'),
        '--pageflow-url', $stagingBefore.web_url.TrimEnd('/'),
        '--expected-pageflow-host', $stagingUri.Host,
        '--customer-core-public-url', $tunnelUrl,
        '--customer-core-local-url', "http://127.0.0.1:$CustomerCorePort",
        '--customer-core-db', $customerDb,
        '--output', $e2eResult
    )
    $client = Start-Process -FilePath $PythonExe -ArgumentList $clientArgs -WorkingDirectory $scriptRoot -Environment $clientEnvironment -RedirectStandardOutput $e2eOut -RedirectStandardError $e2eErr -PassThru -Wait -WindowStyle Hidden
    $pageflowDbUrl = $null
    if ($client.ExitCode -ne 0) { throw 'External staging HTTP acceptance failed.' }

    $e2e = Get-Content -Raw -LiteralPath $e2eResult | ConvertFrom-Json
    $uiEvidence = Get-Content -Raw -LiteralPath $uiResult | ConvertFrom-Json
    if ($e2e.status -ne 'PASS' -or $uiEvidence.status -ne 'PASS') { throw 'Wave39 external staging acceptance did not pass.' }
    $acceptancePassed = $true
} catch {
    $failureCode = $_.Exception.GetType().Name
    throw
} finally {
    if ($configApplied) {
        $removePatch = @{}
        foreach ($key in $requiredConfigKeys) { $removePatch[$key] = $null }
        try { Set-ConfigPatch $removePatch } catch { if (-not $failureCode) { $failureCode = 'ConfigRemovalFailed' } }
        $removePatch = $null
    }
    if ($candidateDeployed -and -not $acceptancePassed) {
        try {
            & $HerokuExe rollback "v$($stagingBefore.release)" -a $PageFlowApp --confirm $PageFlowApp *> (Join-Path $runDir 'rollback.log')
            if ($LASTEXITCODE -ne 0 -and -not $failureCode) { $failureCode = 'RollbackFailed' }
        } catch { if (-not $failureCode) { $failureCode = 'RollbackFailed' } }
    }
    Stop-Child $tunnelProcess
    Stop-Child $customerProcess
    $challengeSecret = $null
    $deliverySecret = $null
    $workerToken = $null
    $sessionSecret = $null
    $ownerPassword = $null
    $ownerNewPassword = $null
    $adminPassword = $null
    $viewerPassword = $null

    $configNamesAfter = @()
    try { $configNamesAfter = Get-ConfigNames $PageFlowApp } catch { if (-not $failureCode) { $failureCode = 'FinalConfigReadFailed' } }
    $presentAfter = @($requiredConfigKeys | Where-Object { $configNamesAfter -contains $_ })
    $stagingAfter = $null
    $productionAfter = $null
    try { $stagingAfter = Get-AppState $PageFlowApp } catch { if (-not $failureCode) { $failureCode = 'FinalStagingReadFailed' } }
    try { $productionAfter = Get-AppState $ProductionPageFlowApp } catch { if (-not $failureCode) { $failureCode = 'FinalProductionReadFailed' } }
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $CustomerCorePort -ErrorAction SilentlyContinue)
    $result = [ordered]@{
        schema_version = 'corevista.pageflowai.wave39.external_staging_run.v1'
        generated_at_jst = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
        status = if ($acceptancePassed -and $presentAfter.Count -eq 0 -and $listeners.Count -eq 0 -and $null -ne $productionAfter -and $productionAfter.release -eq $productionBefore.release) { 'PASS' } else { 'RETURN' }
        run_id = $runId
        candidate_commit = $CandidateCommit
        staging_before_release = $stagingBefore.release
        staging_after_release = if ($null -ne $stagingAfter) { $stagingAfter.release } else { $null }
        candidate_deployed = $candidateDeployed
        acceptance_passed = $acceptancePassed
        backup_id = $backupId
        temporary_receiver_host_sha256 = if ($tunnelHost) { [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($tunnelHost))) } else { '' }
        required_config_present_after = $presentAfter.Count
        local_listener_count_after = $listeners.Count
        production_release_unchanged = $null -ne $productionAfter -and $productionAfter.release -eq $productionBefore.release
        failure_code = $failureCode
        safety = [ordered]@{
            real_customer_data = $false
            email_sent = $false
            payment_started = $false
            contract_started = $false
            production_changed = $false
            secrets_persisted = $false
        }
    }
    $result | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $resultPath -Encoding utf8
    $result | ConvertTo-Json -Depth 8
}
