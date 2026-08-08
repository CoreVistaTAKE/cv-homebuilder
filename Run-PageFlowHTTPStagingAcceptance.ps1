[CmdletBinding()]
param(
    [string]$PostgresBin = 'C:\Program Files\PostgreSQL\16\bin',
    [string]$OpenSslExe = 'C:\Program Files\Git\usr\bin\openssl.exe',
    [string]$PythonExe = 'C:\Users\taked\AppData\Local\Programs\Python\Python313\python.exe',
    [string]$NodeExe = 'C:\Users\taked\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe',
    [string]$NodeModules = 'C:\Users\taked\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\node_modules',
    [string]$CustomerCoreCandidate = 'C:\CoreVista\Audit\Remediation\2026-08-08\Customer-Core-PageFlowAI-Intake-Wave36',
    [string]$EvidenceRoot = 'C:\CoreVista\Audit\Remediation\2026-08-08\PageFlowAI-HTTP-Staging-Wave38-Evidence',
    [int]$PostgresPort = 55439,
    [int]$CustomerCorePort = 8790,
    [int]$PageFlowPort = 8791
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$scriptRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$expectedRoot = [System.IO.Path]::GetFullPath('C:\CoreVista\Audit\Remediation\2026-08-08\PageFlowAI-HTTP-Staging-Wave38-Evidence')
$resolvedEvidenceRoot = [System.IO.Path]::GetFullPath($EvidenceRoot)
if (-not $resolvedEvidenceRoot.StartsWith($expectedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw 'Wave38 refuses an evidence root outside its controlled directory.'
}
foreach ($path in @($PythonExe, $OpenSslExe, (Join-Path $PostgresBin 'initdb.exe'), (Join-Path $PostgresBin 'postgres.exe'), (Join-Path $PostgresBin 'pg_isready.exe'), (Join-Path $PostgresBin 'pg_ctl.exe'), (Join-Path $PostgresBin 'createdb.exe'), (Join-Path $PostgresBin 'pg_dump.exe'), (Join-Path $PostgresBin 'pg_restore.exe'))) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Required executable not found: $path" }
}
if (-not (Test-Path -LiteralPath $NodeExe -PathType Leaf)) { throw "Required Node executable not found: $NodeExe" }
if (-not (Test-Path -LiteralPath (Join-Path $NodeModules 'playwright') -PathType Container)) { throw "Required Playwright package not found: $NodeModules" }
if (-not (Test-Path -LiteralPath (Join-Path $CustomerCoreCandidate 'server.py') -PathType Leaf)) {
    throw 'Customer Core Wave36 candidate is missing.'
}

function Test-PortListening([int]$Port) {
    return @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue).Count -gt 0
}

foreach ($port in @($PostgresPort, $CustomerCorePort, $PageFlowPort)) {
    if (Test-PortListening $port) { throw "Port $port is already listening." }
}

$runId = 'run_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '_' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
$runDir = Join-Path $resolvedEvidenceRoot $runId
$cluster = Join-Path $runDir 'postgres_cluster'
$customerDb = Join-Path $runDir 'customer_core_wave38.sqlite3'
$customerRestore = Join-Path $runDir 'customer_core_wave38_restore.sqlite3'
$e2eResult = Join-Path $runDir 'pageflow_customer_core_http_e2e.json'
$recoveryResult = Join-Path $runDir 'pageflow_customer_core_recovery.json'
$uiResult = Join-Path $runDir 'pageflow-application-ui-e2e.json'
$pageflowDump = Join-Path $runDir 'pageflow_wave38.dump'
$pageflowSchema = Join-Path $runDir 'pageflow_wave38_schema.sql'
$pgLog = Join-Path $runDir 'postgres.log'
$customerOut = Join-Path $runDir 'customer-core.stdout.log'
$customerErr = Join-Path $runDir 'customer-core.stderr.log'
$pageflowOut = Join-Path $runDir 'pageflow.stdout.log'
$pageflowErr = Join-Path $runDir 'pageflow.stderr.log'
$clientOut = Join-Path $runDir 'e2e-client.stdout.log'
$clientErr = Join-Path $runDir 'e2e-client.stderr.log'
$recoveryOut = Join-Path $runDir 'recovery.stdout.log'
$recoveryErr = Join-Path $runDir 'recovery.stderr.log'
$uiOut = Join-Path $runDir 'ui.stdout.log'
$uiErr = Join-Path $runDir 'ui.stderr.log'
New-Item -ItemType Directory -Path $runDir -Force | Out-Null

$challengeSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$deliverySecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$workerToken = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$storageSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$sessionSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
$ownerPassword = 'W38!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$ownerNewPassword = 'W38-new!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$adminPassword = 'W38-admin!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))
$viewerPassword = 'W38-view!' + [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(16))

$pgCtl = Join-Path $PostgresBin 'pg_ctl.exe'
$postgresExe = Join-Path $PostgresBin 'postgres.exe'
$pgIsReady = Join-Path $PostgresBin 'pg_isready.exe'
$initDb = Join-Path $PostgresBin 'initdb.exe'
$createDb = Join-Path $PostgresBin 'createdb.exe'
$pgDump = Join-Path $PostgresBin 'pg_dump.exe'
$pgRestore = Join-Path $PostgresBin 'pg_restore.exe'
$pgStarted = $false
$postgresProcess = $null
$customerProcess = $null
$pageflowProcess = $null

function Wait-HttpReady([string]$Url, [int]$Seconds = 90) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $response = Invoke-WebRequest -Uri $Url -Method Get -UseBasicParsing -TimeoutSec 3
            if ([int]$response.StatusCode -ge 200 -and [int]$response.StatusCode -lt 500) { return }
        } catch {
            # Connection-refused and timeout exceptions do not expose a
            # Response property under StrictMode. They simply mean retry.
        }
        Start-Sleep -Milliseconds 400
    }
    throw "HTTP endpoint did not become ready: $Url"
}

function Stop-Child([System.Diagnostics.Process]$Process) {
    if ($null -ne $Process -and -not $Process.HasExited) {
        Stop-Process -Id $Process.Id -Force
        $Process.WaitForExit(10000) | Out-Null
    }
}

