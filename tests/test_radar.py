"""Offline acceptance tests for the published Chinese digest."""

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from itertools import product
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, quote_plus, urlsplit

import httpx
import pytest
import yaml

from scripts import pages
from scripts.prepare_ci_config import prepare
from src.ai.client import create_ai_client
from src.models import Config
from src.orchestrator import HorizonOrchestrator
from src.processing.history import HistorySearchTool, exclude_recent_urls
from src.services import webhook
from src.storage.manager import StorageManager

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "data/config.github.json"
HOME_URL = "https://rraionrraionsz.github.io/horizon-radar/"
ENDPOINT = "https://oapi.dingtalk.com/robot/send"
HOOK = ENDPOINT + "?access_token=mock-only"
SECRET = "SEC" + "fixture"
WORKFLOW = (ROOT / ".github/workflows/daily-summary.yml").read_text()


def test_actions_secret_contract():
    """Check both sides of each mapping so renames cannot silently disable a step."""
    steps = yaml.safe_load(WORKFLOW)["jobs"]["build"]["steps"]
    by_name = {step["name"]: step for step in steps if "name" in step}
    models = {"OPENAI_API_KEY", "GOOGLE_API_KEY"}
    robot = {"HORIZON_WEBHOOK_URL", "DINGTALK_WEBHOOK_SECRET"}
    expected = models | robot | {"GITHUB_TOKEN"}
    assert set(re.findall(r"secrets\.([A-Za-z0-9_]+)", WORKFLOW)) == expected
    contracts = {
        "Prepare runtime config": models | {"HORIZON_WEBHOOK_URL"},
        "Generate Chinese digest": models | {"GITHUB_TOKEN"},
        "Check publication inputs": expected,
        "Optional DingTalk delivery": robot,
    }
    for name, keys in contracts.items():
        assert by_name[name]["env"] == {k: "${{ secrets." + k + " }}" for k in keys}
    assert by_name["Persist Jekyll sources and daily history"]["with"]["github_token"] == (
        "${{ secrets.GITHUB_TOKEN }}"
    )
    readme = (ROOT / "README.md").read_text()
    assert all(f"| `{key}` |" in readme for key in expected)


@pytest.mark.parametrize("template", [TEMPLATE, ROOT / "data/config.example.json"])
def test_template_has_exact_summary_and_pages_links(template):
    site = yaml.safe_load((ROOT / "docs/_config.yml").read_text())
    assert site["url"] + site["baseurl"] + "/" == HOME_URL
    config = json.loads(template.read_text())["webhook"]
    assert config["url_env"] == "HORIZON_WEBHOOK_URL"
    assert config["delivery"] == "summary" and config["languages"] == ["zh"]
    markdown = config["request_body"]["markdown"]
    assert all(v.startswith("Horizon #{date}") for v in markdown.values())
    assert markdown["text"].splitlines().count("#{summary?limit=12000&split=---}") == 1
    assert f"]({HOME_URL})" in markdown["text"]
    assert f"]({HOME_URL}daily/#{{date}}/)" in markdown["text"]


@pytest.mark.parametrize("dual", [False, True])
def test_standalone_config_and_sdk_keys(tmp_path, monkeypatch, dual):
    """Use the real config script and provider adapters, replacing only the SDKs."""
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(TEMPLATE, data)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = shutil.copy(ROOT / "scripts/prepare_ci_config.py", scripts)
    env = {"GOOGLE_API_KEY": "mock-google"}
    if dual:
        env["OPENAI_API_KEY"] = "mock-openai"
    result = subprocess.run([sys.executable, script], cwd=tmp_path, env=env,
                            text=True, capture_output=True, check=True)
    assert "HORIZON_WEBHOOK_URL" in result.stdout
    config = StorageManager(str(data)).load_config()
    assert not config.webhook.enabled
    assert [m.api_key_env for m in config.ai.models] == (
        ["OPENAI_API_KEY"] * dual + ["GOOGLE_API_KEY"]
    )
    calls = []

    def openai(*, api_key):
        calls.append(("openai", api_key))
        create = AsyncMock(side_effect=httpx.ConnectError("offline"))
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    def google(*, api_key):
        calls.append(("gemini", api_key))
        generate = AsyncMock(return_value=SimpleNamespace(text="ok"))
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))

    monkeypatch.setattr("src.ai.client.AsyncOpenAI", openai)
    monkeypatch.setattr("src.ai.client.genai.Client", google)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    client = create_ai_client(config.ai)
    assert asyncio.run(client.complete("system", "user")) == "ok"
    assert calls == [("openai", "mock-openai")] * dual + [("gemini", "mock-google")]


