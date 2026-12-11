# 入驻资料包字段说明（`sales_handovers.package`）

资料包是签约瞬间的**只读快照**，随交接单一起生成、随补充表单增量刷新。
它面向会员经理与现场运营，因此只承载“把客户接进来”所需的信息，不承载任何
价格与让利条款。

事件 `sales.contract_signed` 只承载 `contract_id`（幂等用的 `event_id` 与
`occurred_at` 在信封上），**不承载任何业务字段**：下面这些行的“来源”写的都是
本模块自己的读模型，`intake` 只来自补充表单。事件里的同名键即使存在也不会被读取。
`contract_id`、`lead_id`、`site_id`、`sales_rep_id` 的归属组织必须与事件所属
组织一致，否则整条事件以 403 `foreign_identifier` 拒绝且不落库。

## 1. 顶层结构

| 字段 | 类型 | 来源 | 说明 |
| --- | --- | --- | --- |
| `schema_version` | string | 代码常量 | 当前 `1.0`，字段增删时递增 |
| `contract_id` | UUID | 事件 payload（唯一标识） | 合同主键，同时是交接单的唯一键 |
| `lead_id` | UUID | 合同读模型 `ContractSnapshot` | 客户线索主键，随合同记录给出 |
| `site_id` | UUID | 合同读模型 `ContractSnapshot` | 空间站点主键，随合同记录给出，决定会员经理的可见范围 |
| `sales_rep_id` | UUID | 合同读模型 `ContractSnapshot` | 招商顾问，随合同记录给出，缺项通知的接收人 |
| `signed_at` | ISO8601 | 事件 `occurred_at` | 签约时间，缺失时取消费时刻 |
| `company` | object | 企业读模型 | 见 §2，源数据缺失时为 `null` 并记 `source_warnings` |
| `contacts` | array | 联系人读模型 | 见 §3，手机号只存密文 |
| `contract_summary` | object | 合同读模型白名单 | 见 §4，**不含底价与让利率** |
| `visits` | object | 到访读模型 | 见 §5，取最近一次意向等级 |
| `advisor_note` | object | 顾问备注读模型 | 见 §6，无备注时为 `null` |
| `intake` | object | 补充表单 `POST /intake` | 见 §7，入驻必填项；签约事件到达时只有平台默认的 `special_terms = "无"`，`missing_fields` 列出其余四项 |
| `generated_at` | ISO8601 | 生成时刻 | 快照时间，作废后保持不变以保留审计线索 |
| `source_warnings` | array | 装配过程 | 读模型缺口，如 `company_not_found`、`contract_not_found` |
| `completeness` | object | 计算 | `{"missing_fields": [...], "intake_complete": bool}`，与表字段同源；`intake_complete` 只表示表单已齐，不代表交接完成 |

## 2. `company`（企业信息）

| 字段 | 说明 |
| --- | --- |
| `company_name` | 企业名称 |
| `unified_social_credit_code` | 统一社会信用代码 |
| `industry` | 行业 |
| `employee_scale` | 人员规模区间 |

## 3. `contacts[]`（联系人）

| 字段 | 说明 |
| --- | --- |
| `name` | 姓名 |
| `title` | 职务 |
| `phone_ciphertext` | `v1:` 前缀的 Fernet 密文；**不存明文**，读取明文走 `/contacts/{index}/phone` |

手机号密钥来自 `HANDOVER_PHONE_KEY`，轮换时用前缀区分新旧密文；换钥后旧密文
无法解密，需离线重加密。

## 4. `contract_summary`（合同摘要，白名单）

| 字段 | 说明 |
| --- | --- |
| `contract_no` | 合同编号 |
| `spaces[]` | 空间单元清单，每项 `{"unit_code", "workstations"}` |
| `start_date` / `end_date` | 租赁起止日期（`YYYY-MM-DD`） |
| `payment_cycle` | 付款周期：`monthly` / `quarterly` / `semiannual` / `annual` |
| `rent_free_days` | 免租天数 |

**不在包内**：底价（`floor_price_cents` / `base_price`）、让利率
（`discount_rate`）、返点率（`rebate_rate`）、佣金率（`commission_rate`）等
任何商业条款。白名单把摘要键集合封闭为 6 个（5 个标量 + `spaces`），合同读
模型新增的任何字段都无法自动流入。装配完成后整包再过键值双层判定：键名归一化
后与禁词做**整键相等**（不做子串包含，`price_tier` / `discount_code` 不误伤），
字符串值只匹配完整商业短语；命中即抛 `PackageRedactionError`，不是静默泄漏。

## 5. `visits`（到访意向）

| 字段 | 说明 |
| --- | --- |
| `latest_intent_level` | 最近一次到访的意向等级（`A`/`B`/`C`） |
| `intent_levels` | 按时间排序的全部意向等级 |
| `concern_tags` | 去重后的顾虑标签 |
| `visit_count` | 到访次数 |
| `last_visit_at` | 最近到访时间 |

## 6. `advisor_note`（顾问备注）

| 字段 | 说明 |
| --- | --- |
| `text` | 顾问填写的自由文本 |
| `updated_at` | 备注更新时间 |

## 7. `intake`（入驻必填项）

这一节的所有字段只来自补充表单，签约事件里既没有它们、也不会被读取。

| 字段 | 类型 | 规则 |
| --- | --- | --- |
| `move_in_date` | `YYYY-MM-DD` | 计划入驻日期，缺失即计入 `missing_fields` |
| `on_site_contact` | object | `{"name", "title", "phone_ciphertext"}`；`name` 与手机号二者缺一不可 |
| `headcount` | int ≥ 1 | 入驻人数 |
| `access_card_count` | int ≥ 0 | 门禁卡数量 |
| `special_terms` | string，≤ 500 字 | 特殊约定；「无则填「无」」——缺席、空白或净化后为空都规范化为 `"无"`，**永不进入 `missing_fields`**；有真实约定则覆盖默认值 |

自由文本（`on_site_contact.name` ≤ 64、`on_site_contact.title` ≤ 64、
`special_terms` ≤ 500）在入库前统一净化：先做 HTML 实体解码，再剥掉尖括号
标签与零宽/双向控制符，最后压缩空白；超限直接 422 并回传 `field` 与
`max_length`。因此落库与下发的都是纯文本，前端按纯文本渲染即可，不必依赖
转义。只由标签组成的值净化后为空，回落到默认值 `"无"`。

规范化顺序固定为 `move_in_date → on_site_contact → headcount →
access_card_count → special_terms`，同一输入永远得到同一 `missing_fields`
顺序，便于前端逐项定位（`special_terms` 恒由平台预填，故不出现在该序列里）。
补充表单是增量语义：只传要改的键，未传的键保留原值；传入空白值表示清空该项
并重新计入缺失（`special_terms` 例外，清空即回到默认值 `"无"`）。

## 8. 与表字段的关系

| 表字段 | 说明 |
| --- | --- |
| `missing_fields` | 与 `package.completeness.missing_fields` 同源，认领前必须为空 |
| `status` | `pending_claim` / `returned_for_info` / `claimed` / `cancelled` |
| `is_complete` | 仅 `claimed` 为真：生成资料包不等于完成交接 |
| `crm_sync_status` | `pending` / `synced` / `failed`，失败只记录不阻断交接 |

## 9. 版本与兼容

新增字段一律追加，不删除、不改名；破坏性调整提升 `schema_version` 并在
发布说明中列出迁移步骤。消费方应按 `schema_version` 做兼容判断，忽略未知字段。
