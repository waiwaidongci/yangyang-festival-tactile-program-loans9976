# 流动触摸展的触察复制件的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`recommend-tactile-cargo` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-tactile-replicas` | `accepted` |
| 2 | `publish-tactile-inventory` | `version` |
| 3 | `record-replica-condition` | `event` |
| 4 | `recommend-tactile-cargo` | `status`、`version` |
| 5 | `open-tactile-loan` | `state`、`sequence` |
| 6 | `record-replica-condition` | `event` |
| 7 | `recheck-proposal` | `validity` |
| 8 | `review-tactile-loan` | HTTP 409 |
| 9 | `recommend-tactile-cargo` | `status` |
| 10 | `record-replica-condition` | `event` |
| 11 | `recommend-tactile-cargo` | `status` |
| 12 | `open-tactile-loan` | `state` |
| 13 | `review-tactile-loan` | `state`、`sequence` |
| 14 | `review-tactile-loan` | `state`、`sequence` |

## 目录更正复演（乙件工时 180→120 秒）

`fixtures/catalog-correction.json` 是 28 步的独立复演脚本，覆盖：旧工时把同窗口
一场两站判成无匹配、乙件被已批准未完结的 `hold-yi` 独占、提交
`correct-tactile-catalog` 生成带前后快照的 `revision=1`、同更正重试不新增版本、
只标记引用乙件的未完成批准（丁件在途与戊件待审不受影响、更早的已完成凭证原样
保留）、`resolve-catalog-correction` 选择 `release` 并通过 `readback-catalog-recovery`
回读到 `yi-copy+bing-grid` 恢复、随后重新推荐并批准新两站单。

```sh
python3 -m service --db state/correction-demo.sqlite3 demo \
  --scenario fixtures/catalog-correction.json
```

动作契约、hold 分支与 HTTP 样例见[目录更正说明](CATALOG_CORRECTION.md)。