@pytest.mark.parametrize("name", [
    "GOOGLE_API_KEY", "DINGTALK_WEBHOOK_SECRET", "HORIZON_WEBHOOK_URL", "GITHUB_TOKEN",
])
def test_publication_guard_catches_injected_secret_values(tmp_path, monkeypatch, name):
    marker = "mock-confidential"
    value = ENDPOINT + "?access_token=" + marker if name == "HORIZON_WEBHOOK_URL" else marker
    monkeypatch.setenv(name, value)
    (tmp_path / "index.html").write_text(marker)
    with pytest.raises(ValueError, match="Potential private data") as exc:
        pages.check_public_tree(tmp_path)
    assert marker not in str(exc.value)


@pytest.mark.parametrize("openai,gemini,hook,secret", product([False, True], repeat=4))
def test_runtime_matrix(tmp_path, capsys, openai, gemini, hook, secret):
    shutil.copy(TEMPLATE, tmp_path)
    env = {
        "OPENAI_API_KEY": "mock-primary" if openai else "",
        "GOOGLE_API_KEY": "mock-backup" if gemini else "  ",
        "HORIZON_WEBHOOK_URL": HOOK if hook else "\t",
        "DINGTALK_WEBHOOK_SECRET": SECRET if secret else "",
    }
    target = tmp_path / "config.json"
    if not (openai or gemini):
        with pytest.raises(ValueError, match="OPENAI_API_KEY.*GOOGLE_API_KEY"):
            prepare(tmp_path, env)
        assert not target.exists()
        return
    prepare(tmp_path, env)
    config = Config.model_validate_json(target.read_text())
    assert config.ai.languages == ["zh"]
    assert [m.provider.value for m in config.ai.models] == (
        ["openai"] * openai + ["gemini"] * gemini
    )
    assert config.webhook.enabled is hook
    output = capsys.readouterr().out
    assert ("关闭钉钉" in output) is (not hook)
    for value in env.values():
        if value.strip():
            assert value not in target.read_text() + output


def test_no_environment_or_invalid_keys(tmp_path):
    shutil.copy(TEMPLATE, tmp_path)
    for env in ({}, {"OPENAI_API_KEY": "fake key", "GOOGLE_API_KEY": "\n"}):
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            prepare(tmp_path, env)


def test_profile_source_and_model_routes(tmp_path, monkeypatch):
    config = Config.model_validate_json(TEMPLATE.read_text())
    monkeypatch.delenv("HORIZON_WEBHOOK_URL", raising=False)
    pipeline = HorizonOrchestrator(config, StorageManager(str(tmp_path)))
    assert pipeline.profiles.ids == {
        "tech-news", "tech-blog", "ai-creator", "finance-news", "flightsim-news",
        "ai-saas-engineering", "ai-tools-parallel",
    }
    hn = config.sources.hackernews
    assert hn.enabled and (hn.fetch_top_stories, hn.min_score) == (40, 80)
    assert hn.profile == ["ai-saas-engineering", "ai-tools-parallel"]
    for profile in hn.profile:
        blocks = pipeline.profiles.get(profile).definition.enrichment.blocks
        assert any("history_search" in block.tools for block in blocks)
    assert len(config.sources.rss) == len(config.sources.github) == 10
    assert all(r.type == "repo_releases" for r in config.sources.github)
    assert {s.category for s in [hn, *config.sources.github, *config.sources.rss]} == set(config.digest.category_groups)
    assert sum(group.limit for group in config.digest.category_groups.values()) == config.digest.max_items == 15
    chain = create_ai_client(config.ai)
    calls = []

    def fake_client(model):
        calls.append(model.model)
        if model.provider.value == "openai":
            return SimpleNamespace(complete=AsyncMock(side_effect=httpx.ConnectError("offline")))
        return SimpleNamespace(complete=AsyncMock(return_value="ok"))

    chain._client_factory = fake_client
    assert asyncio.run(chain.complete("system", "user")) == "ok"
    assert calls == ["gpt-5.4-mini", "gemini-3.8-flash"]


