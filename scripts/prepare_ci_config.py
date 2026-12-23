"""Build a runtime template without ever serializing secret values."""

import json
import os
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def prepare(data_dir: Path, env: Mapping[str, str]) -> dict:
    config = json.loads((data_dir / "config.github.json").read_text(encoding="utf-8"))
    target = data_dir / "config.json"
    models = []
    for model in config["ai"]["models"]:
        value = env.get(model["api_key_env"], "")
        if value and not any(char.isspace() for char in value):
            models.append(model)
    if not models:
        raise ValueError("请在 GitHub Secrets 设置 OPENAI_API_KEY 或 GEMINI_API_KEY，至少一项非空且不含空白。")
    config["ai"]["models"] = models
    webhook = config["webhook"]
    webhook["enabled"] = bool(env.get(webhook["url_env"], "").strip())
    if not webhook["enabled"]:
        print("DINGTALK_WEBHOOK_URL 为空，已关闭钉钉通知，日报照常生成。")
    target.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return config


if __name__ == "__main__":
    try:
        prepare(ROOT / "data", os.environ)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
