# 签约交接单（sales handover）· S3-SALES-057

合同签署事件驱动的会员空间交接单模型：消费 `sales.contract_signed`，按
`contract_id` 幂等生成一张交接单，装配入驻资料包，向招商顾问与会员经理组
发出通知（桩实现），并在合同作废时把交接单置为 `cancelled`。

## 1. 技术栈与版本

| 组件 | 版本 |
| --- | --- |
| Python | 3.11+ |
| FastAPI | 0.115.6 |
| SQLAlchemy | 2.0.36 |
| Alembic | 1.14.0 |
| PostgreSQL | 16 |
| psycopg | 3.2.3 |
| cryptography（手机号加密） | 44.0.0 |
| pytest / httpx（测试） | 8.3.4 / 0.28.1 |

## 2. 代码结构

```
handover/
  api.py          HTTP 路由（事件入口、交接单读/写、电话解密）
  service.py      领域服务：事件消费、状态机、通知、CRM 同步
  assembly.py     资料包装配 + 商业条款白名单/黑名单校验
  intake.py       入驻必填项规范化与缺失计算
  models.py       sales_handovers / sales_handover_events / sales_handover_notifications
  ports.py        企业、联系人、合同、到访、顾问备注的读模型端口（夹具实现）
  routing.py      事件标识的租户校验（合同/线索/站点/顾问必须同属一个组织）
  crm.py          CRM 端口（可切换成功/失败桩）
  notifications.py 通知端口（数据库记账桩，可直接换成网关客户端）
  security.py     身份、角色与站点范围 + 事件入口签名校验（常量时间比较）
  signing.py      HMAC-SHA256 请求签名（时间戳与请求体一起签名）
  logging_utils.py 日志脱敏（密钥统一渲染为 ***）
  crypto.py       手机号 Fernet 加解密（v1: 前缀便于轮换）
  sanitise.py     自由文本净化（剥离标签、限长），入库前统一处理
alembic/          初始迁移（三张表、约束与索引）
fixtures/seed.json 虚构客户数据（企业/联系人/合同/到访/备注，owners 给出归属组织）
tests/            106 条 pytest，逐条覆盖 4 条 AC 与安全/加密/净化/CRM/租户隔离分支
docs/package-fields.md 资料包字段说明（交付物）
scripts/offline_checks.py 自包含自检（SQLite 内存库，68 项断言）
docs/checks/      真实运行日志（迁移、pytest、HTTP 冒烟）
```

## 3. 配置（仅环境变量）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| `HANDOVER_DATABASE_URL` | 是 | `postgresql+psycopg://USER@DB_HOST:PORT/DB_NAME` |
| `HANDOVER_PHONE_KEY` | 是 | 32 字节 urlsafe base64 的 Fernet 密钥 |
| `HANDOVER_EVENT_SIGNING_SECRET` | 事件入口必填 | 事件投递方与本单位共享的 HMAC 签名密钥 |
| `HANDOVER_IDENTITY_MODE` | 否 | `gateway`（默认，校验网关签名）或 `dev` |
| `HANDOVER_GATEWAY_TOKEN` | gateway 模式必填 | 网关注入身份的 HMAC 签名密钥 |
| `HANDOVER_REPLAY_WINDOW_SECONDS` | 否 | 时间戳容差窗口，默认 300 秒 |
| `HANDOVER_CRM_STUB_MODE` | 否 | `ok`（默认）/`fail`，用于演练同步失败 |
| `HANDOVER_FIXTURE_DIR` | 否 | 读模型夹具目录，默认 `fixtures/` |
| `HANDOVER_MAX_PAGE_SIZE` | 否 | 列表页大小上限，默认 100 |
| `APP_ENV` | 否 | 取 `production` 时拒绝 `dev` 身份模式 |

`dev` 模式只信任 `X-Actor-Id` / `X-Actor-Role` / `X-Org-Id` / `X-Site-Ids`，
用于本地联调，且 `APP_ENV=production` 时直接拒绝启动；生产必须走 `gateway` 模式，
由网关用共享密钥对请求签名，本服务校验签名后才采信这四个身份头。

## 3.1 两种签名模式的关系

| 模式 | 谁签名 | 签名密钥变量 | 服务端行为 |
| --- | --- | --- | --- |
| `gateway`（默认） | 网关对**整个请求**签名 | `HANDOVER_GATEWAY_TOKEN` | 校验签名与时间戳，通过后才读 `X-Actor-*` 身份头 |
| 事件入口（服务到服务） | 事件投递方对**请求体**签名 | `HANDOVER_EVENT_SIGNING_SECRET` | 校验签名与时间戳，通过后才消费事件 |
| `dev` | 不签名 | — | 仅本地联调可用，production 环境拒绝启动 |