def notifier(monkeypatch, url=HOOK, secret=SECRET):
    monkeypatch.setenv("HORIZON_WEBHOOK_URL", url)
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", secret)
    return webhook.WebhookNotifier(Config.model_validate_json(TEMPLATE.read_text()).webhook)


def test_signed_send_and_preview(monkeypatch, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    bot = notifier(monkeypatch, HOOK + "&sign=old&timestamp=1&x=a%2Bb")
    times = iter([1700000000.123, 1700000002.456])
    monkeypatch.setattr(webhook, "time", SimpleNamespace(time=lambda: next(times)))
    urls = []

    async def delivery(client, method, url, **options):
        assert method == "POST" and options["max_redirects"] == 0
        assert options["headers"]["Content-Type"] == "application/json"
        assert json.loads(options["content"]) == body
        logging.getLogger("httpx").info("HTTP %s", url)
        logging.getLogger("httpcore.http11").debug("HTTP %s", url)
        urls.append(url)
        return httpx.Response(200, json={"errcode": 0})

    monkeypatch.setattr(webhook, "safe_request", delivery)
    variables = {"date": "2026-06-15", "summary": '模型 "A"\n---\n' + "测" * 12000}
    preview = bot.build_preview(variables)
    assert preview["url"] == ENDPOINT
    body = json.loads(preview["body"])
    assert body["msgtype"] == "markdown"
    assert all(v.startswith("Horizon 2026-06-15") for v in body["markdown"].values())
    assert '模型 "A"' in body["markdown"]["text"] and "测" not in body["markdown"]["text"]
    assert "https://rraionrraionsz.github.io/horizon-radar/daily/2026-06-15/" in body["markdown"]["text"]
    assert f"]({HOME_URL})" in body["markdown"]["text"]
    for millis in ["1700000000123", "1700000002456"]:
        assert asyncio.run(bot.notify(variables)).sent
        query = parse_qs(urlsplit(urls[-1]).query)
        digest = hmac.digest(SECRET.encode(), (millis + "\n" + SECRET).encode(), hashlib.sha256)
        sign = base64.b64encode(digest).decode()
        assert query == {"access_token": ["mock-only"], "timestamp": [millis], "sign": [sign], "x": ["a+b"]}
        assert "sign=" + quote_plus(sign) in urls[-1]
    output = caplog.text + capsys.readouterr().err + str(preview)
    assert all(value not in output for value in ["mock-only", SECRET, "sign=", "timestamp=", sign])


@pytest.mark.parametrize("secret", [None, "", "   "])
def test_keyword_mode_sends_original_url(monkeypatch, secret):
    url = HOOK + "&extra=%2B%20"
    bot = notifier(monkeypatch, url, secret or "")
    if secret is None:
        monkeypatch.delenv("DINGTALK_WEBHOOK_SECRET")
    send = AsyncMock(return_value=httpx.Response(200, json={"errcode": 0}))
    monkeypatch.setattr(webhook, "safe_request", send)
    assert asyncio.run(bot.notify({"date": "2026-06-15", "summary": "日报"})).sent
    assert send.await_args.args[2] == url


@pytest.mark.parametrize("url", [
    "http://oapi.dingtalk.com/robot/send", ENDPOINT + "/other",
    "https://oapi.dingtalk.com.example.org/robot/send", "https://example.org/robot/send",
])
def test_only_ding_endpoint_is_signed(monkeypatch, url):
    bot = notifier(monkeypatch, url)
    assert webhook._sign_dingtalk(url) == url
    send = AsyncMock()
    monkeypatch.setattr(webhook, "safe_request", send)
    assert not asyncio.run(bot.notify({})).sent
    send.assert_not_called()


@pytest.mark.parametrize("failure", ["timeout", "http", "redirect", "platform", "other"])
def test_transport_failure_is_private_and_pages_remain_publishable(
    tmp_path, monkeypatch, caplog, capsys, failure,
):
    monkeypatch.chdir(tmp_path)
    data = Path("data")
    data.mkdir()
    shutil.copy(TEMPLATE, data)
    prepare(data, {"OPENAI_API_KEY": "mock", "HORIZON_WEBHOOK_URL": HOOK})
    monkeypatch.setenv("HORIZON_WEBHOOK_URL", HOOK)
    monkeypatch.setenv("DINGTALK_WEBHOOK_SECRET", SECRET)
    Path("docs/_posts").mkdir(parents=True)
    pages.SUMMARY_DIR.mkdir()
    Path("docs/_posts/2026-06-15-summary-zh.md").write_text("工程日报")
    (pages.SUMMARY_DIR / "horizon-2026-06-15-zh.md").write_text("工程日报")

    async def delivery(client, method, url, **options):
        leak = f"{url} {SECRET}"
        if failure == "timeout":
            raise httpx.ReadTimeout(leak)
        if failure == "other":
            raise RuntimeError(leak)
        if failure == "platform":
            return httpx.Response(200, json={"errcode": 310000, "errmsg": leak})
        return httpx.Response(302 if failure == "redirect" else 500, text=leak, headers={"location": leak})

    monkeypatch.setattr(webhook, "safe_request", delivery)
    assert not asyncio.run(pages.notify())
    output = caplog.text + capsys.readouterr().err
    assert all(value not in output for value in ["mock-only", SECRET, "sign=", "timestamp="])
    pages.check_public_tree(Path("docs"))
    assert WORKFLOW.index("actions/upload-pages-artifact") < WORKFLOW.index("scripts.pages notify")
    assert "continue-on-error: true" in WORKFLOW.split("Optional DingTalk delivery")[1].split("run:")[0]
    assert "actions/deploy-pages@" in WORKFLOW


def test_invalid_webhook_never_echoes_input(monkeypatch):
    with pytest.raises(ValueError) as error:
        notifier(monkeypatch, "https://example.org:mock-only/hook?access_token=mock-only")
    assert "mock-only" not in str(error.value)


def test_archive_to_history_search_and_url_filter(tmp_path):
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    archive = tmp_path / "archive"
    (archive / "_posts").mkdir(parents=True)
    history = tmp_path / "summaries"
    post = archive / "_posts" / f"{yesterday}-summary-zh.md"
    post.write_text("---\nlang: zh\n---\n{% raw %}\n### [Worktree](https://example.org/one)\n\n并行验证。\n{% endraw %}\n")
    assert pages.restore(archive, history) == 1
    results = asyncio.run(HistorySearchTool(history).execute({"query": "Worktree"}))
    assert len(results) == 1 and results[0]["url"] == "https://example.org/one"
    items = [SimpleNamespace(url="https://example.org/" + path, metadata={}) for path in ("one?utm_source=hn", "two")]
    assert exclude_recent_urls(items, history, 7) == items[1:]


@pytest.mark.parametrize("value", ["reader@example.org", "?access%5Ftoken=sensitive", "https://private." + "local/x", "mock-value", "http://[::1]/", "http://198.51.100.1/"])
def test_pages_reject_private_content(tmp_path, value, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "mock-value")
    (tmp_path / "index.html").write_text(value)
    with pytest.raises(ValueError) as error:
        pages.check_public_tree(tmp_path)
    assert value not in str(error.value)


@pytest.mark.parametrize("value,valid", [
    ("1", True), ("24", True), ("168", True), ("0", False), ("169", False),
    ("-1", False), ("01", False), ("", False), ("1.2", False), ("24\nOTHER=X", False),
    ("$(true)", False), ("1; exit 0", False), ("1" * 30, False),
])
def test_workflow_rejects_unsafe_hours(tmp_path, value, valid):
    command = WORKFLOW.split("run: |\n", 1)[1].split("\n\n", 1)[0]
    envfile = tmp_path / "env"
    result = subprocess.run(["bash", "-c", command], env={"HOURS": value, "GITHUB_ENV": str(envfile)})
    assert (result.returncode == 0) is valid
    if valid:
        assert envfile.read_text() == f"HOURS={value}\n"
    else:
        assert not envfile.exists()
