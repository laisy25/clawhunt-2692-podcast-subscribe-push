"""在真实 uvicorn 进程上跑一遍推送链路，产出 evidence/http-transcript.txt。

流程：重建独立的 demo 库 → `alembic upgrade head` → 造虚构数据 → 起 uvicorn →
逐个打接口（发布、重复发布、下架、重新上线、查批次/明细、未知节目）→ 收工杀进程。

用法（仓库根目录）：

    python scripts/http_demo.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

EVIDENCE = REPO_ROOT / "evidence" / "http-transcript.txt"
PG = {
    "host": os.environ.get("PODCAST_TEST_PG_HOST", "127.0.0.1"),
    "port": int(os.environ.get("PODCAST_TEST_PG_PORT", "55492")),
    "user": os.environ.get("PODCAST_TEST_PG_USER", "postgres"),
}
DEMO_DB = "podcast_push_2692_demo"
DEMO_URL = f"postgresql+psycopg://{PG['user']}@{PG['host']}:{PG['port']}/{DEMO_DB}"
API = "http://127.0.0.1:8269"
TEMPLATE_ID = "tmpl-2692-demo"

ORG_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
SHOW_ID = uuid.UUID("aaaaaaaa-2692-4000-8000-000000000001")
EPISODE_ID = uuid.UUID("bbbbbbbb-2692-4000-8000-000000000001")


def log(lines: list[str], text: str = "") -> None:
    lines.append(text)
    print(text)


def reset_database() -> None:
    with psycopg.connect(dbname="postgres", autocommit=True, **PG) as admin, admin.cursor() as cur:
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
            (DEMO_DB,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{DEMO_DB}"')
        cur.execute(f'CREATE DATABASE "{DEMO_DB}"')


def migrate() -> None:
    env = dict(os.environ, PODCAST_DATABASE_URL=DEMO_URL)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise SystemExit(f"alembic upgrade 失败：{result.stderr}")


def seed() -> None:
    from app.db import build_session_factory, create_engine_from_url
    from app.models import PodcastEpisode, PodcastShow, PodcastSubscription

    engine = create_engine_from_url(DEMO_URL)
    factory = build_session_factory(engine)
    with factory() as session:
        session.add(
            PodcastShow(
                id=SHOW_ID,
                org_id=ORG_ID,
                site_id=SITE_ID,
                slug="industry-salon",
                title="产业会客厅",
                status="active",
                created_by="demo",
            )
        )
        session.flush()
        session.add(
            PodcastEpisode(
                id=EPISODE_ID,
                org_id=ORG_ID,
                site_id=SITE_ID,
                show_id=SHOW_ID,
                slug="ep-2026-12-pilot",
                title="第一期：会员空间的产业连接方法论与落地路径复盘",
                guest_display_name="嘉宾甲（虚构）",
                status="draft",
                created_by="demo",
            )
        )
        for index in range(1, 6):
            session.add(
                PodcastSubscription(
                    id=uuid.uuid5(SHOW_ID, f"sub-{index}"),
                    org_id=ORG_ID,
                    site_id=SITE_ID,
                    user_id=uuid.uuid5(EPISODE_ID, f"user-{index}"),
                    openid=f"demo-openid-{index:03d}",
                    scope="all",
                    show_id=None,
                    status="active",
                    remaining_quota=0 if index == 5 else 2,
                    created_by="demo",
                )
            )
        session.commit()
    engine.dispose()


def start_server() -> subprocess.Popen[str]:
    env = dict(
        os.environ,
        PODCAST_DATABASE_URL=DEMO_URL,
        PODCAST_PUSH_TEMPLATE_ID=TEMPLATE_ID,
        PODCAST_BUSINESS_TIMEZONE="Asia/Shanghai",
        PODCAST_PUSH_RATE_LIMIT_PER_SECOND="20",
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app_from_env",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            "8269",
            "--log-level",
            "warning",
        ],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            response = httpx.get(f"{API}/healthz", timeout=1.0, trust_env=False)
            if response.status_code == 200:
                return process
        except httpx.HTTPError:
            time.sleep(0.3)
    process.terminate()
    raise SystemExit("uvicorn 30 秒内没有起来")


def call(lines: list[str], client: httpx.Client, method: str, path: str, body=None, note=""):
    if note:
        log(lines, f"# {note}")
    log(lines, f">>> {method} {path}")
    if body is not None:
        log(lines, "请求体: " + json.dumps(body, ensure_ascii=False))
    response = client.request(method, path, json=body) if body is not None else client.request(
        method, path
    )
    log(lines, f"<<< {response.status_code} {response.reason_phrase}")
    try:
        log(lines, json.dumps(response.json(), ensure_ascii=False, indent=2))
    except json.JSONDecodeError:
        log(lines, response.text[:500])
    log(lines)
    return response


def main() -> int:
    lines: list[str] = []
    log(lines, "# 真实 uvicorn 进程上的推送链路转录（数据全部虚构）")
    log(lines, f"# 时间：{datetime.now(UTC).isoformat()}")
    log(lines, f"# 数据库：{DEMO_DB}（alembic upgrade head 后由脚本造数）")
    log(lines)

    reset_database()
    migrate()
    seed()

    process = start_server()
    try:
        with httpx.Client(base_url=API, timeout=30.0, trust_env=False) as client:
            call(lines, client, "GET", "/healthz", note="服务探活")

            first = call(
                lines,
                client,
                "POST",
                f"/api/podcast/episodes/{EPISODE_ID}/publish",
                {"actor": "editor-001"},
                note="首次上线：订阅者 5 人，其中 1 人额度为 0",
            )
            first_batch = first.json()["batches"][0]
            log(
                lines,
                f"# 首次批次：total={first_batch['total']} sent={first_batch['sent']} "
                f"skipped={first_batch['skipped']} status={first_batch['status']}",
            )
            log(lines)

            call(
                lines,
                client,
                "POST",
                f"/api/podcast/episodes/{EPISODE_ID}/publish",
                {"actor": "editor-001"},
                note="未下架就重复发布：状态机拒绝（409）",
            )

            call(
                lines,
                client,
                "POST",
                f"/api/podcast/episodes/{EPISODE_ID}/unpublish",
                {"actor": "editor-001", "reason": "音频返工"},
                note="下架",
            )

            second = call(
                lines,
                client,
                "POST",
                f"/api/podcast/episodes/{EPISODE_ID}/publish",
                {"actor": "editor-001"},
                note="下架后重新上线：本次只应全部 skipped（不重复推送）",
            )
            second_batch = second.json()["batches"][0]
            log(
                lines,
                f"# 第二次批次：total={second_batch['total']} sent={second_batch['sent']} "
                f"skipped={second_batch['skipped']} status={second_batch['status']}",
            )
            log(lines)

            call(
                lines,
                client,
                "GET",
                f"/api/podcast/episodes/{EPISODE_ID}/push-batches",
                note="批次查询：两个批次、四类计数",
            )
            call(
                lines,
                client,
                "GET",
                f"/api/podcast/episodes/{EPISODE_ID}/push-logs",
                note="明细查询：每条记录的最终状态",
            )
            call(
                lines,
                client,
                "POST",
                "/api/podcast/push/drain?limit=5",
                note="worker 排空事件（此时已无待处理事件）",
            )
            call(
                lines,
                client,
                "POST",
                f"/api/podcast/episodes/{uuid.uuid4()}/publish",
                {"actor": "editor-001"},
                note="不存在的节目（404）",
            )
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()
        log(lines, f"# uvicorn 已停止（pid={process.pid}）")

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    with EVIDENCE.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    print(f"已写入 {EVIDENCE.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
