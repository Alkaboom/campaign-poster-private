"""Instagram, Facebook Page, Facebook profile and YouTube through social-auto-upload (sau).

sau is the maintained open-source uploader we reuse (github.com/dreammis/social-auto-upload).
It keeps one saved browser session per account in engine/social-auto-upload/cookies/.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from campaign_poster import paths
from campaign_poster.platforms.base import Adapter, UploadJob, UploadResult

SAU_NAMES = {
    "instagram": "instagram",
    "facebook_page": "facebook-page",
    "facebook": "facebook",
    "youtube": "youtube",
}
URL_RE = re.compile(
    r"https://(?:www\.)?(?:instagram\.com/(?:p|reel)/[\w-]+/?|facebook\.com/\S+|youtu\.be/[\w-]+|youtube\.com/(?:watch\?v=|shorts/)[\w-]+)"
)
UPLOAD_TIMEOUT_S = int(os.environ.get("CP_UPLOAD_TIMEOUT", "1800"))


def find_uv() -> str | None:
    for cand in (shutil.which("uv"), "/opt/homebrew/bin/uv", "/usr/local/bin/uv", str(Path.home() / ".local/bin/uv")):
        if cand and Path(cand).exists():
            return cand
    return None


def sau_base_cmd() -> list[str]:
    uv = find_uv()
    if not uv:
        raise RuntimeError("uv not found. Run setup/mac-setup.sh first.")
    if not (paths.ENGINE_DIR / "sau_cli.py").exists():
        raise RuntimeError(f"social-auto-upload not found at {paths.ENGINE_DIR}. Run setup/mac-setup.sh first.")
    return [uv, "run", "--project", str(paths.ENGINE_DIR), "sau"]


def split_title_desc(job: UploadJob) -> tuple[str, str]:
    """First non-empty line becomes the title, the rest the description."""
    lines = job.body.splitlines()
    for i, line in enumerate(lines):
        if line.strip():
            return line.strip(), "\n".join(lines[i + 1:]).strip()
    return job.title, ""


def build_upload_cmd(job: UploadJob, result_file: Path) -> list[str]:
    sau = SAU_NAMES[job.platform]
    cmd = [sau, "upload-video", "--account", job.profile, "--file", str(job.video)]
    tags = ",".join(job.hashtags)
    if job.platform == "youtube":
        cmd += ["--title", job.title[:100], "--desc", job.full_caption, "--visibility", job.visibility]
    else:
        first, rest = split_title_desc(job)
        cmd += ["--title", first]
        if rest:
            cmd += ["--desc", rest]
    if tags:
        cmd += ["--tags", tags]
    if job.platform == "facebook_page":
        cmd += ["--page", job.page or ""]
    if job.platform in ("instagram", "facebook_page"):
        cmd += ["--result", str(result_file)]
    cmd.append("--headless" if job.headless else "--headed")
    return cmd


def parse_sau_output(returncode: int, stdout: str, result_file: Path | None) -> UploadResult:
    data: dict = {}
    if result_file and result_file.exists():
        try:
            data = json.loads(result_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    if not data:
        # sau prints a pretty JSON object for some platforms; take the last one
        starts = [m.start() for m in re.finditer(r"^\{", stdout, re.MULTILINE)]
        for start in reversed(starts):
            try:
                data = json.loads(stdout[start:stdout.index("\n}", start) + 2])
                break
            except (ValueError, json.JSONDecodeError):
                continue
    url = data.get("post_url") or data.get("url") or data.get("content_url")
    if not url:
        m = URL_RE.search(stdout)
        url = m.group(0) if m else None
    if returncode != 0:
        tail = " | ".join(ln.strip() for ln in stdout.strip().splitlines()[-3:])
        return UploadResult("failed", url, f"sau exit {returncode}: {tail}"[:500], extra=data)
    status = str(data.get("status") or "submitted")
    if status in ("submission_unknown", "not_submitted"):
        return UploadResult("unknown", url, f"sau status {status}: check the account before retrying", extra=data)
    return UploadResult(status, url, "", extra=data)


class SauAdapter(Adapter):
    def __init__(self, platform: str):
        self.platform = platform
        self.sau_name = SAU_NAMES[platform]

    def _run(self, args: list[str], log_name: str, timeout: int | None = None) -> tuple[int, str]:
        paths.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        run_log = paths.LOGS_DIR / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}_{log_name}.log"
        run_log.parent.mkdir(parents=True, exist_ok=True)
        cmd = sau_base_cmd() + args
        try:
            proc = subprocess.run(
                cmd, check=False, cwd=paths.ENGINE_DIR, capture_output=True, text=True, timeout=timeout,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            )
            out = (proc.stdout or "") + (proc.stderr or "")
            code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            out = f"timed out after {timeout}s\n{exc.stdout or ''}{exc.stderr or ''}"
            code = 124
        run_log.write_text(out, encoding="utf-8")
        return code, out

    def session_file(self, profile: str) -> Path:
        """Where sau keeps this account's saved browser session (cookies, no password)."""
        return paths.ENGINE_DIR / "cookies" / f"{self.sau_name}_{profile}.json"

    def login(self, profile: str) -> bool:
        cmd = sau_base_cmd() + [self.sau_name, "login", "--account", profile, "--headed"]
        print(f"Opening a browser for {self.platform}:{profile}. Log in yourself in that window.")
        return subprocess.run(cmd, check=False, cwd=paths.ENGINE_DIR).returncode == 0

    def check(self, profile: str) -> bool:
        if not self.session_file(profile).exists():
            return False
        code, out = self._run([self.sau_name, "check", "--account", profile], f"check_{self.platform}_{profile}", 300)
        return code == 0 and "invalid" not in out.lower()

    def upload(self, job: UploadJob) -> UploadResult:
        if not self.session_file(job.profile).exists():
            return UploadResult("failed", None, f"not logged in: run `campaign-poster login {job.platform}:{job.profile}`")
        result_file = paths.LOGS_DIR / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}_{job.platform}_{job.profile}.json"
        result_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            code, out = self._run(build_upload_cmd(job, result_file), f"upload_{job.platform}_{job.profile}", UPLOAD_TIMEOUT_S)
        except RuntimeError as exc:
            return UploadResult("failed", None, str(exc))
        res = parse_sau_output(code, out, result_file)
        if not res.ok:
            res.detail += f" (full log in {paths.LOGS_DIR / 'runs'})"
        return res
