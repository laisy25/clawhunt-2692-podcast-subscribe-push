# 会员空间平台 · 播客上线订阅消息推送（S6-POD-028）

节目首次进入 `published`（监听状态机事件）时，向订阅了该栏目或「全部栏目」的会员推送
微信小程序订阅消息。本仓库交付推送编排、`push_batch` / `push_log` 两张表与 Alembic 迁移、
可脚本化的微信接口桩、以及 **129 个跑在真实 PostgreSQL 16 + 真实迁移上的测试**。

四条验收的落点：

| 验收 | 实现 | 用例 |
| --- | --- | --- |
| 同一节目发布两次，每位订阅者只收到 1 条 | `push_log` 的 `(episode_id, user_id)` 唯一索引 + 触发前查重 | `tests/test_publish_dedupe.py::test_second_publish_does_not_resend` |
| 额度 0 的用户计入 skipped 且不调接口 | 解析订阅者时不过滤额度，发送前短路 | `tests/test_quota_skip.py::test_zero_quota_user_is_skipped_without_api_call` |
| 5xx 同一用户最多重试 3 次 | 首次 + `max_retries`(默认 3) 次指数退避 | `tests/test_retry.py::test_5xx_retries_three_times_then_fails` |
| 中途下架后四类计数等于 total | 每条发送前重读状态，剩余记 cancelled，收口断言 | `tests/test_publish_dedupe.py::test_unpublish_mid_push_cancels_remaining` |

## 快速开始

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt

# 连接串、模板 ID、限速全部走环境变量（见 .env.example），代码里没有默认密钥
export PODCAST_DATABASE_URL='postgresql+psycopg://podcast_app@127.0.0.1:5432/podcast_push'
export PODCAST_PUSH_TEMPLATE_ID='your-template-id'

python -m alembic upgrade head
uvicorn app.main:create_app_from_env --factory --host 127.0.0.1 --port 8000
```

启动后：`GET /healthz`；接口文档 `http://127.0.0.1:8000/docs`。

## 测试

```bash
export PODCAST_TEST_PG_HOST=127.0.0.1
export PODCAST_TEST_PG_PORT=55492
export PODCAST_TEST_PG_USER=postgres
export PODCAST_TEST_DB=podcast_push_2692_test
export PODCAST_DATABASE_URL="postgresql+psycopg://${PODCAST_TEST_PG_USER}@${PODCAST_TEST_PG_HOST}:${PODCAST_TEST_PG_PORT}/${PODCAST_TEST_DB}"

python -m pytest          # 129 passed
```

重新生成 `evidence/`（测试输出 + PostgreSQL 版本 + 实际 DDL）：

```bash
export PODCAST_PG_BIN=/path/to/pgsql/bin   # PostgreSQL 16 的 bin 目录；不设则找仓库同级/上两级 _pg 或 PATH
python scripts/collect_evidence.py
```

脚本先定位 `psql` / `pg_dump`：查找顺序是 `PODCAST_PG_BIN` → 仓库同级与上两级的
`_pg/ext/pgsql/bin` → `PATH`，都没有就立即报错退出（不会先跑完测试再留半截证据）。
然后跑全量测试、查数据库版本、导 DDL，**三项都成功才一次性写** `evidence/tests.txt`、
`evidence/pg-version.txt`、`evidence/pg-ddl.sql`；任一项失败（测试非 0、psql/pg_dump 失败）
则三个文件都不改写，只打印诊断并以 exit 1 退出。

测试**不用 SQLite、不用 `create_all` 绕迁移**：会话级 `DROP/CREATE DATABASE` 后
`alembic upgrade head`，每个用例前 `TRUNCATE` 全部业务表。原因是去重与批次闭合
依赖的是数据库里的**唯一索引、部分索引与 CHECK 约束**，换成内存库就测不到真东西。
微信订阅消息接口与 access_token 用 `tests/conftest.py` 注入的桩替换，故障注入也打在桩上，
业务代码走的是和线上一致的路径。全量输出见 `evidence/tests.txt`。

测试账号需要 `CREATEDB`（会话夹具会删建测试库）。一次性初始化：

```sql
CREATE ROLE podcast_push_test LOGIN PASSWORD 'change-me' CREATEDB;
CREATE DATABASE podcast_push_2692_test OWNER podcast_push_test;
```

## 推送语义

### 触发与批次

