"""Dependency-free line-level log redactor and in-memory secret pattern cache.

Plane-separation rule: stdlib ONLY. Must NEVER import FastAPI, Starlette,
SQLAlchemy, ``docker``, ``hub.audit``, or ``hub.db``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import quote, quote_plus

REDACTED_MARKER = "[REDACTED]"
DEFAULT_LINE_MAX_BYTES = 16_384
DEFAULT_PRE_REDACT_MAX_BYTES = 18_432
DEFAULT_TEXT_MAX_BYTES = 65_536

# ANSI escape sequence matchers (OSC, CSI, and single-character ESC sequences).
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ANSI_SINGLE_RE = re.compile(r"\x1b[@-Z\\-_]")
# Non-printable C0/DEL control characters (preserving \t and \n).
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# PEM private key block markers (supports multi-line streaming and escaped '\n' single-line blocks).
_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_INLINE_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)

# Authorization header values (preserve scheme keyword, redact credential).
_AUTH_HEADER_RE = re.compile(
    r"(?i)\b((?:proxy-)?authorization['\"]?\s*[:=]\s*['\"]?(?:bearer|basic|digest|token)\s+)(?!\[REDACTED\])[^\s,;\"']+"
)

# Credentialed URLs (preserve scheme and host, redact credentials; supports username-less URLs).
_CRED_URL_RE = re.compile(
    r"(?i)\b((?:postgres(?:ql)?|mysql|mariadb|redis(?:s)?|mongodb(?:\+srv)?|amqp(?:s)?|https?)://)([^/\s:@]*):([^/\s@]+)@"
)

# Standalone high-confidence token/key signatures.
_STANDALONE_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bAGE-SECRET-KEY-1[02-9AC-HJKLMNP-Z]+\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
)

# Sensitive key-value assignments (quoted or unquoted; idempotent on [REDACTED]).
_SENSITIVE_KV_NAMES = (
    r"password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|database[_-]?url|db[_-]?url|"
    r"redis[_-]?url|sops[_-]?age[_-]?key"
)
_KV_DOUBLE_QUOTED_RE = re.compile(
    rf"(?i)\b((?:[A-Z0-9_]*?(?:{_SENSITIVE_KV_NAMES})[A-Z0-9_]*)['\"]?\s*[=:]\s*)\"(?!\[REDACTED\]\")[^\"]*\""
)
_KV_SINGLE_QUOTED_RE = re.compile(
    rf"(?i)\b((?:[A-Z0-9_]*?(?:{_SENSITIVE_KV_NAMES})[A-Z0-9_]*)['\"]?\s*[=:]\s*)'(?!\[REDACTED\]')[^']*'"
)
_KV_UNQUOTED_RE = re.compile(
    rf"(?i)\b((?:[A-Z0-9_]*?(?:{_SENSITIVE_KV_NAMES})[A-Z0-9_]*)['\"]?\s*[=:]\s*)(?!\[REDACTED\](?:[\s,;)\]\}}]|$))(?![\"'])[^\s,;)\]\}}]+"
)


@dataclass
class RedactionState:
    """Mutable line-stream state for multi-line PEM private key redaction."""

    in_pem_block: bool = False


def strip_unsafe_chars(text: str) -> str:
    """Strip NUL/C0/DEL control chars (preserving tab/newline), CR, and ANSI escapes."""
    if not text:
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = _ANSI_SINGLE_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r", "")
    return _CTRL_CHARS_RE.sub("", cleaned)


def _truncate_utf8_prefix(text: str, max_bytes: int) -> tuple[str, bool]:
    if max_bytes <= 0:
        return "", bool(text)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    sliced = encoded[:max_bytes]
    # Back up to avoid splitting a multi-byte UTF-8 sequence.
    while sliced and (sliced[-1] & 0b1100_0000) == 0b1000_0000:
        sliced = sliced[:-1]
    decoded = sliced.decode("utf-8", errors="ignore")
    # Avoid leaving a partial '[REDACTED]' marker clipped right at the cut point.
    for prefix_len in range(len(REDACTED_MARKER) - 1, 0, -1):
        partial = REDACTED_MARKER[:prefix_len]
        if decoded.endswith(partial):
            decoded = decoded[: -len(partial)]
            break
    return decoded, True


def _truncate_utf8_tail(text: str, max_bytes: int) -> tuple[str, bool]:
    if max_bytes <= 0:
        return "", bool(text)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    sliced = encoded[-max_bytes:]
    while sliced and (sliced[0] & 0b1100_0000) == 0b1000_0000:
        sliced = sliced[1:]
    decoded = sliced.decode("utf-8", errors="ignore")
    # Avoid leaving a clipped suffix of '[REDACTED]' at the start of the tail.
    for suffix_start in range(1, len(REDACTED_MARKER)):
        partial = REDACTED_MARKER[suffix_start:]
        if decoded.startswith(partial):
            decoded = decoded[len(partial) :]
            break
    return decoded, True


def truncate_utf8_bytes(text: str, max_bytes: int) -> tuple[str, bool]:
    """Truncate ``text`` strictly at a UTF-8 character boundary to ``<= max_bytes``."""
    return _truncate_utf8_prefix(text, max_bytes)


def compile_exact_secrets_pattern(values: Iterable[str]) -> re.Pattern[str] | None:
    """Compile a case-sensitive alternation matching exact, ``$$``, and URL-encoded secrets."""
    variants: set[str] = set()
    for raw in values:
        if not isinstance(raw, str) or len(raw) < 4:
            continue
        variants.add(raw)
        if "$" in raw:
            variants.add(raw.replace("$", "$$"))
        pct = quote(raw, safe="")
        if len(pct) >= 4:
            variants.add(pct)
        plus = quote_plus(raw)
        if len(plus) >= 4:
            variants.add(plus)
    if not variants:
        return None
    ordered = sorted(variants, key=len, reverse=True)
    return re.compile("|".join(re.escape(item) for item in ordered))


class SecretValueCache:
    """Thread-safe memory-only TTL/mtime cache of compiled per-app exact secret regexes."""

    def __init__(self, *, ttl_s: float = 60.0) -> None:
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[int | None, float, re.Pattern[str] | None]] = {}

    def __repr__(self) -> str:
        with self._lock:
            return f"<SecretValueCache entries={len(self._entries)}>"

    def get_if_fresh(
        self,
        app_id: str,
        current_mtime_ns: int | None,
    ) -> tuple[bool, re.Pattern[str] | None]:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(app_id)
            if entry is None:
                return False, None
            mtime_ns, expires_at, pattern = entry
            if mtime_ns != current_mtime_ns or now >= expires_at:
                self._entries.pop(app_id, None)
                return False, None
            return True, pattern

    def put(
        self,
        app_id: str,
        mtime_ns: int | None,
        pattern: re.Pattern[str] | None,
    ) -> None:
        expires_at = time.monotonic() + self._ttl_s
        with self._lock:
            self._entries[app_id] = (mtime_ns, expires_at, pattern)

    def invalidate(self, app_id: str) -> None:
        with self._lock:
            self._entries.pop(app_id, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def _compile_path_replacements(
    replacements: Sequence[tuple[str, str]],
) -> tuple[tuple[re.Pattern[str], str], ...]:
    normalized: dict[str, str] = {}
    for raw_prefix, placeholder in replacements:
        if not isinstance(raw_prefix, str) or not isinstance(placeholder, str):
            continue
        cleaned = raw_prefix.strip().rstrip("/")
        if not cleaned or cleaned == "/":
            continue
        # Keep longest prefix mapping if duplicates exist; do not overwrite existing placeholder.
        normalized.setdefault(cleaned, placeholder)
    ordered = sorted(normalized.items(), key=lambda pair: len(pair[0]), reverse=True)
    return tuple(
        (re.compile(re.escape(prefix) + r"(?=$|[/\s'\":;,)}\]])"), placeholder)
        for prefix, placeholder in ordered
    )


def _add_path_variants(target: list[tuple[str, str]], raw_path: Any, placeholder: str) -> None:
    if raw_path is None:
        return
    try:
        text = str(raw_path).strip()
    except Exception:
        return
    if not text or text == "/":
        return
    abs_p = os.path.abspath(text)
    target.append((abs_p, placeholder))
    try:
        real_p = os.path.realpath(abs_p)
        if real_p != abs_p:
            target.append((real_p, placeholder))
    except OSError:
        pass


class LineLogRedactor:
    """Stateless/stateful line-level redactor for logs, errors, and ``deployments.log_tail``."""

    def __init__(self, *, path_replacements: Sequence[tuple[str, str]] = ()) -> None:
        self._path_rules = _compile_path_replacements(path_replacements)

    @classmethod
    def from_settings(
        cls,
        settings: Any,
        *,
        repo_root: Path | None = None,
    ) -> LineLogRedactor:
        """Build a ``LineLogRedactor`` scrubbing configured Hub host paths."""
        rules: list[tuple[str, str]] = []
        if settings is not None:
            age_key = getattr(settings, "sops_age_key_file", None)
            if age_key is not None:
                _add_path_variants(rules, age_key, "<hub_key_path>")
                try:
                    _add_path_variants(rules, Path(str(age_key)).parent, "<hub_key_path>")
                except Exception:
                    pass
            _add_path_variants(rules, getattr(settings, "sops_secrets_dir", None), "<sops_secrets_dir>")
            _add_path_variants(rules, getattr(settings, "git_keys_dir", None), "<git_keys_dir>")
            _add_path_variants(rules, getattr(settings, "agent_runtime_dir", None), "<agent_runtime>")
            _add_path_variants(rules, getattr(settings, "projects_root", None), "<projects_root>")
        if repo_root is not None:
            _add_path_variants(rules, repo_root, "<repo_root>")

        # Static host path baselines.
        rules.extend(
            [
                ("/var/run/docker.sock", "<docker_socket>"),
                ("/etc/lovshik-hub", "<hub_config>"),
                ("/run/lovshik-hub", "<hub_runtime>"),
            ]
        )
        return cls(path_replacements=rules)

    def _apply_path_rules(self, text: str) -> str:
        result = text
        for pattern, placeholder in self._path_rules:
            result = pattern.sub(placeholder, result)
        return result

    def _apply_patterns(
        self,
        text: str,
        *,
        exact_pattern: re.Pattern[str] | None,
    ) -> str:
        out = text
        if exact_pattern is not None:
            out = exact_pattern.sub(REDACTED_MARKER, out)
        out = _PEM_INLINE_RE.sub(REDACTED_MARKER, out)
        out = _AUTH_HEADER_RE.sub(rf"\1{REDACTED_MARKER}", out)
        out = _CRED_URL_RE.sub(rf"\1\2:{REDACTED_MARKER}@", out)
        for token_re in _STANDALONE_TOKEN_PATTERNS:
            out = token_re.sub(REDACTED_MARKER, out)
        out = _KV_DOUBLE_QUOTED_RE.sub(rf'\1"{REDACTED_MARKER}"', out)
        out = _KV_SINGLE_QUOTED_RE.sub(rf"\1'{REDACTED_MARKER}'", out)
        out = _KV_UNQUOTED_RE.sub(rf"\1{REDACTED_MARKER}", out)
        out = self._apply_path_rules(out)
        return out

    def redact_line(
        self,
        line: str | bytes,
        *,
        max_bytes: int = DEFAULT_LINE_MAX_BYTES,
        pre_redact_max_bytes: int = DEFAULT_PRE_REDACT_MAX_BYTES,
        exact_pattern: re.Pattern[str] | None = None,
        exact_secrets: Sequence[str] | None = None,
        state: RedactionState | None = None,
    ) -> tuple[str, bool]:
        """Decode, sanitize, redact (before truncating), and bound one log line."""
        raw_text = (
            line.decode("utf-8", errors="replace") if isinstance(line, (bytes, bytearray)) else str(line)
        )
        cleaned = strip_unsafe_chars(raw_text)
        pre_text, pre_truncated = _truncate_utf8_prefix(cleaned, pre_redact_max_bytes)

        # Stateful multi-line PEM block tracking.
        if state is not None:
            if state.in_pem_block:
                if _PEM_END_RE.search(pre_text):
                    state.in_pem_block = False
                return REDACTED_MARKER, pre_truncated
            has_begin = bool(_PEM_BEGIN_RE.search(pre_text))
            has_end = bool(_PEM_END_RE.search(pre_text))
            if has_begin and not has_end:
                state.in_pem_block = True
                return REDACTED_MARKER, pre_truncated

        compiled = exact_pattern
        if compiled is None and exact_secrets:
            compiled = compile_exact_secrets_pattern(exact_secrets)

        redacted = self._apply_patterns(pre_text, exact_pattern=compiled)
        final_text, post_truncated = _truncate_utf8_prefix(redacted, max_bytes)
        return final_text, (pre_truncated or post_truncated)

    def redact_text(
        self,
        text: str | bytes,
        *,
        max_bytes: int = DEFAULT_TEXT_MAX_BYTES,
        exact_pattern: re.Pattern[str] | None = None,
        exact_secrets: Sequence[str] | None = None,
        keep_tail: bool = True,
    ) -> str:
        """Redact multi-line text with shared PEM state, then bound strictly to ``max_bytes``."""
        raw_text = (
            text.decode("utf-8", errors="replace") if isinstance(text, (bytes, bytearray)) else str(text)
        )
        if not raw_text:
            return ""
        compiled = exact_pattern
        if compiled is None and exact_secrets:
            compiled = compile_exact_secrets_pattern(exact_secrets)

        state = RedactionState()
        redacted_lines: list[str] = []
        # Redact ALL lines first so multi-line PEM blocks entering before the tail stay tracked.
        for line in raw_text.splitlines():
            redacted_line, _trunc = self.redact_line(
                line,
                max_bytes=max(DEFAULT_LINE_MAX_BYTES, max_bytes),
                pre_redact_max_bytes=max(DEFAULT_PRE_REDACT_MAX_BYTES, max_bytes),
                exact_pattern=compiled,
                state=state,
            )
            redacted_lines.append(redacted_line)

        joined = "\n".join(redacted_lines)
        if keep_tail:
            bounded, _ = _truncate_utf8_tail(joined, max_bytes)
        else:
            bounded, _ = _truncate_utf8_prefix(joined, max_bytes)
        return bounded
