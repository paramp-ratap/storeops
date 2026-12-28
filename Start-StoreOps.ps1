param(
    [ValidateRange(1, 65535)]
    [int] $Port = 8765,

    [ValidateSet('CentralFinance', 'WestFinance', 'Operations')]
    [string] $CopyCredential
)

$ErrorActionPreference = 'Stop'
$storeOpsProfile = Join-Path $env:LOCALAPPDATA 'StoreOps'
$storeOpsCredentialFile = Join-Path $storeOpsProfile 'credentials.clixml'
$storeOpsAccounts = @{
    CentralFinance = 'FDE_CENTRAL_TOKEN'
    WestFinance = 'FDE_WEST_TOKEN'
    Operations = 'FDE_OPERATIONS_TOKEN'
}

if (-not (Test-Path -LiteralPath $storeOpsCredentialFile)) {
    New-Item -ItemType Directory -Force -Path $storeOpsProfile | Out-Null
    $storeOpsCredentials = @{}
    $storeOpsRandom = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        foreach ($storeOpsAccount in $storeOpsAccounts.Keys) {
            $storeOpsBytes = New-Object byte[] 32
            $storeOpsRandom.GetBytes($storeOpsBytes)
            $storeOpsToken = [Convert]::ToBase64String($storeOpsBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
            $storeOpsSecret = ConvertTo-SecureString -String $storeOpsToken -AsPlainText -Force
            $storeOpsCredentials[$storeOpsAccount] = [pscredential]::new($storeOpsAccount, $storeOpsSecret)
        }
        $storeOpsCredentials | Export-Clixml -LiteralPath $storeOpsCredentialFile -NoClobber
    } finally {
        $storeOpsRandom.Dispose()
    }
}

$storeOpsCredentials = Import-Clixml -LiteralPath $storeOpsCredentialFile
if ($CopyCredential) {
    Set-Clipboard -Value ($storeOpsCredentials[$CopyCredential].GetNetworkCredential().Password)
    Write-Output "Copied the $CopyCredential credential to the clipboard."
    return
}

$storeOpsPriorEnvironment = @{}
try {
    foreach ($storeOpsAccount in $storeOpsAccounts.Keys) {
        $storeOpsVariable = $storeOpsAccounts[$storeOpsAccount]
        $storeOpsPriorEnvironment[$storeOpsVariable] = [Environment]::GetEnvironmentVariable($storeOpsVariable)
        [Environment]::SetEnvironmentVariable(
            $storeOpsVariable, $storeOpsCredentials[$storeOpsAccount].GetNetworkCredential().Password
        )
    }
    & python (Join-Path $PSScriptRoot 'app.py') --port $Port
    if ($LASTEXITCODE) {
        throw "StoreOps exited with code $LASTEXITCODE."
    }
} finally {
    foreach ($storeOpsVariable in $storeOpsPriorEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($storeOpsVariable, $storeOpsPriorEnvironment[$storeOpsVariable])
    }
}
