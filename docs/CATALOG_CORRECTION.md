# 目录更正：乙复制件安装工时 180 → 120 秒

来源目录中的复制件工时可能录错（乙复制件原录 `install_seconds=180`，复测实际为
`120`）。旧工时会把同一时段的一场两站组合判成无匹配，而乙件可能已被一笔未完成
批准独占。本服务在既有来源发布、计划与审批之上增加**目录更正入口**，所有动作同时
通过 CLI 子命令与 `POST /v1/actions/{action}` 暴露，共享同一个 SQLite 事务边界。

## 语义总览

1. 更正提交后生成一个单调递增的**目录更正版本** `revision`（响应中同时以
   `version`、`catalog_version` 给出），记录更正前/后的完整目录行 `before`/`after`，
   两个方向都可回看。
2. 已暂存的来源快照与线上发布版本**保持不可变**；生效目录 = 当前在线发布的行按
   版本顺序叠加全部更正补丁。推荐、重检、承运适配读取的都是叠加后的生效目录。
3. 更正提交时扫描全部未完成批准（`review`、`approved` 状态的 handoff）：只有其
   已保存选中方案的 `station_assignment`（或候选 claims）确实引用被更正复制件的
   批准才进入 `impacts.handoffs`，状态为 `awaiting_decision`。其他在途批准列入
   `impacts.unaffected_handoffs` 且继续有效；`completed`/`cancelled`/`declined`
   凭证列入 `terminal_handoffs`，其保存的方案证据与轨迹原样保留。
4. 每笔受影响批准由复核员通过 `resolve-catalog-correction` 二选一：
   - `hold`：批准留在原状态（`approved` 仍占用乙件与箱体的资源区间），写入一条
     同态 `hold` 轨迹和更正决定，等待复核；
   - `release`：按既有审批状态机执行 `cancel`，handoff 变为 `cancelled`，
     `work_claims` 行保留为审计但不再被 `occupied()` 计入，乙件与箱体释放，
     随后可用更正后的目录重新 `recommend-tactile-cargo` 并开新单。
5. `readback-catalog-recovery`（或决定动作里的 `readback_plan_id`）用当前生效
   目录与当前资源占用重算指定已存计划，返回 `status`、`recovered` 与
   `matched_option`，回读两站托运能否恢复。
6. **幂等**：同一 `correction_id` 且请求内容相同的重试直接返回原版本与原结果，
   不新增 `catalog_corrections` 版本、不重复写入影响/决定/轨迹；同一
   `correction_id` 携带不同内容返回 `409 correction_conflict`。业务幂等不依赖
   `Idempotency-Key`（本服务业务动作默认不登记传输回执）。

## 动作与输入

### `correct-tactile-catalog`（提交更正）

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `correction_id` | 是 | 更正稳定标识（1–40 字符 token），重试幂等键 |
| `replica` | 是 | 目录行 `id`，如 `yi-copy`（也接受 `replica_id`/`subject`） |
| `field` | 否 | 更正字段，默认 `install_seconds`；可更正 `install_seconds`、`length_cm`、`width_cm`、`kg`、`condition`，范围与来源行校验一致 |
| `old_value` | 否 | 原录值（如 `180`）；给出时必须等于当前生效值，否则 `409 correction_base_moved` |
| `new_value` | 是 | 实际值（如 `120`），整数且在字段范围内，且必须不同于当前值 |
| `actor` | 是 | 办理人操作标识 |
| `at` | 是 | 提交时间（UTC Unix 秒） |
| `reason` | 否 | 更正说明（≤200 字） |

响应关键字段：`revision`/`version`、`old_value`、`new_value`、`before`、`after`、
`affected`（受影响批准明细，含 `handoff`、`state`、`status`、`detail.assignment`）、
`affected_handoffs`、`impacts.unaffected_handoffs`、`impacts.terminal_handoffs`。

### 回看类

- `catalog-corrections`：`{"limit": 1..100}`（默认 25），按版本倒序返回更正列表，
  顶层带 `catalog_version`。
- `inspect-catalog-correction`：`{"correction_id": "..."}`，返回单条更正的完整
  before/after、影响清单与已做决定。
- `inspect-tactile-catalog`：`{}` 读当前生效目录；可选 `{"revision": N}` 回看第 N
  版更正后的目录，或 `{"correction_id": "..."}` 定位到该版本。