try {
    & $initDb -D $cluster --auth=trust --username=postgres --encoding=UTF8 --no-locale *> (Join-Path $runDir 'initdb.log')
    if ($LASTEXITCODE -ne 0) { throw 'initdb failed' }
    & $OpenSslExe req -new -x509 -days 2 -nodes -out (Join-Path $cluster 'server.crt') -keyout (Join-Path $cluster 'server.key') -subj '/CN=localhost' *> (Join-Path $runDir 'openssl.log')
    if ($LASTEXITCODE -ne 0) { throw 'OpenSSL certificate generation failed' }
    # Start postgres directly. pg_ctl start launches a background cmd.exe on
    # Windows; PowerShell can wait on the inherited handle indefinitely even
    # after the database is ready.
    $postgresArguments = "-D `"$cluster`" -p $PostgresPort -c listen_addresses=127.0.0.1 -c ssl=on"
    $postgresProcess = Start-Process -FilePath $postgresExe -ArgumentList $postgresArguments -WorkingDirectory $runDir -RedirectStandardOutput $pgLog -RedirectStandardError (Join-Path $runDir 'postgres.stderr.log') -PassThru -WindowStyle Hidden
    $pgStarted = $true
    $pgDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $pgDeadline) {
        & $pgIsReady -h 127.0.0.1 -p $PostgresPort -U postgres -d postgres *> $null
        if ($LASTEXITCODE -eq 0) { break }
        if ($postgresProcess.HasExited) { throw 'PostgreSQL exited during startup' }
        Start-Sleep -Milliseconds 300
    }
    & $pgIsReady -h 127.0.0.1 -p $PostgresPort -U postgres -d postgres *> $null
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL readiness failed' }

    & $createDb -h 127.0.0.1 -p $PostgresPort -U postgres pageflow_wave38
    if ($LASTEXITCODE -ne 0) { throw 'PageFlowAI test database creation failed' }
    $pageflowDbUrl = "postgresql://postgres@127.0.0.1:$PostgresPort/pageflow_wave38"

    $customerEnvironment = @{
        'WAVE38_CUSTOMER_CORE_CANDIDATE' = $CustomerCoreCandidate
        'WAVE38_CUSTOMER_CORE_PORT' = [string]$CustomerCorePort
        'CUSTOMER_CORE_DB' = $customerDb
        'CUSTOMER_CORE_SESSION_SECRET_VALUE' = $sessionSecret
        'CUSTOMER_CORE_PAGEFLOW_PUBLIC_INTAKE_SECRET' = $deliverySecret
        'CUSTOMER_CORE_BOOTSTRAP_OWNER_PASSWORD' = $ownerPassword
        'CUSTOMER_CORE_BOOTSTRAP_ADMIN_PASSWORD' = $adminPassword
        'CUSTOMER_CORE_BOOTSTRAP_VIEWER_PASSWORD' = $viewerPassword
    }
    $customerProcess = Start-Process -FilePath $PythonExe -ArgumentList @((Join-Path $scriptRoot 'customer_core_http_test_server.py')) -WorkingDirectory $scriptRoot -Environment $customerEnvironment -RedirectStandardOutput $customerOut -RedirectStandardError $customerErr -PassThru -WindowStyle Hidden
    Wait-HttpReady "http://127.0.0.1:$CustomerCorePort/"

    $pageflowEnvironment = @{
        'WAVE38_PAGEFLOW_PORT' = [string]$PageFlowPort
        'DATABASE_URL' = $pageflowDbUrl
        'STORAGE_SECRET' = $storageSecret
        'PAGEFLOWAI_PUBLIC_FORM_CHALLENGE_SECRET' = $challengeSecret
        'PAGEFLOWAI_PUBLIC_FORM_MIN_SECONDS' = '0'
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_DELIVERY_ENABLED' = '1'
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_URL' = "http://127.0.0.1:$CustomerCorePort/api/integrations/pageflowai/public-intake"
        'PAGEFLOWAI_CUSTOMER_CORE_INTAKE_SECRET' = $deliverySecret
        'PAGEFLOWAI_CUSTOMER_CORE_ALLOWED_HOSTS' = '127.0.0.1'
        'PAGEFLOWAI_INTAKE_WORKER_TOKEN' = $workerToken
    }
    $pageflowProcess = Start-Process -FilePath $PythonExe -ArgumentList @((Join-Path $scriptRoot 'pageflow_http_test_server.py')) -WorkingDirectory $scriptRoot -Environment $pageflowEnvironment -RedirectStandardOutput $pageflowOut -RedirectStandardError $pageflowErr -PassThru -WindowStyle Hidden
    Wait-HttpReady "http://127.0.0.1:$PageFlowPort/api/public/pageflowai/application-challenge" 120

    $uiEnvironment = @{ 'NODE_PATH' = $NodeModules }
    $uiArgs = @(
        (Join-Path $scriptRoot 'pageflow_public_application_ui_e2e.js'),
        "http://127.0.0.1:$PageFlowPort",
        $runDir
    )
    $ui = Start-Process -FilePath $NodeExe -ArgumentList $uiArgs -WorkingDirectory $scriptRoot -Environment $uiEnvironment -RedirectStandardOutput $uiOut -RedirectStandardError $uiErr -PassThru -Wait -WindowStyle Hidden
    if ($ui.ExitCode -ne 0) { throw "UI E2E failed; see $uiErr" }

    $clientEnvironment = @{
        'WAVE38_OWNER_PASSWORD' = $ownerPassword
        'WAVE38_OWNER_NEW_PASSWORD' = $ownerNewPassword
    }
    $clientArgs = @(
        (Join-Path $scriptRoot 'pageflow_http_process_e2e.py'),
        '--pageflow-url', "http://127.0.0.1:$PageFlowPort",
        '--customer-core-url', "http://127.0.0.1:$CustomerCorePort",
        '--pageflow-database-url', $pageflowDbUrl,
        '--customer-core-db', $customerDb,
        '--output', $e2eResult
    )
    $client = Start-Process -FilePath $PythonExe -ArgumentList $clientArgs -WorkingDirectory $scriptRoot -Environment $clientEnvironment -RedirectStandardOutput $clientOut -RedirectStandardError $clientErr -PassThru -Wait -WindowStyle Hidden
    if ($client.ExitCode -ne 0) { throw "HTTP E2E failed; see $clientErr" }

    Stop-Child $pageflowProcess
    Stop-Child $customerProcess

    & $pgDump -h 127.0.0.1 -p $PostgresPort -U postgres -Fc -f $pageflowDump pageflow_wave38
    if ($LASTEXITCODE -ne 0) { throw 'PageFlowAI pg_dump failed' }
    & $pgDump -h 127.0.0.1 -p $PostgresPort -U postgres --schema-only -f $pageflowSchema pageflow_wave38
    if ($LASTEXITCODE -ne 0) { throw 'PageFlowAI schema dump failed' }
    & $createDb -h 127.0.0.1 -p $PostgresPort -U postgres pageflow_wave38_restore
    if ($LASTEXITCODE -ne 0) { throw 'PageFlowAI restore database creation failed' }
    & $pgRestore -h 127.0.0.1 -p $PostgresPort -U postgres -d pageflow_wave38_restore $pageflowDump
    if ($LASTEXITCODE -ne 0) { throw 'PageFlowAI pg_restore failed' }
    Copy-Item -LiteralPath $customerDb -Destination $customerRestore

    $restoredDbUrl = "postgresql://postgres@127.0.0.1:$PostgresPort/pageflow_wave38_restore"
    $recoveryArgs = @(
        (Join-Path $scriptRoot 'pageflow_http_recovery_verify.py'),
        '--restored-pageflow-database-url', $restoredDbUrl,
        '--customer-core-original', $customerDb,
        '--customer-core-restore', $customerRestore,
        '--output', $recoveryResult
    )
    $recovery = Start-Process -FilePath $PythonExe -ArgumentList $recoveryArgs -WorkingDirectory $scriptRoot -RedirectStandardOutput $recoveryOut -RedirectStandardError $recoveryErr -PassThru -Wait -WindowStyle Hidden
    if ($recovery.ExitCode -ne 0) { throw "Recovery verification failed; see $recoveryErr" }

    $e2e = Get-Content -Raw -LiteralPath $e2eResult | ConvertFrom-Json
    $recoveryEvidence = Get-Content -Raw -LiteralPath $recoveryResult | ConvertFrom-Json
    $uiEvidence = Get-Content -Raw -LiteralPath $uiResult | ConvertFrom-Json
    if ($e2e.status -ne 'PASS' -or $recoveryEvidence.status -ne 'PASS' -or $uiEvidence.status -ne 'PASS') { throw 'Wave38 acceptance did not pass' }

    [pscustomobject]@{
        status = 'PASS'
        run_id = $runId
        exact_candidate = (git -C $scriptRoot rev-parse HEAD)
        e2e_checks = @($e2e.checks.PSObject.Properties).Count
        ui_checks = @($uiEvidence.checks.PSObject.Properties).Count
        recovery_checks = @($recoveryEvidence.checks.PSObject.Properties).Count
        evidence_dir = $runDir
        external_send = $false
        production_change = $false
        secret_persisted = $false
    } | ConvertTo-Json -Depth 4
} finally {
    Stop-Child $pageflowProcess
    Stop-Child $customerProcess
    if ($pgStarted) {
        $pgStopArguments = "-D `"$cluster`" stop -m fast"
        $pgStop = Start-Process -FilePath $pgCtl -ArgumentList $pgStopArguments -WorkingDirectory $runDir -PassThru -Wait -WindowStyle Hidden
        if ($pgStop.ExitCode -ne 0 -and $null -ne $postgresProcess -and -not $postgresProcess.HasExited) {
            Stop-Process -Id $postgresProcess.Id -Force
        }
    }
    $challengeSecret = $null
    $deliverySecret = $null
    $workerToken = $null
    $storageSecret = $null
    $sessionSecret = $null
    $ownerPassword = $null
    $ownerNewPassword = $null
    $adminPassword = $null
    $viewerPassword = $null
}
