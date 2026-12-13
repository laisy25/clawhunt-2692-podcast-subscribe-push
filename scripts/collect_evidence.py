"""收集证据：测试全量输出、PostgreSQL 版本、实际 DDL。

用法（仓库根目录）：

    PODCAST_PG_BIN=/path/to/pgsql/bin python scripts/collect_evidence.py

依赖：本机可用的 PostgreSQL 16 客户端（``pg_dump``/``psql``）。查找顺序是
``PODCAST_PG_BIN`` → 仓库同级与上两级的 ``_pg/ext/pgsql/bin`` → PATH；都找不到时
**直接报错退出**，不会先跑完测试再写半截证据。

写入是"全有或全无"：先跑测试、查版本、导 DDL，三项都成功才一次性写
``tests.txt`` / ``pg-version.txt`` / ``pg-ddl.sql``；任一项失败（测试非 0、psql 或
pg_dump 失败）则三个文件都不改写，只打印诊断并以 exit 1 退出，避免出现
"新 tests.txt + 旧 pg-version/pg-ddl" 的半截证据。生成的三个文件都强制写成
UTF-8 + LF，避免 Windows 下 CRLF 让下游统计字数/断言解析出错。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_DIR = REPO_ROOT / "evidence"
# 备选位置：仓库同级的 _pg（clone 后把 PG 放在仓库旁边），以及上两级的 _pg
# （本仓库开发时的 deliveries/<repo> → workspace/_pg 布局）。用元组保留顺序。
DEFAULT_PG_BINS = (
    REPO_ROOT.parent / "_pg" / "ext" / "pgsql" / "bin",
    REPO_ROOT.parent.parent / "_pg" / "ext" / "pgsql" / "bin",
)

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
    """定位 ``psql`` / ``pg_dump``：PODCAST_PG_BIN → 同级/上两级 _pg → PATH。

    全部都没有时明确报错（而不是把命令名直接交给 subprocess 去吃
    ``FileNotFoundError``），避免出现"测试跑完了、证据文件却是半截"的情况。
    """
    exe = name + (".exe" if os.name == "nt" else "")
    override = os.environ.get("PODCAST_PG_BIN")
    bases = (Path(override),) if override else DEFAULT_PG_BINS
    candidates = [base / exe for base in bases]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    tried = "、".join(str(c) for c in candidates)
    raise SystemExit(
        f"找不到 {name}：请设置 PODCAST_PG_BIN 指向 PostgreSQL 16 的 bin 目录"
        f"（已尝试 {tried}，PATH 里也没有），或把 {name} 放进 PATH 后重跑。"
    )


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


def pg_version() -> tuple[str, bool]:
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
        return f"psql 失败：{result.stderr.strip()}", False
    return result.stdout.strip(), True


def pg_ddl() -> tuple[str, bool]:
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
        return f"pg_dump 失败：{result.stderr.strip()}", False
    return result.stdout, True


def main() -> int:
    # 先确认证据工具可用：缺 psql/pg_dump 时立刻失败，避免"测试跑了、证据却是半截"
    pg_binary("psql")
    pg_binary("pg_dump")

    env = os.environ.copy()
    env["PODCAST_DATABASE_URL"] = DATABASE_URL
    env.setdefault("PODCAST_TEST_PG_HOST", PG["host"])
    env.setdefault("PODCAST_TEST_PG_PORT", PG["port"])
    env.setdefault("PODCAST_TEST_PG_USER", PG["user"])
    env.setdefault("PODCAST_TEST_DB", DB_NAME)
    env["PYTHONIOENCODING"] = "utf-8"

    tests = run_pytest(env)
    summary = [line for line in tests.splitlines() if " passed" in line or " failed" in line]
    print("测试汇总：" + (summary[-1] if summary else "（未找到汇总行）"))

    version_text, version_ok = pg_version()
    ddl_text, ddl_ok = pg_ddl()
    tests_ok = "[exit code] 0" in tests

    # 全有或全无：任一项失败都不改写任何 evidence 文件，避免半截证据。
    if not (tests_ok and version_ok and ddl_ok):
        if not tests_ok:
            print("测试未通过，不改写 evidence：" + (summary[-1] if summary else "（无汇总行）"))
            for line in tests.splitlines():
                if line.startswith(("FAILED", "ERROR")):
                    print("  " + line)
        if not version_ok:
            print("pg-version 未生成：" + version_text)
        if not ddl_ok:
            print("pg-ddl 未生成：" + ddl_text)
        print("本次未写入任何 evidence 文件（保留上一份完整证据），exit 1")
        return 1

    write(EVIDENCE_DIR / "tests.txt", tests)
    write(
        EVIDENCE_DIR / "pg-version.txt",
        "测试库 PostgreSQL 版本与编码（psql 直查）：\n\n" + version_text + "\n",
    )
    write(
        EVIDENCE_DIR / "pg-ddl.sql",
        "-- 由 scripts/collect_evidence.py 调用 pg_dump --schema-only 生成\n" + ddl_text,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
