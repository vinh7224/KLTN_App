# Run from the extracted project after installing Git and GitHub CLI.
# Creates a NEW private repository. Never overwrites the old KLTN_App repo.
param([string]$Repository = "vinh7224/KLTN_SmartEnergy")
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if ($Repository -notmatch '^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$' -or $Repository -match '/KLTN_App$') { throw "Use a new owner/repository name." }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Install Git first: https://git-scm.com/download/win" }
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw "Install GitHub CLI first: https://cli.github.com/" }
gh auth status
if ($LASTEXITCODE -ne 0) { throw "Run gh auth login first; do not paste tokens in chat." }
if (Test-Path .git) { throw "Git repository already exists in this folder. Inspect it manually; no overwrite performed." }
# Prevent accidentally publishing this as a nested directory in another repo.
$oldPreference = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$inside = git rev-parse --show-toplevel 2>$null
$insideExit = $LASTEXITCODE
$ErrorActionPreference = $oldPreference
if ($insideExit -eq 0) { throw "Extract the new project outside another Git repository." }
$ErrorActionPreference = "Continue"
$existing = gh repo view $Repository --json nameWithOwner 2>$null
$existingExit = $LASTEXITCODE
$ErrorActionPreference = $oldPreference
if ($existingExit -eq 0) { throw "Remote repository already exists. Use a different name." }
git init -b main
if ($LASTEXITCODE -ne 0) { throw "git init failed" }
# Explicit whitelist: local data, .env, credentials and virtualenv are not staged.
git add -- .gitignore README.md VALIDATION.txt Start.cmd Demo.cmd Publish-GitHub.ps1 requirements-mqtt.txt common.py pipeline_v3.py aggregate_v5.py studio.py app.py db web grafana tests
if ($LASTEXITCODE -ne 0) { throw "git add failed" }
git diff --cached --name-only
if ((Read-Host "Create PRIVATE repository $Repository with these files? (YES)") -cne "YES") { throw "Cancelled. No remote created." }
git commit -m "Initial SmartEnergy Studio MVP"
if ($LASTEXITCODE -ne 0) { throw "Commit failed. Check git user.name and user.email, then complete publishing manually." }
gh repo create $Repository --private --source . --remote origin --push
if ($LASTEXITCODE -ne 0) { throw "GitHub creation/push failed. Inspect gh repo view and git remote -v before retrying." }
gh repo view $Repository --json url,visibility
