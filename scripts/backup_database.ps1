$ErrorActionPreference = 'Stop'
$server = if ($env:EXPENSE_SPLITTER_SERVER_URL) { $env:EXPENSE_SPLITTER_SERVER_URL.TrimEnd('/') } else { 'http://127.0.0.1:8000' }
$token = $env:EXPENSE_SPLITTER_TOKEN
if ([string]::IsNullOrWhiteSpace($token) -or $token.Length -lt 32) { throw 'Set EXPENSE_SPLITTER_TOKEN to the workspace admin token.' }
$directory = if ($env:EXPENSE_SPLITTER_BACKUP_DIRECTORY) { $env:EXPENSE_SPLITTER_BACKUP_DIRECTORY } else { Join-Path (Get-Location) 'backups' }
New-Item -ItemType Directory -Path $directory -Force | Out-Null
$extension = if ($env:EXPENSE_SPLITTER_DATABASE_URL) { 'dump' } else { 'sqlite3' }
$destination = Join-Path $directory ("trip-expense-backup-{0}.{1}" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $extension)
Invoke-WebRequest -Uri "$server/api/admin/database-backup" -Headers @{ Authorization = "Bearer $token" } -OutFile $destination
Write-Output "Backup saved to $destination"
