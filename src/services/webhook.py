"""Webhook notification service for Horizon."""

import base64
from contextvars import ContextVar
import hashlib
import hmac
import json
import time
import logging
import os
import re
from rich.console import Console
from dataclasses import asdict, dataclass
from enum import Enum
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from datetime import datetime, timezone
from typing import Any, List, Optional, Union, cast
import httpx

from ..ai.markdown_utils import clean_app_summary_markdown
from ..console_icons import get_icons
from ..models import ContentItem, WebhookConfig
from ..ai.localization import get_labels
from ..ai.summarizer import DailySummarizer
from ..url_security import UnsafeURLError, safe_request, validate_http_url
from . import feishu

logger = logging.getLogger(__name__)

# httpx logs the full request URL at INFO. Suppress transport records only
# in the task delivering a webhook, including redirects and debug traces.
_delivering = ContextVar("delivering_webhook", default=False)


def _outside_delivery(record: logging.LogRecord) -> bool:
    return not _delivering.get()


for _name in ("httpx", "httpcore", "httpcore.http11", "httpcore.http2",
              "httpcore.connection", "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_name).addFilter(_outside_delivery)


def _ding_endpoint(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc.lower() == "oapi.dingtalk.com"
            and parts.path == "/robot/send")


def _ding_receipt_error(response: httpx.Response) -> str | None:
    """The robot must explicitly acknowledge delivery with an integer zero."""
    try:
        data = response.json()
    except (ValueError, RecursionError):
        return "Invalid DingTalk JSON response"

    errcode = data.get("errcode") if isinstance(data, dict) else None
    if type(errcode) is not int:  # Both false and 0.0 compare equal to zero.
        return "DingTalk response requires an integer errcode"
    if errcode != 0:
        return f"DingTalk error (errcode={errcode})"
    return None


def _sign_dingtalk(url: str) -> str:
    """Sign each outgoing DingTalk request, never a preview or another host."""
    if not _ding_endpoint(url):
        return url
    secret = os.getenv("DINGTALK_WEBHOOK_SECRET", "").strip()
    if not secret:
        return url
    if not secret.startswith("SEC") or len(secret) <= 3:
        raise ValueError("Invalid DingTalk signing configuration")
    timestamp = str(int(time.time() * 1000))
    message = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).digest()
    signature = base64.b64encode(digest).decode("ascii")
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k not in {"timestamp", "sign"}]
    query.extend([("timestamp", timestamp), ("sign", signature)])
    return urlunsplit(parts._replace(query=urlencode(query)))


_MAX_RESPONSE_DETAIL_CHARS = 500


class WebhookDeliveryStatus(str, Enum):
    DISABLED = "disabled"
    SKIPPED = "skipped"
    SUCCESS = "success"
    HTTP_FAILURE = "http_failure"
    PLATFORM_FAILURE = "platform_failure"
    NETWORK_FAILURE = "network_failure"
    INTERNAL_FAILURE = "internal_failure"


@dataclass(frozen=True)
class WebhookDeliveryResult:
    status: WebhookDeliveryStatus
    status_code: int | None = None
    detail: str | None = None
    error_type: str | None = None

    @property
    def sent(self) -> bool:
        return self.status == WebhookDeliveryStatus.SUCCESS

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["status"] = self.status.value
        result["sent"] = self.sent
        return result


# Pattern: #{key} or #{key?param1=val1&param2=val2}
_PLACEHOLDER_RE = re.compile(r"#\{(\w+)(\?\w+=[^}]+)?\}")
_SENSITIVE_HEADER_RE = re.compile(
    r"(authorization|token|secret|signature|key|password)", re.IGNORECASE
)