### `resolve-catalog-correction`（受影响批准的决定）

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `correction_id` | 是 | 已提交的更正标识 |
| `handoff` | 是 | 受影响批准标识（也接受 `handoff_id`） |
| `decision` | 是 | `hold`（继续占用等复核）或 `release`（释放并重排）；也接受 `keep`/`retain`/`cancel`/`free`/`reschedule` 等近义词，或 `{"hold": true}`/`{"release": true}` |
| `actor` | 是 | 决定人（复核员操作标识） |
| `at` | 是 | 决定时间，不得早于 handoff 当前 `touched_at` |
| `expected_sequence` | 否 | 乐观序列；缺省取当前序列。重试同一决定时由更正决定表幂等返回 |
| `note` | 否 | 轨迹备注；缺省生成带更正标识与选择的说明 |
| `readback_plan_id` / `plan_id` | 否 | 附带回读的已存计划（如旧的两站无匹配计划 `two-station-old`） |

非该更正影响清单内的 handoff 返回 `409 correction_not_affected`；已终结凭证返回
`409 correction_decision_unavailable`；同一更正对同一批准的不同决定返回
`409 correction_decision_conflict`。

### `readback-catalog-recovery`（回读恢复）

输入 `{"plan_id": "two-station-old", "correction_id": "yi-install-180-120",
"known_at": <Unix 秒>}`；`known_at` 缺省用计划保存时的 `known_at`。返回
`status`（`recommendations`/`no_match`）、`options`、`omissions`、
`recovered`（存在引用被更正复制件的可行组合）、`matched_option`、`booked`（当前
区间占用）。

## 复演：乙件两站托运恢复（释放路径）

仓库自带可校验的端到端脚本 `fixtures/catalog-correction.json`（28 步，含重试与
回读断言）：

```sh
python3 -m service --db state/correction-demo.sqlite3 demo \
  --scenario fixtures/catalog-correction.json
```

手工 CLI 关键步骤（时间戳与夹具一致）：

```sh
DB=state/correction.sqlite3
# 1. 暂存并发布旧目录：乙 install_seconds=180
python3 -m service --db "$DB" stage-tactile-replicas --input - <<'JSON'
{"feed":"catalog-feed","rows":[
  {"id":"yi-copy","types":["relief"],"length_cm":32,"width_cm":22,"kg":8,
   "install_seconds":180,"destinations":{"estuary":300},"condition":4,"crate":"crate-yi"},
  {"id":"bing-grid","types":["fiber"],"length_cm":32,"width_cm":22,"kg":8,
   "install_seconds":120,"destinations":{"estuary":300},"condition":4,"crate":"crate-bing"}]}
JSON
python3 -m service --db "$DB" publish-tactile-inventory --json \
  '{"feed":"catalog-feed","expected_version":0,"reason":"旧目录"}'
# 2. 乙件被一笔已批准未完结的单站托运独占（hold-yi，窗口 1796680600–1796708800）
#    ... recommend hold-yi-plan -> open-tactile-loan -> review-tactile-loan approve
# 3. 同窗口一场两站（cabinet/relief + textures/fiber，总工时预算 240，
#    open_at=1796681140）在旧值下 180+120=300 超限 -> no_match
# 4. 提交更正：生成 revision 1，before=180 / after=120，仅 hold-yi 受影响
python3 -m service --db "$DB" correct-tactile-catalog --json \
  '{"correction_id":"yi-install-180-120","replica":"yi-copy","field":"install_seconds",
    "old_value":180,"new_value":120,"actor":"catalog-admin","at":1796680100,
    "reason":"复测工时实为120秒"}'
# 5. 同一请求重试：仍返回 revision 1，不新增版本
# 6. 受影响批准选择释放，并回读旧两站计划
python3 -m service --db "$DB" resolve-catalog-correction --json \
  '{"correction_id":"yi-install-180-120","handoff":"hold-yi","decision":"release",
    "actor":"op-mira","at":1796680200,"expected_sequence":2,
    "note":"释放乙件后重新安排","readback_plan_id":"two-station-old"}'
#    -> handoff.state=cancelled；readback.status=recommendations；
#       readback.matched_option="yi-copy+bing-grid"
# 7. 用新 plan_id 重新推荐两站托运并开新单批准
```

保留路径把第 6 步改为 `"decision":"hold"`：`hold-yi` 保持 `approved`、序列 +1，
`inspect-claimed-slots` 仍能查到 `yi-copy` 与 `crate-yi` 的占用；此时回读两站计划
仍为 `no_match`，遗漏原因含 `yi-copy: replica_or_crate_committed`，即“继续占住
乙件等复核”的真实状态。之后仍可用普通 `review-tactile-loan` 的 `cancel` 释放。

HTTP 样例见 [`examples/catalog-correction.http`](../examples/catalog-correction.http)。
回归测试见 `tests/test_catalog_correction.py`（13 个用例，覆盖版本前后回看、
重试幂等、选择性失效、hold/release、回读恢复、已完成凭证不变、HTTP/CLI 入口、
版本链与通用复核动作的 hold/release 词汇）。
