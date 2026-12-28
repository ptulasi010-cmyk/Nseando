$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/ptulasi010-cmyk/tradebotnode1.git"
$Branch = "main"

if (-not (Test-Path ".git")) {
    git init -b $Branch
}

git add .

$staged = git diff --cached --name-only
if ($staged) {
    git commit -m "feat: nifty200-paper-trader v7.0.8 unified selector, news scanner & 90d strategy ratings"
}

$existingRemote = git remote 2>$null
if ($existingRemote -contains "origin") {
    git remote set-url origin $RepoUrl
} else {
    git remote add origin $RepoUrl
}

git branch -M $Branch
git push -u origin $Branch
Write-Host "[OK] Pushed cleanly to $RepoUrl ($Branch)"