状态机 `EpisodeStateMachine.publish()` 是唯一把节目推进到 `published` 的地方，
它在**同一个事务**里写一条 `domain_event`（`dedupe_key = podcast.episode.published:<episode>:<publish_seq>`）。
事件监听器用 `SELECT ... FOR UPDATE SKIP LOCKED` 领事件，再调 `PushService.trigger()`。
好处：发布动作与推送解耦，发布成功不会因为推送失败而回滚；事件可按 `publish_seq` 去重。

每次触发创建一个 `push_batch`（`episode_id/total/sent/failed/skipped/cancelled/status`），
`total` 是本次解析出的目标用户数（**包含额度为 0 的人**，他们计入 `skipped`）。
同一节目同时只允许一个 `running` 批次（部分唯一索引），并发触发直接 409。

### 谁会被推送

订阅 `scope='all'`（全部栏目）或 `scope='show'` 且 `show_id` 等于该节目所属栏目的
`status='active'` 用户，按 `user_id` 去重（同一用户同时有 show 与 all 订阅时只推一次，
额度从更具体的 show 订阅扣）。额度 `remaining_quota <= 0` 的用户不调用接口，直接落
`skipped / quota_exhausted`。

### 消息内容

| 模板字段 | 取值 |
| --- | --- |
| `thing1` | 节目标题，截断到 20 字 |
| `name2` | 嘉宾显示名，截断到 20 字 |
| `time3` | 上线时间，业务时区 `YYYY-MM-DD HH:MM` |

跳转路径：`pages/podcast/episode?slug=<slug>&from=subscribe`（模板由
`PODCAST_PUSH_PAGE_PATH_TEMPLATE` 配置，必须含 `{slug}`）。

### 去重（验收 1）

`push_log` 在 `(episode_id, user_id)` 上唯一，且是**硬约束**（软删除也不释放）。
触发时先查重（命中记 `skipped/already_pushed`），写入时再由唯一索引兜底；
因此"节目下架后重新上线"也好、事件被重复投递也好，同一位订阅者只会收到 1 条。

### 重试与错误分类（验收 3）

| 情况 | 处理 | `push_log.status` |
| --- | --- | --- |
| 网络错误 / 超时 / 5xx | 指数退避 `base × multiplier^(n-1)`（上限 `retry_max_seconds`），首次 + 最多 3 次重试 | `failed`（`retry_exhausted`） |
| 用户拒收类错误码（默认 43101/43104） | 额度置 0，不重试 | `skipped`（`user_rejected`） |
| 其他 4xx（模板/参数/内容非法） | 不重试 | `failed`（`wechat_4xx`） |
| 成功 | 额度 -1 | `sent` |

口径明确：**"最多重试 3 次" = 首次 1 次调用 + 至多 3 次重试 = 至多 4 次调用**，
`push_log.attempts` 记录总调用次数（上限 `1 + PODCAST_PUSH_MAX_RETRIES`）。

### 限速（全局限速每秒 20 条）

`app/services/rate_limit.py` 的令牌桶，**每次调用（含重试）** 都要先取令牌，
默认容量 1（严格匀速、每 50ms 一条）；桶在进程内跨批次共享。
测试用假时钟断言相邻两次调用的间隔正好 0.05s，另有一个真时钟用例证明墙钟确实被拖慢。

### 中途下架（验收 4）

每条发送前重新读一次节目状态；发现不是 `published` 就把当前与剩余未发送的一律记
`cancelled / episode_unpublished`，重试循环里同样会在退避前检查。
批次收口时断言 `sent + failed + skipped + cancelled == total`，不相等直接抛
`PushInvariantError`（让批次暴露问题，而不是悄悄少发）。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| POST | `/api/podcast/episodes/{id}/publish` | 状态机发布 + 排空发布事件（返回批次汇总） |
| POST | `/api/podcast/episodes/{id}/unpublish` | 下架（推送进行中会触发剩余取消） |
| POST | `/api/podcast/push/drain?limit=N` | worker 用：排空待处理发布事件 |
| GET | `/api/podcast/episodes/{id}/push-batches` | 批次列表与四类计数 |
| GET | `/api/podcast/episodes/{id}/push-logs` | 明细（状态、调用次数、错误码、msgid） |
| GET | `/healthz` | 探活 |

错误统一信封，调用方按 `code` 分支：

```json
{"error": {"code": "episode_already_published", "message": "节目已处于 published 状态（状态机拒绝重复发布）", "details": {"publish_seq": 1}}}
```

| 状态码 | code | 场景 |
| --- | --- | --- |
| 404 | `episode_not_found` | 节目不存在或已软删 |
| 409 | `episode_already_published` | 未下架就重复发布 |
| 409 | `episode_not_published` | 下架非 published 节目 / 触发未上线节目 |
| 409 | `push_already_running` | 同一节目已有进行中的批次 |

