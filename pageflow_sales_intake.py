"""Fail-closed public PageFlowAI sales application sender.

The browser never receives the Customer Core signing secret.  A public form is
normalized here, queued durably by the host application, and only then signed
server-side for Customer Core.  This module contains no automatic scheduler and
does not perform network I/O at import time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlparse


SCHEMA_VERSION = "corevista.pageflow_public_intake.v1"
PRODUCT_ID = "pageflow-ai"
SOURCE = "public_lp"
TERMS_VERSION = "pageflow-terms-20260808"
PRIVACY_VERSION = "pageflow-privacy-20260808"
TOKUSHOHO_VERSION = "pageflow-tokushoho-20260808"
PROJECT_SCOPES = {
    "company_site": "企業・施設サイト",
    "recruitment_site": "採用サイト",
    "company_and_recruitment": "企業・施設サイト＋採用サイト",
}
REQUIRED_CONFIRMATIONS = (
    "agree_terms",
    "agree_privacy",
    "agree_tokushoho",
    "agree_no_sensitive_info",
    "agree_scope_review",
    "agree_final_confirmation",
)
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")
SOURCE_REF_PATTERN = re.compile(r"pfai_[A-Za-z0-9_-]{8,96}")
SENSITIVE_SUMMARY_PATTERNS = (
    re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+", re.IGNORECASE),
    re.compile(r"(?:\+?81[- ]?)?0\d{1,4}[- ]?\d{1,4}[- ]?\d{3,4}"),
    re.compile(r"\b\d{12,19}\b"),
    re.compile(
        r"マイナンバー|個人番号|口座番号|クレジットカード|カード番号|暗証番号|"
        r"パスワード|api[_ -]?key|secret|診断名|病名|障害名",
        re.IGNORECASE,
    ),
)


class PublicApplicationError(ValueError):
    """A public application cannot safely proceed."""


class DeliveryError(RuntimeError):
    """A queued application was not accepted by Customer Core."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = str(code or "delivery_failed")[:80]


