# One-line upgrade for Hive installs that have no update button yet (v0.1, v0.2).
# Paste this into PowerShell:
#
#   irm https://raw.githubusercontent.com/TheFemboyMochi/hive-beta/main/upgrade.ps1 | iex
#
# It finds your Hive folder, downloads the newest release over it and keeps
# your .env, config.toml, User.md, terms.txt, memory (data) and personas.
# After this, updates are a button inside Hive.

$ErrorActionPreference = "Stop"
$repo = "TheFemboyMochi/hive-beta"

function Test-HiveFolder($dir) {
  (Test-Path (Join-Path $dir "src\jarvis")) -and (Test-Path (Join-Path $dir ".venv\Scripts\python.exe"))
}

$root = $null
if (Test-HiveFolder (Get-Location).Path) {
  $root = (Get-Location).Path
} else {
  Write-Host "Looking for your Hive folder ..."
  $found = @()
  $places = @("$HOME\Desktop", "$HOME\Downloads", "$HOME\Documents")
  if ($env:OneDrive) { $places += @("$env:OneDrive\Desktop", "$env:OneDrive\Documents") }
  foreach ($place in $places) {
    if (Test-Path $place) {
      if (Test-HiveFolder $place) { $found += $place }
      $found += Get-ChildItem $place -Directory -Recurse -Depth 2 -ErrorAction SilentlyContinue |
        Where-Object { Test-HiveFolder $_.FullName } | ForEach-Object { $_.FullName }
    }
  }
  $found += Get-ChildItem $HOME -Directory -ErrorAction SilentlyContinue |
    Where-Object { Test-HiveFolder $_.FullName } | ForEach-Object { $_.FullName }
  $found = @($found | Sort-Object -Unique)
  if ($found.Count -eq 0) {
    Write-Host "Could not find a Hive folder. Open PowerShell inside your Hive folder and paste the line again."
    return
  }
  if ($found.Count -eq 1) {
    $root = $found[0]
  } else {
    Write-Host "Found more than one Hive folder:"
    for ($i = 0; $i -lt $found.Count; $i++) { Write-Host ("  {0}) {1}" -f ($i + 1), $found[$i]) }
    $pick = Read-Host "Which one should be updated? (number)"
    $root = $found[[int]$pick - 1]
  }
}

Write-Host "Updating Hive in $root"
$script = Join-Path $env:TEMP "hive-update.py"
Invoke-WebRequest "https://raw.githubusercontent.com/$repo/main/src/jarvis/update.py" -OutFile $script -UseBasicParsing
& (Join-Path $root ".venv\Scripts\python.exe") -X utf8 $script $root --repo $repo
Remove-Item $script -ErrorAction SilentlyContinue
if ($LASTEXITCODE -eq 0) { Write-Host "All done. Start Hive the usual way." }
