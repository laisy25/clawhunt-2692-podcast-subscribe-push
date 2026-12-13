"""收集证据：测试全量输出、PostgreSQL 版本、实际 DDL。

用法（仓库根目录）：

    python scripts/collect_evidence.py

依赖：本机可用的 PostgreSQL 16 客户端（``pg_dump``/``psql``），路径取 ``PODCAST_PG_BIN``，
默认是 ../../_pg/ext/pgsql/bin。生成的三个文件都强制写成 UTF-8 + LF，
避免 Windows 下 CRLF 让下游统计字数/断言解析出错。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_DIR = REPO_ROOT / "evidence"
DEFAULT_PG_BIN = REPO_ROOT.parent.parent / "_pg" / "ext" / "pgsql" / "bin"

PG = {
    "host": os.environ.get("PODCAST_TEST_PG_HOST", "127.0.0.1"),
    "port": os.environ.get("PODCAST_TEST_PG_PORT", "55492"),
    "user": os.environ.get("PODCAST_TEST_PG_USER", "postgres"),
}
DB_NAME = os.environ.get("PODCAST_TEST_DB", "podcast_push_2692_test")
DATABASE_URL = (
    f"postgresql+psycopg://{PG['user']}@{PG['host']}:{PG['port']}/{DB_NAME}"
)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text.replace("\r\n", "\n"))
    print(f"已写入 {path.relative_to(REPO_ROOT)}（{len(text)} 字符）")


def pg_binary(name: str) -> str:
    override = os.environ.get("PODCAST_PG_BIN")
    base = Path(override) if override else DEFAULT_PG_BIN
    candidate = base / (name + (".exe" if os.name == "nt" else ""))
    return str(candidate if candidate.exists() else name)


def run_pytest(env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stdout or ""
    if (result.stderr or "").strip():
        output += "\n[stderr]\n" + result.stderr
    output += f"\n[exit code] {result.returncode}\n"
    return output


def pg_version() -> str:
    query = (
        "select version();"
        " select current_database(), pg_encoding_to_char(encoding), datcollate, datctype"
        " from pg_database where datname = current_database();"
        " select extname || ' ' || extversion from pg_extension order by extname;"
    )
    result = subprocess.run(
        [
            pg_binary("psql"),
            "-h",
            PG["host"],
            "-p",
            str(PG["port"]),
            "-U",
            PG["user"],
            "-d",
            DB_NAME,
            "-X",
            "-A",
            "-F",
            " | ",
            "-c",
            query,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        return f"psql 失败：{result.stderr.strip()}"
    return result.stdout.strip()


def pg_ddl() -> str:
    result = subprocess.run(
        [
            pg_binary("pg_dump"),
            "-h",
            PG["host"],
            "-p",
            str(PG["port"]),
            "-U",
            PG["user"],
            "-d",
            DB_NAME,
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "--no-comments",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        return f"-- pg_dump 失败：{result.stderr.strip()}\n"
    return result.stdout


def main() -> int:
    env = os.environ.copy()
    env["PODCAST_DATABASE_URL"] = DATABASE_URL
    env.setdefault("PODCAST_TEST_PG_HOST", PG["host"])
    env.setdefault("PODCAST_TEST_PG_PORT", PG["port"])
    env.setdefault("PODCAST_TEST_PG_USER", PG["user"])
    env.setdefault("PODCAST_TEST_DB", DB_NAME)
    env["PYTHONIOENCODING"] = "utf-8"

    tests = run_pytest(env)
    write(EVIDENCE_DIR / "tests.txt", tests)
    summary = [line for line in tests.splitlines() if " passed" in line or " failed" in line]
    print("测试汇总：" + (summary[-1] if summary else "（未找到汇总行）"))

    write(
        EVIDENCE_DIR / "pg-version.txt",
        "测试库 PostgreSQL 版本与编码（psql 直查）：\n\n" + pg_version() + "\n",
    )
    write(
        EVIDENCE_DIR / "pg-ddl.sql",
        "-- 由 scripts/collect_evidence.py 调用 pg_dump --schema-only 生成\n" + pg_ddl(),
    )
    return 0 if "[exit code] 0" in tests else 1


if __name__ == "__main__":
    raise SystemExit(main())
