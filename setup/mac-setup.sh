#!/bin/bash
# One-time setup on a Mac (Apple Silicon or Intel). Safe to run again.
# Installs: Homebrew tools (uv, git), the kit's Python env, social-auto-upload (pinned), Chromium.
set -euo pipefail
KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SAU_REPO="https://github.com/dreammis/social-auto-upload.git"
SAU_COMMIT="ea113097bd14956975129f0008ecccd221d02218"   # tested version, 27 Nov 2026
ENGINE="$KIT/engine/social-auto-upload"

echo "==> Kit folder: $KIT"
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is missing. Install it from https://brew.sh then run this again." >&2
  exit 1
fi
echo "==> Installing uv, git and ffmpeg with Homebrew (skips what you already have)"
brew list uv >/dev/null 2>&1 || brew install uv
command -v git >/dev/null 2>&1 || brew install git
command -v ffprobe >/dev/null 2>&1 || brew install ffmpeg

echo "==> Kit Python environment (.venv, Python 3.12)"
cd "$KIT"
[ -x .venv/bin/python ] || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r setup/requirements.txt

echo "==> social-auto-upload (uploader engine) at $ENGINE"
mkdir -p "$KIT/engine"
if [ ! -d "$ENGINE/.git" ]; then
  git clone "$SAU_REPO" "$ENGINE"
fi
git -C "$ENGINE" fetch --quiet origin || true
git -C "$ENGINE" checkout --quiet --force "$SAU_COMMIT"
[ -f "$ENGINE/conf.py" ] || cp "$ENGINE/conf.example.py" "$ENGINE/conf.py"
echo "==> Applying small login-check fixes to the engine"
python3 "$KIT/setup/patch_engine.py" "$ENGINE"
(cd "$ENGINE" && uv sync)

echo "==> Browser (Chromium for automation)"
.venv/bin/python -m patchright install chromium
(cd "$ENGINE" && uv run patchright install chromium)

mkdir -p "$KIT/profiles" "$KIT/logs"
chmod 700 "$KIT/profiles"
chmod +x "$KIT/bin/campaign-poster"

echo "==> Desktop launcher (double-click to open the dashboard)"
if [ -d "$HOME/Desktop" ]; then
  LAUNCHER="$HOME/Desktop/Campaign Poster.command"
  printf '#!/bin/bash\n# Opens the Campaign Poster dashboard (keep this window open while you use it).\nexec "%s/bin/campaign-poster" ui\n' "$KIT" > "$LAUNCHER"
  chmod +x "$LAUNCHER"
fi

echo "==> Example campaigns"
"$KIT/bin/campaign-poster" init-examples

cat <<MSG

Done. Next:
  1. Edit ~/Campaigns/cantina/campaign.json and ~/Campaigns/pump-it/campaign.json (your profile names).
  2. Log in once per account:   $KIT/bin/campaign-poster login tiktok:cantina_tt   (etc.)
  3. Check logins:             $KIT/bin/campaign-poster check
  4. Start watching:           $KIT/bin/campaign-poster watch
  Or use the dashboard:        $KIT/bin/campaign-poster ui   (or double-click "Campaign Poster" on your Desktop)
MSG