def _truncate(value: str, limit: int, split: str) -> str:
    """Truncate a string to at most *limit* characters by splitting on *split*.

    Segments are accumulated in order until adding the next one would
    exceed *limit* characters.  Remaining segments are dropped.

    Args:
        value: The full text to truncate
        limit: Maximum number of characters allowed
        split: Delimiter to split value into segments

    Returns:
        Truncated text
    """
    segments = value.split(split)
    kept: list[str] = []
    current_chars = 0

    for seg in segments:
        # +len(split) for the delimiter that will be re-joined
        seg_chars = len(seg) + (len(split) if kept else 0)
        if kept and current_chars + seg_chars > limit:
            break
        kept.append(seg)
        current_chars += seg_chars

    return split.join(kept)


def _render(
    template: Union[str, dict, list], variables: dict
) -> Union[str, dict, list]:
    """Replace #{key} and #{key?params} placeholders in a template.

    Supports strings, dicts, and lists.  For dicts/lists, walks all
    string values recursively and replaces placeholders.

    Parameterized syntax: #{key?limit=N&split=DELIM}
      - limit: maximum number of output characters
      - split: delimiter to split the value into segments before
               accumulating up to *limit* characters

    Args:
        template: Template with #{key} placeholders — str, dict, or list
        variables: Dict mapping placeholder keys to replacement values

    Returns:
        Same type as template, with placeholders replaced
    """
    if isinstance(template, dict):
        return {k: _render(v, variables) for k, v in template.items()}
    if isinstance(template, list):
        return [_render(item, variables) for item in template]
    if isinstance(template, str):

        def _replace(match: re.Match) -> str:
            key = match.group(1)
            params_str = match.group(2)  # e.g. "?limit=500&split=---"

            value = variables.get(key)
            if value is None:
                return match.group(0)  # leave placeholder unchanged

            if not params_str:
                return str(value)

            # Parse params: ?limit=500&split=---
            raw_params = params_str.lstrip("?")
            params: dict[str, str] = {}
            for pair in raw_params.split("&"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    params[k] = v

            limit = int(params.get("limit", "0")) if "limit" in params else 0
            split_delim = params.get("split", "---")

            if limit and split_delim:
                return _truncate(str(value), limit, split_delim)

            return str(value)

        return _PLACEHOLDER_RE.sub(_replace, template)
    # int, float, bool, None — return as-is
    return template


def _format_markdown_for_webhook(value: str) -> str:
    """Flatten HTML constructs that chat/webhook Markdown often cannot render."""
    return clean_app_summary_markdown(value)


def _prepare_variables_for_body(
    raw_body: Union[str, dict, list, None], variables: dict
) -> dict:
    """Apply webhook-safe variable formatting before body rendering."""
    if raw_body is None or "summary" not in variables:
        return variables

    prepared = dict(variables)
    prepared["summary"] = _format_markdown_for_webhook(str(variables["summary"]))
    return prepared


def _isjson(s: str) -> bool:
    """Return True if the string starts with a JSON open brace."""
    s = s.strip()
    return s.startswith("{") or s.startswith("[")


def _extract_headers(headers_str: Optional[str]) -> dict:
    """Parse custom headers from a multi-line "Key: Value" string.

    Args:
        headers_str: Multi-line string, each line "Key: Value"

    Returns:
        dict: Parsed headers as key-value pairs
    """
    if not headers_str:
        return {}

    headers = {}
    for line in headers_str.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":", 1)
        if len(parts) != 2:
            logger.warning("Invalid webhook header line ignored")
            continue
        k, v = parts[0].strip(), parts[1].strip()
        headers[k] = v

    return headers


def redact_url(url: str) -> str:
    """Return a log-safe URL without query strings, fragments, or known webhook tokens."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    if not parts.scheme or not parts.netloc or parts.username is not None:
        return "<redacted-url>"

    path = parts.path
    host = (parts.hostname or "").lower().rstrip(".")
    if host in {"discord.com", "discordapp.com"} or host.endswith(
        (".discord.com", ".discordapp.com")
    ):
        path = re.sub(
            r"(?i)(/api/(?:v\d+/)?webhooks/\d+/)[^/]+",
            r"\1<redacted>",
            path,
        )
    elif host in {"hooks.slack.com", "hooks.slack-gov.com"} and path.lower().startswith(
        "/services/"
    ):
        path = "/services/<redacted>"

    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Mask sensitive header values for logs and dry-run output."""
    return {
        key: "<redacted>" if _SENSITIVE_HEADER_RE.search(key) else value
        for key, value in headers.items()
    }