签名算法（两处相同）：`X-Signature = hex(hmac_sha256(secret, x_timestamp + "." + raw_body))`，
服务端用 `hmac.compare_digest` 做常量时间比较；`X-Timestamp` 是 Unix 秒，
与服务端时间相差超过 `HANDOVER_REPLAY_WINDOW_SECONDS`（默认 300 秒）即 401。
把时间戳一起签名是必要的：若签名只覆盖请求体，截获的请求可以靠刷新
`X-Timestamp` 无限重放。完全相同的一次投递（同一 event id、同一签名）再发一次
返回 409 `replayed_event`；换了时间戳重新签名的重投不是重放，由事件 id 幂等吸收，
返回 `duplicate_event:<原 outcome>`。

## 4. 迁移与启动

```bash
python -m alembic upgrade head
python -m uvicorn handover.main:app --host "$HANDOVER_HOST" --port "$HANDOVER_PORT"
```

`GET /healthz` 返回 `{"status": "ok"}`。

## 5. 事件入口

`POST /api/v1/events`，请求头 `X-Signature`（HMAC 签名）与 `X-Timestamp`（Unix 秒），请求体：

```json
{
  "id": "事件唯一 ID（UUID）",
  "type": "sales.contract_signed",
  "org_id": "组织 ID（UUID）",
  "occurred_at": "2026-12-01T02:30:00+00:00",
  "payload": {
    "contract_id": "..."
  }
}
```

事件体只承载 `contract_id`，`event_id` 与 `occurred_at` 在信封上。
`handover/service.py` 的 `_identifiers` 只按 `EVENT_ROUTING_FIELDS`（仅
`contract_id`）投影一次，payload 里的 `sales_rep_id` 没有读取分支，因此一律
忽略。交接单的 `lead_id`/`site_id`/`sales_rep_id` 只来自
`ContractSnapshot`（`handover/routing.py` 的 `routing_for_signed`），
`contract_id` 则由事件给出、用于取合同，四个标识再逐个过同 org 名录校验；
企业、联系人、合同摘要、到访、备注按 `contract_id`
查读模型，入驻必填项只来自 `POST /api/v1/handovers/{id}/intake` 的补充表单。
校验失败（未知或异租户）一律 403 `foreign_identifier`，且写库前就拒绝，不落
inbox 行；`contract_id` 在本组织查不到则为 404。认领时指定的会员经理同样过这道
校验。

签名示例（`secret` 取自 `HANDOVER_EVENT_SIGNING_SECRET`，`raw_body` 是实际发出的字节）：

```python
sent_at = int(time.time())
signature = hmac.new(secret.encode(), f"{sent_at}.".encode() + raw_body, hashlib.sha256).hexdigest()
headers = {"X-Signature": signature, "X-Timestamp": str(sent_at)}
```

`sales.contract_voided` 与 `sales.contract_cancelled` 走同一入口，`payload`
只需 `contract_id` 与可选 `reason`；其它事件类型返回 `ignored_event_type` 且不落库。

### 幂等

两层保证，任何一层命中都不会产生第二张交接单：

1. `sales_handover_events.event_id` 唯一，`INSERT ... ON CONFLICT DO NOTHING`
   命中即回放原结果（`duplicate_event:<原 outcome>`）；
2. `sales_handovers.contract_id` 唯一，同一合同换事件 ID 重投也只落一行
   （`duplicate_contract`）。

并发投递依赖数据库唯一约束收敛：实测 4 个并发请求只产生 1 行（见
`tests/test_ac1_idempotency.py`）。已作废的合同再收到签署事件不会复活，
`cancelled` 是终态。

## 6. 状态机

```
pending_claim --claim(member_manager，缺项为空)--> claimed（终态，唯一算“交接完成”）
pending_claim --return(reason)--> returned_for_info --补齐必填--> pending_claim
pending_claim/returned_for_info --cancel(sales_admin 或合同作废)--> cancelled（终态）
```

- 生成交接单不等于交接完成：`is_complete` 仅在 `status=claimed` 时为真；
- `claim` 要求 `member_manager` 角色、站点授权、`missing_fields` 为空；
- `returned_for_info` 只能由 `pending_claim` 进入，补齐后自动回到 `pending_claim`；
- 合同作废由事件触发，`cancel_reason` 前缀 `contract_voided`；人工取消前缀
  `manual_cancel`，两者都要求 `sales_admin`（作废事件由事件入口的签名请求驱动）。

## 7. 接口

