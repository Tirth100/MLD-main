# Replaces the placeholder domain "app.example.com" with your real hostname in every
# file that needs it (App Platform spec, Windows/Linux/macOS agents, deployment guide).
#
#   powershell -ExecutionPolicy Bypass -File deploy\set-domain.ps1 -Domain app.yourdomain.com
#
# Run it once, from anywhere, before deploying and before rebuilding the agents.
param(
    [Parameter(Mandatory = $true)][string]$Domain
)
$ErrorActionPreference = 'Stop'

$Domain = $Domain.Trim().ToLower() -replace '^https?://', '' -replace '/+$', ''
if ($Domain -notmatch '^[a-z0-9.-]+\.[a-z]{2,}$') { throw "'$Domain' does not look like a hostname" }

$root = Split-Path -Parent $PSScriptRoot
$files = @(
    '.do\app.yaml',
    'mld-agent-dotnet\Configuration\AgentConfiguration.cs',
    'mld-agent-dotnet\Services\BackendClient.cs',
    'mld-agent-dotnet\Tray\TrayController.cs',
    'mld-agent-linux\install.sh',
    'mld-agent-linux\mld_agent_linux.py',
    'mld-agent-macos\MLDAgent.swift',
    'mld-agent-macos\install.sh',
    'deploy\DIGITALOCEAN_DEPLOYMENT.md'
)
$utf8 = New-Object System.Text.UTF8Encoding $false
foreach ($rel in $files) {
    $path = Join-Path $root $rel
    $text = [IO.File]::ReadAllText($path)
    $count = ([regex]::Matches($text, [regex]::Escape('app.example.com'))).Count
    if ($count -gt 0) {
        [IO.File]::WriteAllText($path, $text.Replace('app.example.com', $Domain), $utf8)
    }
    '{0,3} replaced  {1}' -f $count, $rel
}
"Done. Domain is now $Domain. Rebuild MLD-Agent.exe and re-upload it to Spaces."