## 数据模型

统一列：`id(UUID)` / `org_id` / `site_id` / `created_at` / `created_by` / `updated_at` / `deleted_at`，
软删除只置 `deleted_at`；本单没有金额字段（只有额度计数）。

| 表 | 用途 |
| --- | --- |
| `podcast_show` | 栏目 |
| `podcast_episode` | 单集节目：`status`、`publish_seq`、首次/最近上线时间 |
| `podcast_subscription` | 订阅关系 + `remaining_quota`；`scope` 为 show/all |
| `push_batch` | 推送批次与四类计数 |
| `push_log` | 推送明细，`(episode_id, user_id)` 唯一 |
| `domain_event` | 事务性发件箱：发布事件与去重键 |

关键约束：

* `uq_push_log_episode_user`：同一节目对同一用户只有一条明细（去重最后一道闸）；
* `uq_push_batch_running_episode`：同一节目同时只允许一个 running 批次；
* `ck_push_batch_counters_within_total`：四类计数之和不得超过 `total`；
* `uq_podcast_subscription_user_show_live` / `_all_live`：软删后可重新订阅；
* `uq_podcast_episode_slug_live`、`uq_podcast_show_slug_live`：软删后 slug 可复用。

## 目录

```
app/            应用代码（config / db / clock / models / errors / api / services）
migrations/     Alembic 迁移（2692a1：6 张表 + 部分唯一索引 + CHECK）
tests/          129 个用例（去重/额度/重试/限速/取消/约束/迁移/HTTP/桩）
scripts/        收集证据、起 uvicorn 跑真实 HTTP 转录、造演示数据
docs/           设计说明、验收与证据对照
evidence/       测试输出、PG 版本、实际 DDL、HTTP 转录
```

## 对接点（本单交付桩，上线替换）

| 对接点 | 本单实现 | 上线替换 |
| --- | --- | --- |
| 微信订阅消息发送 | `StubSubscribeMessageClient`（可脚本化 5xx/拒收/4xx/超时） | 实现 `SubscribeMessageClient` 协议，调 `POST /cgi-bin/message/subscribe/send` |
| access_token | `StubAccessTokenProvider`（TTL 缓存） | 实现 `AccessTokenProvider`，走小程序基础服务并做全局单例缓存 |
| 发布事件 | `domain_event` 表 + 监听器 | 换成消息队列时，保持 `dedupe_key` 语义即可 |
| 会员身份 / openid | `podcast_subscription.openid`（虚构值） | 由 S3-MINI（会员小程序 v1）提供 openid 映射 |
| 多实例限速 | 进程内令牌桶 | 换 Redis 令牌桶或网关配额（`PushService(limiter=...)` 已可注入） |

## 运维与恢复

* `PushService.recover_stale_pending(older_than_minutes=15)`：把 worker 崩溃遗留的
  `pending` 明细收口为 `failed`，同时把批次计数补平并闭合批次，避免批次永远停在 `running`；
* 批次不闭合时收口直接抛 `PushInvariantError`，宁可报警也不静默少发；
* 告警建议：`push_batch.status='running'` 超过 10 分钟、`failed` 比例 > 5%、
  `domain_event.status='failed'`。

## 数据与保密

示例数据全部虚构（栏目、节目、嘉宾、openid 均为占位值），仓库内不含任何真实个人信息或
企业信息，也不出现客户名称。模板 ID、连接串、凭据只从环境变量读取，不入库、不进仓库；
不引入任何向境外发送数据的第三方 SDK。

## 证据清单

| 文件 | 内容 |
| --- | --- |
| `evidence/tests.txt` | `python -m pytest` 全量输出（129 passed） |
| `evidence/pg-version.txt` | 测试库 PostgreSQL 版本与编码 |
| `evidence/pg-ddl.sql` | `pg_dump --schema-only` 导出的实际表结构 |
| `evidence/http-transcript.txt` | 真实 uvicorn 进程上发布/重复发布/下架/重发/查询的请求响应 |

## 不包含

* 不实现真实微信接口调用与模板报备（用同一协议的桩，上线只需替换两个类）；
* 不实现多实例共享令牌桶（单实例 20/s；多实例需换 Redis，接口已预留）；
* 不做「节目更新提醒」「定时预约推送」等其它消息类型；
* 不做小程序端页面（`pages/podcast/episode` 属会员小程序 v1 工单）。