| 方法 | 路径 | 角色 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/v1/events` | HMAC 签名 | 消费签署/作废事件（缺签名/超窗 401，重放 409） |
| GET | `/api/v1/handovers` | 三角色 | 按 `status`/`site_id` 过滤，招商顾问只看自己，会员经理只看授权站点 |
| GET | `/api/v1/handovers/{id}` | 三角色 | 详情（含 `package`、`missing_fields`） |
| POST | `/api/v1/handovers/{id}/claim` | member_manager | 认领并完成交接 |
| POST | `/api/v1/handovers/{id}/return` | member_manager | 退回补充信息 |
| POST | `/api/v1/handovers/{id}/intake` | sales_rep / sales_admin | 增量补充必填项 |
| POST | `/api/v1/handovers/{id}/cancel` | sales_admin | 人工取消 |
| POST | `/api/v1/handovers/{id}/crm-sync` | sales_admin / member_manager | 重试 CRM 同步 |
| GET | `/api/v1/handovers/{id}/contacts/{index}/phone` | 三角色 | 解密查看联系人手机号 |

错误统一为 `{"error": {"code", "message", "details"}}`；`401` 身份缺失或签名/时间戳
不合法、`403` 角色或站点不足、`404` 跨组织或不存在、`409` 状态机冲突、必填未齐
或重放、`422` 入参不合法。

## 8. 资料包与脱敏

资料包字段说明见 `docs/package-fields.md`。两条硬约束：

1. 合同摘要走**白名单**（编号、空间单元与工位、起止日期、付款周期、免租
   天数），且装配后的**键集合固定为 6 个**（5 个标量 + `spaces`）；多出任何
   一个键即抛 `PackageRedactionError`，所以不在禁词表里的同义词（如
   `concession_rate: 0.08`）也无法以数字形式混入；
2. 整包再过**键 + 值双层判定**：键名归一化（去大小写与分隔符）后与 11 个禁词
   做**整键相等**，不做子串包含，因此 `price_tier`、`discount_code` 不误伤；
   字符串值只匹配完整商业短语（`底价 42 万`、`discount rate 0.08`、`concession
   rate 8%` 等），所以「折扣俱乐部」能过、遗漏在键表外的同义键仍会被值层拦下。
   补充表单里的特殊约定同样过这道闸。

联系人手机号只以 `v1:` 前缀的 Fernet 密文进入资料包与数据库，读取明文需
走解密接口并具备对应角色与范围。

## 9. 测试

有两条路径，按需要选：

```bash
python scripts/offline_checks.py   # 只需 SQLAlchemy + cryptography；不需 PG/Alembic/psycopg/uvicorn
python -m pytest -q                # 全量：需要 PostgreSQL 16
```

**离线自检**（`scripts/offline_checks.py`）只需 `SQLAlchemy` 与 `cryptography`（均在 `requirements.txt`），**不需要** PostgreSQL / Alembic / psycopg / uvicorn / 网络，也不连任何数据库。它唯一读取的环境变量是 `HANDOVER_PHONE_KEY`：没有导出时本次运行用 `Fernet.generate_key()` 临时生成一次性密钥（只存在内存、不落盘、每次不同），应用本身没有默认密钥。

它用 `create_engine("sqlite://")` + `StaticPool` 从 ORM 元数据建表，再驱动
**同一份** service / assembly / intake / crypto 代码，覆盖幂等、重放、认领与作废、
脱敏口径、`missing_fields` 顺序与 `special_terms` 预填「无」、手机号密文与日志脱敏。
末行打印 `OFFLINE CHECKS OK (N checks)`，退出码 0。Alembic 迁移不受影响
（该脚本从 `Base.metadata` 建表，不走迁移）。

**全量测试**需要一个可丢弃的 PostgreSQL 16 库（会重建 `public` schema）：

```bash
docker compose up -d --wait          # 或用任何本机 PostgreSQL 16
export HANDOVER_TEST_DATABASE_URL="postgresql+psycopg://handover:handover_local_dev@DB_HOST:55432/handover_test"
pip install -r requirements-dev.txt
python -m pytest -q
```

预期 `106 passed`。`tests/conftest.py` 用子进程跑 `alembic upgrade head` 建表，
每个用例后 TRUNCATE 三张表，因此用例之间互不污染。

`scripts/smoke.py` 对已启动的进程做真实 HTTP 冒烟（创建、重投、认领、列表、
作废），只打印路径与状态码，可安全留存日志；它用 `SMOKE_SIGNING_SECRET` 复现同一套
HMAC 签名。

## 10. 数据说明

`fixtures/seed.json` 中企业、联系人、合同、到访与备注全部为虚构数据，手机号
为不可路由的示例号段；仓库不包含任何真实客户信息与密钥。