class WebhookNotifier:
    """Sends webhook notifications after pipeline completion or failure."""

    def __init__(self, config: WebhookConfig, console=None, icons=None):
        self.config = config
        self.console = console if console is not None else Console(stderr=True)
        self.icons = icons if icons is not None else get_icons()
        self.url = None
        self._validate_config()  # sets self.url or raises ValueError

    def _validate_url(self, url: str) -> str:
        """Validate webhook URL has a valid scheme (http/https) and hostname.
        Raises:
            ValueError: If the URL is empty, has wrong scheme, no hostname,
                        or is structurally invalid
        """
        url = url.strip()
        # Remove shell escape artifacts: \? \= \& \% before query chars
        url = re.sub(r"\\([?=&%])", r"\1", url)
        if not url:
            raise ValueError(
                f"Webhook URL is empty (env var '{self.config.url_env}' is set but empty)"
            )
        try:
            validate_http_url(url)
            httpx.URL(url)
        except (httpx.InvalidURL, UnsafeURLError) as exc:
            reason = str(exc) if str(exc) in {"URL has no hostname", "URL must use http or https"} else ""
            raise ValueError(f"Webhook URL is structurally invalid. {reason}") from None
        return url

    def _validate_config(self) -> None:
        """Validate webhook URL configuration and print warnings for skip scenarios.

        Raises ValueError when URL is present but invalid.
        Sets self.url to the validated URL, or leaves it None for skip scenarios.
        """
        if not self.config.url_env:
            # url_env not configured at all
            logger.warning("Webhook enabled but url_env is not configured, skipping notification.")
            self.console.print(
                "[yellow]Webhook enabled but 'url_env' is not set in config. "
                "No notification URL available, skipping.[/yellow]"
            )
            return

        raw_url = os.getenv(self.config.url_env)
        if raw_url is None:
            # env var name configured, but the env var itself doesn't exist
            logger.warning(
                "Webhook enabled but env var '%s' is not set, skipping notification.",
                self.config.url_env,
            )
            self.console.print(
                f"[yellow]Webhook enabled but env var '{self.config.url_env}' is not set "
                f"in your environment. Skipping notification.[/yellow]"
            )
            return

        # env var exists — validate the URL value (strip + scheme + hostname + httpx check)
        self.url = self._validate_url(raw_url)

    def _render_request_components(
        self, variables: dict
    ) -> tuple[str, str | None, dict[str, str]]:
        """Render the final request URL, body, and headers for the given variables."""
        request_url = cast(str, _render(self.url or "", variables))

        content_type = "application/x-www-form-urlencoded"
        body_content = None
        raw_body = variables.get("_request_body_override", self.config.request_body)
        if not raw_body and self._can_use_feishu_collapsible():
            # Failure and manual notifications carry no pre-built card.
            raw_body = feishu.TEXT_CARD_TEMPLATE
        body_variables = _prepare_variables_for_body(raw_body, variables)

        if raw_body:
            if isinstance(raw_body, (dict, list)):
                rendered_obj = _render(raw_body, body_variables)
                body_content = json.dumps(rendered_obj, ensure_ascii=False)
                content_type = "application/json"
            elif isinstance(raw_body, str) and raw_body.strip():
                rendered = cast(str, _render(raw_body, body_variables))
                body_content = rendered
                if _isjson(rendered):
                    try:
                        json.loads(rendered)
                        content_type = "application/json"
                    except json.JSONDecodeError:
                        pass

        headers = _extract_headers(self.config.headers)
        headers["Content-Type"] = content_type
        return request_url, body_content, headers

    def _can_use_feishu_collapsible(self) -> bool:
        """Return whether this notifier should render Feishu collapsible cards."""
        platform = getattr(self.config, "platform", "generic")
        layout = getattr(self.config, "layout", "markdown")
        return platform.lower() in {"feishu", "lark"} and layout == "collapsible"

    def build_preview(self, variables: dict) -> dict[str, Any]:
        """Build the fully rendered request for dry-run preview."""
        request_url, body_content, headers = self._render_request_components(variables)
        return {
            "url": redact_url(request_url),
            "body": body_content,
            "headers": redact_headers(headers),
        }

    def build_daily_summary_messages(
        self,
        summary: str,
        important_items: List[ContentItem],
        all_items_count: int,
        date: str,
        lang: str,
        summarizer: DailySummarizer,
    ) -> List[dict[str, Any]]:
        """Build the variables for all webhook messages for one language."""
        webhook_languages = getattr(self.config, "languages", None)
        if webhook_languages and lang not in webhook_languages:
            return []

        base_vars = {
            "date": date,
            "language": lang,
            "important_items": len(important_items),
            "all_items": all_items_count,
            "result": "success",
            "timestamp": str(int(datetime.now(timezone.utc).timestamp())),
        }

        if self._can_use_feishu_collapsible():
            message = feishu.build_collapsible_message(
                important_items=important_items,
                all_items_count=all_items_count,
                date=date,
                lang=lang,
                summarizer=summarizer,
            )
            return [{**base_vars, **message}]

        delivery = getattr(self.config, "delivery", "summary")
        if delivery == "summary_and_items":
            item_messages: List[dict[str, Any]] = []
            overview = summarizer.generate_webhook_overview(
                important_items,
                date,
                all_items_count,
                language=lang,
            )
            overview_message = {
                **base_vars,
                "message_title": get_labels(lang)["title_overview"].format(date=date),
                "message_kind": "overview",
                "summary": overview,
            }
            view = summarizer.build_view(important_items, lang)
            for group in view.groups:
                for view_item in group.items:
                    item_summary = summarizer.generate_webhook_item(
                        view_item.item,
                        language=lang,
                        index=view_item.index,
                        total=view_item.group_count,
                        title=view_item.title,
                        score=view_item.score,
                    )
                    item_messages.append(
                        {
                            **base_vars,
                            "message_title": (
                                f"{group.name} {view_item.index}/"
                                f"{view_item.group_count} {view_item.title}"
                            ),
                            "message_kind": "item",
                            "item_index": view_item.global_index,
                            "item_count": view.item_count,
                            "profile_item_index": view_item.index,
                            "profile_item_count": view_item.group_count,
                            "item_profile": group.profile_id,
                            "item_profile_name": group.name,
                            "item_title": view_item.title,
                            "item_url": str(view_item.item.url),
                            "item_score": (
                                view_item.score if view_item.score != "?" else ""
                            ),
                            "summary": item_summary,
                        }
                    )

            if getattr(self.config, "overview_position", "first") == "last":
                return list(reversed(item_messages)) + [overview_message]

            return [overview_message] + item_messages

        return [
            {
                **base_vars,
                "message_title": get_labels(lang)["title_daily"].format(date=date),
                "message_kind": "summary",
                "summary": summary,
            }
        ]

    async def notify(self, variables: dict) -> WebhookDeliveryResult:
        """Send a webhook notification with template variable substitution.

        If request_body is empty, sends a GET request.
        If request_body is provided, sends a POST request with
        auto-detected content-type

        Args:
            variables: Dict of template variable values to replace
                       in URL, request_body, and headers.
        """
        if not self.config.enabled:
            self.console.print("[yellow]Webhook is disabled, skipping notification.[/yellow]")
            return WebhookDeliveryResult(WebhookDeliveryStatus.DISABLED)

        if not self.url:
            logger.warning(
                "Webhook enabled but URL is empty (env var %s not set), skipping notification.",
                self.config.url_env,
            )
            self.console.print(
                f"[yellow]Webhook enabled but URL is empty — "
                f"env var '{self.config.url_env}' is not set. Skipping notification.[/yellow]"
            )
            return WebhookDeliveryResult(
                WebhookDeliveryStatus.SKIPPED,
                detail=f"Webhook URL environment variable '{self.config.url_env}' is not set.",
            )

        token = _delivering.set(True)
        try:
            request_url, body, headers = self._render_request_components(variables)
            ding = _ding_endpoint(request_url)
            if self.config.platform == "dingtalk" and not ding:
                raise UnsafeURLError("Unexpected DingTalk endpoint")
            async with httpx.AsyncClient(timeout=30.0) as client:
                kwargs = {"max_redirects": 0} if ding else {}
                if body is not None:
                    kwargs["content"] = body.encode("utf-8")
                response = await safe_request(
                    client, "POST" if body is not None else "GET",
                    _sign_dingtalk(request_url), headers=headers, **kwargs,
                )
            return self._handle_response_status(response, redact_url(request_url), ding=ding)
        except Exception as exc:
            status = WebhookDeliveryStatus.NETWORK_FAILURE
            if isinstance(exc, (httpx.InvalidURL, UnsafeURLError)):
                kind, message = "invalid_url", "Webhook URL is invalid"
            elif isinstance(exc, httpx.TimeoutException):
                kind, message = "timeout", "Webhook request timed out"
            elif isinstance(exc, httpx.RequestError):
                kind, message = "connect", "Webhook connection failed"
            else:
                status = WebhookDeliveryStatus.INTERNAL_FAILURE
                kind = type(exc).__name__
                message = f"Webhook call failed unexpectedly ({kind})"
            # Never include exception text from a secret-bearing endpoint.
            self.console.print(f"[red]{message}[/red]")
            logger.error("%s", message)
            return WebhookDeliveryResult(status, detail=message, error_type=kind)
        finally:
            _delivering.reset(token)

    def _check_body_error_code(self, body: str) -> Optional[str]:
        """Check if a 2xx response body contains a platform-specific error code.

        Returns a descriptive string if an error is detected, or None if the
        response appears successful.

        Checked patterns:
        - Feishu/Lark: {"code": non-zero, "msg": "..."} or {"StatusCode": non-zero}
        - DingTalk: {"errcode": non-zero, "errmsg": "..."}
        - Slack/Discord: {"ok": false}
        """
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None

        platform = (self.config.platform or "").lower()
        check_all = platform in ("", "generic")

        if platform in ("feishu", "lark") or check_all:
            code = data.get("code") or data.get("StatusCode")
            if code is not None and code != 0:
                return f"Feishu/Lark error (code={code if type(code) is int else 'unknown'})"

        if platform == "dingtalk" or check_all:
            errcode = data.get("errcode")
            if errcode is not None and errcode != 0:
                return f"DingTalk error (errcode={errcode if type(errcode) is int else 'unknown'})"

        if platform in ("slack", "discord") or check_all:
            if data.get("ok") is False:
                return "Slack/Discord error"

        return None

    def _handle_response_status(
        self, response: httpx.Response, safe_url: str, *, ding: bool
    ) -> WebhookDeliveryResult:
        """Log and display HTTP response status by category.

        Even 2xx responses may contain platform-specific error codes
        in the JSON body (e.g. Feishu code=19001, DingTalk errcode=400,
        Slack ok=false).
        """
        status = response.status_code

        if 200 <= status < 300:
            # Truncating JSON before parsing can hide a platform error.
            error_hint = (
                _ding_receipt_error(response) if ding else self._check_body_error_code(response.text)
            )
            if error_hint:
                error_hint = error_hint[:_MAX_RESPONSE_DETAIL_CHARS]
                logger.warning(
                    "Webhook 2xx but body contains error: URL=%s, status=%d, error=%s",
                    safe_url, status, error_hint,
                )
                self.console.print(
                    f"[yellow]Webhook response failed (status={status}): {error_hint}[/yellow]"
                )
                return WebhookDeliveryResult(
                    WebhookDeliveryStatus.PLATFORM_FAILURE,
                    status_code=status,
                    detail=error_hint,
                )
            else:
                logger.info("Webhook sent OK. URL: %s, status=%d", safe_url, status)
                self.console.print(
                    f"[green]Webhook sent successfully (status={status})[/green]"
                )
                return WebhookDeliveryResult(
                    WebhookDeliveryStatus.SUCCESS,
                    status_code=status,
                )

        if 300 <= status < 400:
            self.console.print(
                f"[yellow]Webhook received redirect (status={status})[/yellow]"
            )
            logger.warning(
                "Webhook redirect: URL=%s, status=%d",
                safe_url, status,
            )
        elif 400 <= status < 500:
            self.console.print(
                f"[red]Webhook client error (status={status})[/red]"
            )
            logger.error(
                "Webhook client error: URL=%s, status=%d",
                safe_url, status,
            )
        elif 500 <= status < 600:
            self.console.print(
                f"[red]Webhook server error (status={status})[/red]"
            )
            logger.error(
                "Webhook server error: URL=%s, status=%d",
                safe_url, status,
            )
        else:
            self.console.print(
                f"[red]Webhook unexpected status={status}[/red]"
            )
            logger.error("Webhook unexpected status: URL=%s, status=%d", safe_url, status)

        return WebhookDeliveryResult(
            WebhookDeliveryStatus.HTTP_FAILURE,
            status_code=status,
            detail=f"HTTP {status}",
        )

    async def send_daily_summary(
        self,
        summary: str,
        important_items: List[ContentItem],
        all_items_count: int,
        date: str,
        lang: str,
        summarizer: DailySummarizer,
    ) -> None:
        """Send daily summary webhook notification.

        Handles language filtering, delivery mode (summary vs summary_and_items),
        and variable construction internally.

        Args:
            summary: Full markdown summary text
            important_items: List of important content items
            all_items_count: Total number of items fetched
            date: Date string (YYYY-MM-DD)
            lang: Language code ("en" or "zh")
            summarizer: DailySummarizer instance for generating webhook overviews
        """
        messages = self.build_daily_summary_messages(
            summary=summary,
            important_items=important_items,
            all_items_count=all_items_count,
            date=date,
            lang=lang,
            summarizer=summarizer,
        )
        if not messages:
            self.console.print(
                f"{self.icons['webhook_skip']} Skipping {lang.upper()} webhook notification "
                f"(filtered by webhook.languages)"
            )
            return

        self.console.print(
            f"{self.icons['webhook']} Sending {lang.upper()} webhook notification..."
        )
        for message in messages:
            await self.notify(message)

    async def send_failure(
        self,
        date: str,
        error_message: str,
    ) -> None:
        """Send webhook notification when the pipeline fails.

        Args:
            date: Date string (YYYY-MM-DD)
            error_message: Description of the failure
        """
        self.console.print(
            f"{self.icons['webhook']} Sending webhook failure notification..."
        )
        await self.notify(
            {
                "date": date,
                "language": "",
                "important_items": 0,
                "all_items": 0,
                "result": "failed",
                "timestamp": str(int(datetime.now(timezone.utc).timestamp())),
                "message_title": "Horizon generation failed",
                "message_kind": "failure",
                "summary": (
                    "日报生成失败，请检查运行状态。"
                    if self.config.platform == "dingtalk" or (self.url and _ding_endpoint(self.url))
                    else f"generation failed: {error_message}"
                ),
            }
        )
