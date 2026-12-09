"""Fail-closed guard for the dedicated Neon phase 5-7 test database."""
from __future__ import annotations

from urllib.parse import SplitResult, urlsplit


# Exact Neon endpoint confirmed for the isolated tg-index-bot-test project.
# Do not replace this with a broad "*.neon.tech" or database-name-only check.
EXPECTED_TEST_DATABASE_HOST = (
    "ep-soft-butterfly-biwifg9d-pooler.c-5.ap-southeast-1.aws.neon.tech"
)
EXPECTED_TEST_DATABASE_NAME = "neondb"


def validate_test_database_url(database_url: str) -> SplitResult:
    """Return parsed DSN only when it targets the one approved test endpoint."""
    if not isinstance(database_url, str) or not database_url.strip():
        raise RuntimeError("缺少 TEST_DATABASE_URL；拒绝继续。")

    try:
        parsed = urlsplit(database_url.strip())
        hostname = (parsed.hostname or "").rstrip(".").lower()
        database_name = parsed.path.strip("/")
    except ValueError as exc:
        raise RuntimeError(
            "安全保护：TEST_DATABASE_URL 格式无效；拒绝继续。"
        ) from exc

    if (
        parsed.scheme not in {"postgres", "postgresql"}
        or hostname != EXPECTED_TEST_DATABASE_HOST
        or database_name != EXPECTED_TEST_DATABASE_NAME
    ):
        raise RuntimeError(
            "安全保护：TEST_DATABASE_URL 未指向已确认的 Neon 测试项目；"
            "拒绝继续，未执行任何数据库操作。"
        )

    return parsed
