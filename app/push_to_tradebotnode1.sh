#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/ptulasi010-cmyk/tradebotnode1.git"
BRANCH="main"

if [ ! -d ".git" ]; then
  git init -b "$BRANCH"
fi

git add .

if ! git diff --cached --quiet; then
  git commit -m "feat: nifty200-paper-trader v7.0.8 unified selector, news scanner & 90d strategy ratings"
fi

if git remote get-url origin >/dev/null 2>&1; then
  git remote set-url origin "$REPO_URL"
else
  git remote add origin "$REPO_URL"
fi

git branch -M "$BRANCH"
git push -u origin "$BRANCH"
echo "[OK] Pushed cleanly to $REPO_URL ($BRANCH)"
