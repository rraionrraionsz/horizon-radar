"""Restore the public archive, check publication inputs and prepare the optional notification."""

import argparse
import asyncio
from datetime import date
import html
from ipaddress import ip_address
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit, parse_qs

POST = re.compile(r"(\d{4}-\d{2}-\d{2})-summary-zh\.md")
SUMMARY_DIR = Path("data/summaries")
IP_LITERAL = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|(?<=\[)[0-9a-fA-F:]+(?=\])")
SENSITIVE = re.compile(
    r"(?i)(?:\b(?:localhost|[\w.-]+\.(?:internal|local|lan))\b"
    r"|[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b"
    r"|(?:access_token|api_key|sign|signature|token)=\S+"
    r"|\b(?:sk-[a-z0-9_-]{18,}|gh[pousr]_[a-z0-9]{20,}|github_pat_\w+|AIza[\w-]{30,}|SEC[a-f0-9]{32,})\b"
    r"|https?://[^/\s]+@|-----BEGIN [\w ]*PRIVATE KEY-----)"
)


def restore(archive: Path, target: Path = SUMMARY_DIR) -> int:
    """Jekyll posts already contain the H2/H3 links parsed by history_search."""
    target.mkdir(parents=True, exist_ok=True)
    count = 0
    for post in (archive / "_posts").glob("*-summary-zh.md"):
        match = POST.fullmatch(post.name)
        if not match or post.is_symlink():
            continue
        day = date.fromisoformat(match[1])
        (target / f"horizon-{day}-zh.md").write_bytes(post.read_bytes())
        count += 1
    return count


def _non_public_ip(text: str) -> bool:
    for match in IP_LITERAL.finditer(text):
        try:
            if not ip_address(match[0]).is_global:
                return True
        except ValueError:
            continue
    return False


def check_public_tree(root: Path) -> None:
    """Fail closed without printing matching text, file names or secret values."""
    if not root.is_dir():
        raise ValueError("Missing Pages input")
    blocked = [os.getenv(name, "").strip() for name in (
        "OPENAI_API_KEY", "GOOGLE_API_KEY", "GITHUB_TOKEN", "DINGTALK_WEBHOOK_SECRET",
        "HORIZON_WEBHOOK_URL",
    )]
    if blocked[-1]:
        try:
            blocked.extend(parse_qs(urlsplit(blocked[-1]).query).get("access_token", []))
        except ValueError:
            pass
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Symlinks are not allowed in Pages")
        if not path.is_file():
            continue
        value = path.read_text(encoding="utf-8")
        decoded = unquote(html.unescape(value)).replace("\\_", "_")
        if (SENSITIVE.search(decoded) or _non_public_ip(decoded)
                or any(secret and (secret in value or secret in decoded) for secret in blocked)):
            raise ValueError("Potential private data in Pages content")


async def notify() -> bool:
    from src.services.webhook import WebhookNotifier
    from src.storage.manager import StorageManager

    config = StorageManager().load_config().webhook
    posts = list(Path("docs/_posts").glob("*-summary-zh.md"))
    if not config or not config.enabled or not posts:
        print("没有新日报或未启用钉钉，跳过推送。")
        return True
    # docs contains only this run's post. Restored files live in data/summaries.
    if len(posts) != 1 or not (match := POST.fullmatch(posts[0].name)):
        return False
    day = date.fromisoformat(match[1])
    summary = (SUMMARY_DIR / f"horizon-{day}-zh.md").read_text(encoding="utf-8")
    result = await WebhookNotifier(config).notify(
        {"summary": summary, "date": day.isoformat(), "language": "zh"}
    )
    return result.sent


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["restore", "check", "notify"])
    parser.add_argument("directory", type=Path, nargs="?", default=Path("docs"))
    args = parser.parse_args()
    try:
        if args.command == "restore":
            print(f"已恢复 {restore(args.directory)} 期日报。")
        elif args.command == "check":
            check_public_tree(args.directory)
            print("已通过发布前检查。")
        elif not asyncio.run(notify()):
            raise SystemExit("钉钉投递失败，已发布的日报不受影响。")
    except Exception:
        raise SystemExit(f"步骤 {args.command} 失败，已隐藏原始错误。") from None