def _clean(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def canonical_json_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(value: bytes | str) -> str:
    raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return hashlib.sha256(raw).hexdigest()


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    padding = "=" * ((4 - len(value) % 4) % 4)
    return base64.urlsafe_b64decode((value + padding).encode("ascii"))


def validate_secret(secret: str, label: str) -> str:
    value = str(secret or "").strip()
    if len(value) < 32:
        raise PublicApplicationError(f"{label}が安全に設定されていません")
    return value


def client_fingerprint(secret: str, ip_address: str, user_agent: str) -> str:
    key = validate_secret(secret, "公開フォーム保護設定").encode("utf-8")
    material = f"{_clean(ip_address, 120)}\n{_clean(user_agent, 300)}".encode("utf-8")
    return hmac.new(key, b"fingerprint.v1\n" + material, hashlib.sha256).hexdigest()


def create_challenge(
    secret: str,
    fingerprint: str,
    *,
    issued_at: int | None = None,
    nonce: str | None = None,
) -> str:
    key = validate_secret(secret, "公開フォーム保護設定").encode("utf-8")
    payload = {
        "v": 1,
        "iat": int(time.time()) if issued_at is None else int(issued_at),
        "nonce": _clean(nonce or secrets.token_urlsafe(18), 96),
        "fp": _clean(fingerprint, 64),
    }
    if not re.fullmatch(r"[0-9a-f]{64}", payload["fp"]):
        raise PublicApplicationError("公開フォームの接続情報を確認できません")
    encoded = _b64url_encode(canonical_json_bytes(payload))
    signature = hmac.new(key, f"challenge.v1.{encoded}".encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def verify_challenge(
    token: str,
    secret: str,
    fingerprint: str,
    *,
    now: int | None = None,
    min_age_seconds: int = 2,
    max_age_seconds: int = 1200,
) -> dict[str, Any]:
    key = validate_secret(secret, "公開フォーム保護設定").encode("utf-8")
    try:
        encoded, supplied = str(token or "").split(".", 1)
        expected = hmac.new(key, f"challenge.v1.{encoded}".encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected):
            raise ValueError("signature")
        payload = json.loads(_b64url_decode(encoded).decode("utf-8"))
    except Exception as error:
        raise PublicApplicationError("公開フォームを再読み込みしてください") from error
    current = int(time.time()) if now is None else int(now)
    issued = int(payload.get("iat") or 0)
    age = current - issued
    if int(payload.get("v") or 0) != 1 or age < int(min_age_seconds) or age > int(max_age_seconds):
        raise PublicApplicationError("公開フォームの有効時間を確認してください")
    if not hmac.compare_digest(_clean(payload.get("fp"), 64), _clean(fingerprint, 64)):
        raise PublicApplicationError("公開フォームの接続情報が変わりました。再読み込みしてください")
    if len(_clean(payload.get("nonce"), 96)) < 12:
        raise PublicApplicationError("公開フォームを再読み込みしてください")
    return payload


def rate_subject_hash(secret: str, subject_type: str, value: str) -> str:
    key = validate_secret(secret, "公開フォーム保護設定").encode("utf-8")
    material = f"{_clean(subject_type, 40)}:{_clean(value, 400).lower()}".encode("utf-8")
    return hmac.new(key, b"rate.v1\n" + material, hashlib.sha256).hexdigest()


def normalize_browser_application(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PublicApplicationError("入力内容を確認してください")
    if _clean(payload.get("website"), 240):
        raise PublicApplicationError("入力内容を確認してください")

    company_name = _clean(payload.get("company_name"), 160)
    contact_name = _clean(payload.get("contact_name"), 160)
    contact_email = _clean(payload.get("contact_email"), 320).lower()
    project_scope = _clean(payload.get("project_scope"), 80)
    request_summary = _clean(payload.get("request_summary"), 2000)
    desired_launch_on = _clean(payload.get("desired_launch_on"), 10)

    if not company_name or not contact_name or not EMAIL_PATTERN.fullmatch(contact_email):
        raise PublicApplicationError("会社・施設名、担当者名、メールアドレスを確認してください")
    if project_scope not in PROJECT_SCOPES:
        raise PublicApplicationError("制作範囲を確認してください")
    if len(request_summary) < 10:
        raise PublicApplicationError("相談内容を10文字以上で入力してください")
    if any(pattern.search(request_summary) for pattern in SENSITIVE_SUMMARY_PATTERNS):
        raise PublicApplicationError("相談内容に個人情報、病歴、認証情報または決済情報を入力しないでください")
    if desired_launch_on:
        if not DATE_PATTERN.fullmatch(desired_launch_on):
            raise PublicApplicationError("希望公開日の形式を確認してください")
        try:
            datetime.strptime(desired_launch_on, "%Y-%m-%d")
        except ValueError as error:
            raise PublicApplicationError("希望公開日を確認してください") from error

    missing = [key for key in REQUIRED_CONFIRMATIONS if payload.get(key) is not True]
    if missing:
        raise PublicApplicationError("必要な同意と最終確認が完了していません")
    return {
        "company_name": company_name,
        "contact_name": contact_name,
        "contact_email": contact_email,
        "project_scope": project_scope,
        "request_summary": request_summary,
        "desired_launch_on": desired_launch_on,
        **{key: True for key in REQUIRED_CONFIRMATIONS},
    }


def browser_application_content_hash(
    normalized: dict[str, Any],
    *,
    terms_version: str = TERMS_VERSION,
    privacy_version: str = PRIVACY_VERSION,
    tokushoho_version: str = TOKUSHOHO_VERSION,
) -> str:
    """Hash stable applicant intent separately from the first consent timestamp.

    A browser replay of the same challenge must not become a conflict merely
    because the server clock advanced. The first signed payload still keeps
    the actual consent timestamp; this hash covers the user-controlled content,
    all required confirmations, and the exact policy versions instead.
    """
    material = {
        "company_name": _clean(normalized.get("company_name"), 160),
        "contact_name": _clean(normalized.get("contact_name"), 160),
        "contact_email": _clean(normalized.get("contact_email"), 320).lower(),
        "project_scope": _clean(normalized.get("project_scope"), 80),
        "request_summary": _clean(normalized.get("request_summary"), 2000),
        "desired_launch_on": _clean(normalized.get("desired_launch_on"), 10),
        "terms_version": _clean(terms_version, 120),
        "privacy_version": _clean(privacy_version, 120),
        "tokushoho_version": _clean(tokushoho_version, 120),
        "confirmations": {key: normalized.get(key) is True for key in REQUIRED_CONFIRMATIONS},
    }
    return sha256_hex(canonical_json_bytes(material))


def consent_evidence_hash(payload: dict[str, Any]) -> str:
    material = {
        "schema_version": _clean(payload.get("schema_version"), 120),
        "product_id": _clean(payload.get("product_id"), 80),
        "source": _clean(payload.get("source"), 80),
        "source_application_id": _clean(payload.get("source_application_id"), 120),
        "terms_version": _clean(payload.get("terms_version"), 120),
        "privacy_version": _clean(payload.get("privacy_version"), 120),
        "tokushoho_version": _clean(payload.get("tokushoho_version"), 120),
        "consented_at": _clean(payload.get("consented_at"), 80),
        "confirmations": {key: payload.get(key) is True for key in REQUIRED_CONFIRMATIONS},
    }
    return sha256_hex(canonical_json_bytes(material))


def source_application_id_from_challenge(challenge: dict[str, Any]) -> str:
    nonce = _clean(challenge.get("nonce"), 96)
    return f"pfai_{sha256_hex('pageflow-source.v1:' + nonce)[:32]}"


def build_customer_core_payload(
    normalized: dict[str, Any],
    *,
    source_application_id: str,
    consented_at: str | None = None,
    terms_version: str = TERMS_VERSION,
    privacy_version: str = PRIVACY_VERSION,
    tokushoho_version: str = TOKUSHOHO_VERSION,
) -> dict[str, Any]:
    if not SOURCE_REF_PATTERN.fullmatch(str(source_application_id or "")):
        raise PublicApplicationError("申込番号を確認できません")
    when = consented_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    payload = {
        "schema_version": SCHEMA_VERSION,
        "product_id": PRODUCT_ID,
        "source": SOURCE,
        "source_application_id": source_application_id,
        "company_name": normalized["company_name"],
        "contact_name": normalized["contact_name"],
        "contact_email": normalized["contact_email"],
        "project_scope": normalized["project_scope"],
        "request_summary": normalized["request_summary"],
        "desired_launch_on": normalized.get("desired_launch_on", ""),
        "terms_version": _clean(terms_version, 120),
        "privacy_version": _clean(privacy_version, 120),
        "tokushoho_version": _clean(tokushoho_version, 120),
        "consented_at": when,
        **{key: normalized.get(key) is True for key in REQUIRED_CONFIRMATIONS},
    }
    payload["consent_evidence_hash"] = consent_evidence_hash(payload)
    return payload


def sign_customer_core_request(
    payload: dict[str, Any],
    secret: str,
    *,
    timestamp: int | None = None,
) -> tuple[bytes, dict[str, str]]:
    key = validate_secret(secret, "Customer Core連携設定").encode("utf-8")
    body = canonical_json_bytes(payload)
    issued = int(time.time()) if timestamp is None else int(timestamp)
    signature = hmac.new(key, str(issued).encode("ascii") + b"." + body, hashlib.sha256).hexdigest()
    return body, {
        "Content-Type": "application/json",
        "Idempotency-Key": str(payload.get("source_application_id") or ""),
        "X-CoreVista-Timestamp": str(issued),
        "X-CoreVista-Signature": f"v1={signature}",
        "User-Agent": "PageFlowAI-Intake-Outbox/1.0",
    }


def validate_delivery_url(
    url: str,
    *,
    allow_local_http: bool = False,
    allowed_hosts: set[str] | None = None,
) -> str:
    value = str(url or "").strip()
    parsed = urlparse(value)
    local = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    if not parsed.hostname or (parsed.scheme != "https" and not (allow_local_http and local and parsed.scheme == "http")):
        raise PublicApplicationError("Customer Core連携先はHTTPSで設定してください")
    if not parsed.path.endswith("/api/integrations/pageflowai/public-intake"):
        raise PublicApplicationError("Customer Core連携先の受付pathを確認してください")
    if parsed.username or parsed.password or parsed.fragment:
        raise PublicApplicationError("Customer Core連携先URLを確認してください")
    normalized_hosts = {str(host or "").strip().lower() for host in (allowed_hosts or set()) if str(host or "").strip()}
    if allowed_hosts is not None and str(parsed.hostname or "").lower() not in normalized_hosts:
        raise PublicApplicationError("Customer Core連携先hostが許可されていません")
    return value


def deliver_to_customer_core(
    url: str,
    secret: str,
    payload: dict[str, Any],
    *,
    opener: Callable[..., Any] | None = None,
    timeout_seconds: float = 8.0,
    allow_local_http: bool = False,
    allowed_hosts: set[str] | None = None,
) -> dict[str, Any]:
    target = validate_delivery_url(url, allow_local_http=allow_local_http, allowed_hosts=allowed_hosts)
    body, headers = sign_customer_core_request(payload, secret)
    request = urllib.request.Request(target, data=body, headers=headers, method="POST")
    open_request = opener or urllib.request.urlopen
    try:
        response = open_request(request, timeout=float(timeout_seconds))
        status = int(getattr(response, "status", 0) or response.getcode())
        raw = response.read(65537)
    except urllib.error.HTTPError as error:
        raise DeliveryError(f"customer_core_http_{int(error.code)}") from error
    except Exception as error:
        raise DeliveryError("customer_core_unreachable") from error
    if status != 200 or len(raw) > 65536:
        raise DeliveryError(f"customer_core_http_{status or 'invalid'}")
    try:
        decoded = json.loads(raw.decode("utf-8"))
        receipt = decoded["public_intake"]
    except Exception as error:
        raise DeliveryError("customer_core_invalid_receipt") from error
    if decoded.get("ok") is not True or receipt.get("status") != "received_for_review":
        raise DeliveryError("customer_core_rejected_receipt")
    if receipt.get("case_id") != receipt.get("receipt_code") or not re.fullmatch(
        r"PFAI-[0-9a-f]{20}", str(receipt.get("case_id") or "")
    ):
        raise DeliveryError("customer_core_invalid_receipt")
    for key in (
        "customer_created",
        "contract_started",
        "payment_started",
        "credential_issued",
        "email_sent",
        "publication_started",
    ):
        if receipt.get(key) is not False:
            raise DeliveryError("customer_core_side_effect_boundary_failed")
    retention_until = _clean(receipt.get("retention_until"), 20)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", retention_until):
        raise DeliveryError("customer_core_invalid_receipt")
    return {
        "receipt_code": receipt["receipt_code"],
        "status": receipt["status"],
        "retention_until": retention_until,
        "idempotent_replay": receipt.get("idempotent_replay") is True,
    }


def retry_delay_seconds(attempt_number: int) -> int:
    attempt = max(1, int(attempt_number))
    return min(3600, 30 * (2 ** min(attempt - 1, 7)))


def validate_policy_url(url: str) -> str:
    value = str(url or "").strip()
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        raise PublicApplicationError("法務文書URLはHTTPSで設定してください")
    return value


def outbox_schema_statements() -> list[str]:
    return [
        """
        CREATE TABLE IF NOT EXISTS pageflow_sales_intake_outbox (
          id TEXT PRIMARY KEY,
          payload_json TEXT NOT NULL,
          payload_sha256 TEXT NOT NULL,
          application_content_sha256 TEXT NOT NULL,
          consent_evidence_hash TEXT NOT NULL,
          status TEXT NOT NULL,
          attempt_count INTEGER NOT NULL DEFAULT 0,
          next_attempt_at TIMESTAMPTZ NULL,
          last_error_code TEXT NOT NULL DEFAULT '',
          customer_core_receipt TEXT NOT NULL DEFAULT '',
          retention_until TEXT NOT NULL DEFAULT '',
          purge_after TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '90 days'),
          payload_deleted_at TIMESTAMPTZ NULL,
          created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """.strip(),
        "ALTER TABLE pageflow_sales_intake_outbox ADD COLUMN IF NOT EXISTS application_content_sha256 TEXT NOT NULL DEFAULT ''",
        "CREATE INDEX IF NOT EXISTS idx_pageflow_sales_outbox_status ON pageflow_sales_intake_outbox(status, next_attempt_at, created_at)",
        """
        CREATE TABLE IF NOT EXISTS pageflow_sales_intake_rate_limits (
          subject_hash TEXT NOT NULL,
          window_started_at BIGINT NOT NULL,
          request_count INTEGER NOT NULL DEFAULT 0,
          updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
          PRIMARY KEY(subject_hash, window_started_at)
        )
        """.strip(),
        "CREATE INDEX IF NOT EXISTS idx_pageflow_sales_rate_updated ON pageflow_sales_intake_rate_limits(updated_at)",
    ]


def public_apply_html(
    challenge_token: str,
    *,
    api_path: str = "/api/public/pageflowai/applications",
    terms_url: str = "https://www.corevista-japan.com/terms.html",
    privacy_url: str = "https://www.corevista-japan.com/privacy.html",
    commerce_url: str = "https://www.corevista-japan.com/commerce.html",
) -> str:
    terms_url = validate_policy_url(terms_url)
    privacy_url = validate_policy_url(privacy_url)
    commerce_url = validate_policy_url(commerce_url)
    challenge_json = json.dumps(str(challenge_token), ensure_ascii=False).replace("<", "\\u003c")
    api_json = json.dumps(str(api_path), ensure_ascii=False).replace("<", "\\u003c")
    scope_options = "".join(
        f'<option value="{html.escape(key)}">{html.escape(label)}</option>' for key, label in PROJECT_SCOPES.items()
    )
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>PageFlowAI 導入相談</title>
<style>body{{margin:0;background:#f5f7fa;color:#172033;font-family:system-ui,-apple-system,'Noto Sans JP',sans-serif}}main{{width:min(760px,calc(100% - 28px));margin:32px auto}}.card{{background:#fff;border:1px solid #d9e0ea;border-radius:18px;padding:clamp(20px,4vw,36px);box-shadow:0 16px 48px rgba(24,42,72,.08)}}h1{{margin:0 0 8px;font-size:clamp(28px,6vw,42px)}}p{{line-height:1.75}}label{{display:block;font-weight:700;margin-top:18px}}input,select,textarea{{width:100%;box-sizing:border-box;margin-top:7px;padding:12px;border:1px solid #aeb9c8;border-radius:10px;font:inherit}}textarea{{min-height:150px}}.check{{display:flex;gap:10px;align-items:flex-start;font-weight:500}}.check input{{width:auto;margin-top:5px}}.notice{{background:#eef5ff;border-radius:12px;padding:14px}}button{{width:100%;margin-top:24px;padding:14px;border:0;border-radius:12px;background:#1859aa;color:#fff;font:inherit;font-weight:800}}button:disabled{{opacity:.55}}#result{{min-height:1.8em;margin-top:16px;font-weight:700}}.hp{{position:absolute;left:-10000px}}a{{color:#124f9a}}</style></head>
<body><main><div class="card"><p>PageFlowAI</p><h1>導入相談</h1><p>企業・施設サイト、採用サイトの作成と運用について相談できます。送信だけでは契約・課金・アカウント発行は始まりません。</p>
<div class="notice">利用者・職員・応募者の氏名、病歴、診断名、口座、カード番号、パスワード、APIキーは入力しないでください。</div>
<form id="apply"><label>会社・施設名<input name="company_name" maxlength="160" required autocomplete="organization"></label>
<label>担当者名<input name="contact_name" maxlength="160" required autocomplete="name"></label>
<label>連絡用メール<input name="contact_email" type="email" maxlength="320" required autocomplete="email"></label>
<label>相談する制作範囲<select name="project_scope" required><option value="">選択してください</option>{scope_options}</select></label>
<label>相談内容<textarea name="request_summary" maxlength="2000" minlength="10" required placeholder="例：企業サイトと採用ページの制作範囲、公開手順、運用方法を相談したい。"></textarea></label>
<label>希望公開日（任意）<input name="desired_launch_on" type="date"></label>
<label class="hp" aria-hidden="true">Website<input name="website" tabindex="-1" autocomplete="off"></label>
<label class="check"><input type="checkbox" name="agree_terms" required><span><a href="{html.escape(terms_url)}" target="_blank" rel="noopener">利用条件</a>を確認しました。</span></label>
<label class="check"><input type="checkbox" name="agree_privacy" required><span><a href="{html.escape(privacy_url)}" target="_blank" rel="noopener">個人情報保護方針</a>を確認しました。</span></label>
<label class="check"><input type="checkbox" name="agree_tokushoho" required><span><a href="{html.escape(commerce_url)}" target="_blank" rel="noopener">販売・解約・返金条件</a>を確認しました。</span></label>
<label class="check"><input type="checkbox" name="agree_no_sensitive_info" required><span>要配慮個人情報、認証情報、決済情報を入力していません。</span></label>
<label class="check"><input type="checkbox" name="agree_scope_review" required><span>制作範囲・価格・納期は担当者確認後に確定することを理解しました。</span></label>
<label class="check"><input type="checkbox" name="agree_final_confirmation" required><span>この送信だけでは契約・課金・公開が始まらないことを確認しました。</span></label>
<button id="submit" type="submit">安全に相談を送る</button><div id="result" role="status" aria-live="polite"></div></form></div></main>
<script>const challenge={challenge_json};const endpoint={api_json};const form=document.getElementById('apply');const result=document.getElementById('result');const button=document.getElementById('submit');
form.addEventListener('submit',async(e)=>{{e.preventDefault();button.disabled=true;result.textContent='送信内容を確認しています…';const data=Object.fromEntries(new FormData(form).entries());for(const key of {json.dumps(list(REQUIRED_CONFIRMATIONS))}) data[key]=form.elements[key].checked;data.challenge_token=challenge;try{{const response=await fetch(endpoint,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(data),credentials:'same-origin'}});const body=await response.json();if(!response.ok) throw new Error(body.message||'受付できませんでした');result.textContent=body.receipt_code?'受付番号: '+body.receipt_code+'（内容確認待ち）':body.queue_reference+'（安全な送信待ち）';if(response.ok) form.reset();}}catch(error){{result.textContent=error.message||'受付できませんでした';}}finally{{button.disabled=false;}}}});</script></body></html>"""
