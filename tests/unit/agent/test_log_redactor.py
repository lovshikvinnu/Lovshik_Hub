"""Unit tests for LineLogRedactor, SecretValueCache, Compose log_tail integration, and plane separation."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import quote, quote_plus

import pytest

from hub.agent.compose import MAX_LOG_TAIL_BYTES, StackManager, _sanitize_and_truncate_log_tail
from hub.agent.log_redactor import (
    DEFAULT_LINE_MAX_BYTES,
    DEFAULT_PRE_REDACT_MAX_BYTES,
    REDACTED_MARKER,
    LineLogRedactor,
    RedactionState,
    SecretValueCache,
    compile_exact_secrets_pattern,
    strip_unsafe_chars,
    truncate_utf8_bytes,
)
from hub.config.settings import Settings


def test_strip_unsafe_chars_removes_ansi_nul_and_cr() -> None:
    raw = (
        "\x1b[31mERROR\x1b[0m\r\n"
        "\x1b]0;window-title\x07"
        "\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\"
        "\x1bMhello\x00world\r"
    )
    cleaned = strip_unsafe_chars(raw)
    assert "\x1b" not in cleaned
    assert "\x00" not in cleaned
    assert "\r" not in cleaned
    assert "ERROR\n" in cleaned
    assert "link" in cleaned
    assert "helloworld" in cleaned


@pytest.mark.parametrize(
    ("raw_line", "leaked_fragment"),
    [
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.supersecret", "supersecret"),
        ("Proxy-Authorization: Basic dXNlcjpwYXNzMTIzNA==", "dXNlcjpwYXNzMTIzNA"),
        ("Authorization: Digest realm=test,nonce=abc123", "realm=test"),
        ("authorization=token tok_secret_987654", "tok_secret_987654"),
        ("postgres://appuser:PgSecret!9@db.internal:5432/app", "PgSecret!9"),
        ("postgresql://appuser:PgSecret!10@db.internal:5432/app", "PgSecret!10"),
        ("mysql://root:MysqlPass!1@127.0.0.1:3306/db", "MysqlPass!1"),
        ("redis://default:RedisPass!2@cache:6379/0", "RedisPass!2"),
        ("mongodb+srv://admin:MongoPass!3@cluster.local/db", "MongoPass!3"),
        ("amqp://guest:AmqpPass!4@mq:5672/", "AmqpPass!4"),
        ("https://deploy:HttpsTok!5@git.example.com/org/repo.git", "HttpsTok!5"),
        ("aws_key=AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("temp=ASIAIOSFODNN7EXAMPLE", "ASIAIOSFODNN7EXAMPLE"),
        ("token ghp_1234567890abcdef1234", "ghp_1234567890abcdef1234"),
        ("pat github_pat_11ABCDEFGH0123456789abcdef", "github_pat_11ABCDEFGH0123456789abcdef"),
        ("openai=sk-proj-1234567890abcdef", "sk-proj-1234567890abcdef"),
        ("anthropic=sk-ant-api03-1234567890", "sk-ant-api03-1234567890"),
        ("legacy=sk-1234567890abcdef1234", "sk-1234567890abcdef1234"),
        ("slack=xoxb-1234567890-abcdef", "xoxb-1234567890-abcdef"),
        ("gitlab=glpat-1234567890abcdef", "glpat-1234567890abcdef"),
        (
            "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        ),
        ("key=AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQ", "AGE-SECRET-KEY-1"),
        ('DB_PASSWORD="SuperSecretPassword1"', "SuperSecretPassword1"),
        ("db_password='SingleQuotedSecret2'", "SingleQuotedSecret2"),
        ("MY_API_TOKEN=UnquotedSecret3 next", "UnquotedSecret3"),
        ("client-secret: yaml_secret_4", "yaml_secret_4"),
        ('{"password": "JsonPassword123"}', "JsonPassword123"),
        ('{"Authorization": "Bearer JsonBearerTok999"}', "JsonBearerTok999"),
        ("{'api_key': 'DictApiKey888'}", "DictApiKey888"),
        ("redis://:RedisOnlyPass@cache:6379/0", "RedisOnlyPass"),
        ("amqp://:AmqpOnlyPass@mq:5672/", "AmqpOnlyPass"),
    ],
)
def test_redact_line_patterns_and_idempotency(raw_line: str, leaked_fragment: str) -> None:
    redactor = LineLogRedactor()
    first, truncated = redactor.redact_line(raw_line)
    assert truncated is False
    assert leaked_fragment not in first
    assert REDACTED_MARKER in first

    second, truncated2 = redactor.redact_line(first)
    assert truncated2 is False
    assert second == first


def test_multiline_and_inline_pem_redaction() -> None:
    redactor = LineLogRedactor()
    state = RedactionState()
    lines = [
        "before key",
        "-----BEGIN RSA PRIVATE KEY-----",
        "MIIEowIBAAKCAQEAsecretline1",
        "secretline2====",
        "-----END RSA PRIVATE KEY-----",
        "after key visible",
    ]
    out = [redactor.redact_line(line, state=state)[0] for line in lines]
    assert out == [
        "before key",
        REDACTED_MARKER,
        REDACTED_MARKER,
        REDACTED_MARKER,
        REDACTED_MARKER,
        "after key visible",
    ]
    assert state.in_pem_block is False

    inline = (
        "dump=-----BEGIN EC PRIVATE KEY-----\\nMHcCAQEEISECRET\\n-----END EC PRIVATE KEY----- done"
    )
    inline_out, _ = redactor.redact_line(inline)
    assert "MHcCAQEEISECRET" not in inline_out
    assert REDACTED_MARKER in inline_out
    assert inline_out.endswith(" done")


def test_redact_before_truncate_and_multibyte_utf8_boundaries() -> None:
    redactor = LineLogRedactor()
    secret = "TopSecretToken999999"
    # Place secret straddling DEFAULT_LINE_MAX_BYTES (16384), fully inside 18432 pre-redact buffer.
    pad_len = DEFAULT_LINE_MAX_BYTES - 8
    line = ("x" * pad_len) + f" TOKEN={secret} trailing"
    assert len(line.encode("utf-8")) < DEFAULT_PRE_REDACT_MAX_BYTES

    out, truncated = redactor.redact_line(line, exact_secrets=[secret])
    assert truncated is True
    assert len(out.encode("utf-8")) <= DEFAULT_LINE_MAX_BYTES
    assert "TopSecret" not in out
    assert secret not in out
    # Marker itself must not be partially clipped right at the byte boundary.
    assert not out.endswith("[REDAC")
    assert not out.endswith("[REDACTED")

    # Multi-byte UTF-8 boundary truncation must never raise or split characters.
    mb_text = "é" * 20 + "🚀" * 10
    cut, was_cut = truncate_utf8_bytes(mb_text, 15)
    assert was_cut is True
    assert len(cut.encode("utf-8")) <= 15
    cut.encode("utf-8").decode("utf-8", errors="strict")

    # Marker boundary clipping guard.
    marker_cut, was_cut2 = truncate_utf8_bytes("abcd[REDACTED]", 8)
    assert was_cut2 is True
    assert marker_cut == "abcd"


def test_host_path_scrubbing_respects_boundaries_and_missing_paths(tmp_path: Path) -> None:
    missing_age = tmp_path / "nonexistent" / "keys.txt"
    missing_secrets = tmp_path / "nonexistent-secrets"
    settings = Settings(
        env="development",
        cookie_secure=False,
        sops_age_key_file=missing_age,
        sops_secrets_dir=missing_secrets,
    )
    redactor = LineLogRedactor.from_settings(settings, repo_root=tmp_path / "repo")
    text = (
        f"key={missing_age} sec={missing_secrets}/app.enc.yaml "
        "sock=/var/run/docker.sock exact=/srv/apps/akira sibling=/srv/apps2/akira"
    )
    custom = LineLogRedactor(path_replacements=[("/srv/apps", "<apps>")])
    out_custom, _ = custom.redact_line(text)
    assert "<apps>/akira" in out_custom
    assert "/srv/apps2/akira" in out_custom

    out_settings, _ = redactor.redact_line(text)
    assert str(missing_age) not in out_settings
    assert "<hub_key_path>" in out_settings
    assert str(missing_secrets) not in out_settings
    assert "<sops_secrets_dir>" in out_settings
    assert "/var/run/docker.sock" not in out_settings
    assert "<docker_socket>" in out_settings


def test_compile_exact_secrets_pattern_variants_and_case_sensitivity() -> None:
    short_pat = compile_exact_secrets_pattern(["ab", "xyz", ""])
    assert short_pat is None

    raw = "My$Sec! Pass/1"
    pat = compile_exact_secrets_pattern([raw, "abc"])
    assert pat is not None

    assert pat.search(raw) is not None
    assert pat.search(raw.replace("$", "$$")) is not None
    assert pat.search(quote(raw, safe="")) is not None
    assert pat.search(quote_plus(raw)) is not None
    assert pat.search(raw.lower()) is None
    assert pat.search("abc") is None


def test_secret_value_cache_ttl_mtime_invalidate_clear_and_repr() -> None:
    cache = SecretValueCache(ttl_s=0.1)
    pat = compile_exact_secrets_pattern(["SecretValue123"])
    assert pat is not None

    hit, val = cache.get_if_fresh("akira", 100)
    assert (hit, val) == (False, None)

    cache.put("akira", 100, pat)
    assert "SecretValue123" not in repr(cache)
    assert "entries=1" in repr(cache)

    hit, val = cache.get_if_fresh("akira", 100)
    assert hit is True
    assert val is pat

    # mtime change invalidates immediately.
    hit, val = cache.get_if_fresh("akira", 101)
    assert (hit, val) == (False, None)

    cache.put("akira", 101, pat)
    cache.invalidate("akira")
    hit, val = cache.get_if_fresh("akira", 101)
    assert (hit, val) == (False, None)

    cache.put("akira", 200, pat)
    cache.clear()
    hit, val = cache.get_if_fresh("akira", 200)
    assert (hit, val) == (False, None)

    # TTL expiration.
    cache.put("akira", 300, pat)
    time.sleep(0.12)
    hit, val = cache.get_if_fresh("akira", 300)
    assert (hit, val) == (False, None)


def test_compose_log_tail_uses_line_log_redactor_and_preserves_64k_cap(tmp_path: Path) -> None:
    secret = "S0ps$Secret#Value"
    projects_root = tmp_path / "projects"
    redactor = LineLogRedactor(path_replacements=[(str(projects_root), "<projects_root>")])

    # Confirm StackManager accepts injected log_redactor.
    mgr = StackManager(
        projects_root=projects_root,
        agent_runtime_dir=tmp_path / "runtime",
        git_keys_dir=tmp_path / "keys",
        log_redactor=redactor,
    )
    assert mgr._log_redactor is redactor

    huge_prefix = "line ok\n" * 10_000
    raw = (
        f"-----BEGIN PRIVATE KEY-----\nINNERKEYDATA\n-----END PRIVATE KEY-----\n"
        f"{huge_prefix}"
        f"url=postgres://u:DbPass!9@db/main\n"
        f"escaped={secret.replace('$', '$$')}\n"
        f"path={projects_root}/akira/compose.yaml\n"
    )
    tail = _sanitize_and_truncate_log_tail(
        raw,
        secret_values=[secret],
        max_bytes=MAX_LOG_TAIL_BYTES,
        redactor=redactor,
    )
    assert len(tail.encode("utf-8")) <= MAX_LOG_TAIL_BYTES
    assert "INNERKEYDATA" not in tail
    assert "DbPass!9" not in tail
    assert secret not in tail
    assert secret.replace("$", "$$") not in tail
    assert str(projects_root) not in tail
    assert "<projects_root>/akira/compose.yaml" in tail
    assert REDACTED_MARKER in tail

    # Multi-line PEM entering BEFORE the 64 KiB tail window must still redact inside the tail.
    pem_prefix = "-----BEGIN OPENSSH PRIVATE KEY-----\n"
    pem_body = ("b3BlbnNzaC1rZXktdjE-SECRET\n") * 4000
    tail_pem = _sanitize_and_truncate_log_tail(
        pem_prefix + pem_body + "-----END OPENSSH PRIVATE KEY-----\ntrailing-ok\n",
        max_bytes=MAX_LOG_TAIL_BYTES,
        redactor=redactor,
    )
    assert len(tail_pem.encode("utf-8")) <= MAX_LOG_TAIL_BYTES
    assert "b3BlbnNzaC1rZXktdjE-SECRET" not in tail_pem
    assert tail_pem.endswith("trailing-ok")


def test_log_redactor_plane_separation_fresh_interpreter() -> None:
    code = (
        "import sys, hub.agent.log_redactor; "
        "forbidden = ('fastapi', 'starlette', 'sqlalchemy', 'docker', 'hub.db.engine', 'hub.audit'); "
        "loaded = [m for m in forbidden if m in sys.modules]; "
        "assert not loaded, f'Forbidden modules loaded: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
