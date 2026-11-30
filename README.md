# 多租户调用配额仲裁台

对嵌套租户树上的计量型调用预留、受保护借额和退款进行离线仲裁。请求消费整数单位，单位可代表合成索引操作数。配额的时期与占用归属由 SQLite 保持。输入中的租户、用量和计量源都是虚构记录。

## 运行

从仓库根目录用 Python 3.11+ 标准库运行。初次打开 SQLite 文件时初始化。

```sh
python -B -m tenantquota --db quota.sqlite demo
python -B -m tenantquota --db quota.sqlite snapshot
python -B -m tenantquota --db quota.sqlite audit
python -B -m unittest discover -s tests -v
```

演示预留 15 单位，在 region 与 app 两层分别向同级借 4 与 9。新账期开始后旧持有量继续占用新账的周转空间。先缺一方计量，再遇到超额读数，修正为 7 单位后按原出资向量退款。旧池记 7，新池释放周转约束，随后接纳 6 单位请求。

## 三个独立入口

| 命令组 | 操作 | 持久状态 |
| --- | --- | --- |
| `grant` | `scope` 定义层级，`epoch` / `grant` 暂存版次及授权，`activate` 发布，`entitlement` 显示继承链 | `scopes`、`epochs`、`grants`、`carry` |
| `reserve` | `pledge` / `revoke` 管理同级借款约定，`reserve` 逐层预留，`balance` 读余额 | `pledges`、`holds`、`hold_meters`、`charges` |
| `settle` | `reading` 落定可修订计量证据，`expire` 转入复核，`finalize` 核定退款 | `meter_readings`、`reconciliations`、`charges`、`carry` |

每组对应 `fixtures/<group>-normal.jsonl` 和 `-failure.jsonl`。每条示例用新库。`grant` 可以独立启动，`reserve` 使用正常授权夹具作为前置。`settle` 还需要正常预留夹具。

```sh
python -B -m tenantquota --db sample.sqlite grant fixtures/grant-normal.jsonl
python -B -m tenantquota --db sample.sqlite reserve fixtures/reserve-normal.jsonl
python -B -m tenantquota --db sample.sqlite settle fixtures/settle-failure.jsonl
```

## 裁决与边界

- 拓扑首次启用后冻结。缺省层节点继承最近的显式上限，独立保护量和可借上限默认为零。每个显式子上限不得超过父上限，兄弟保护量之和必须能被父上限覆盖。请求由叶调用，每层都须为相同单位全额记账。
- 每层可用自有量扣除已占用与需为下一层兄弟保留的未履约保护。借额仅可由约定有效的同父兄弟出资，每个出资方剩余量扣除自身保护。每单位分给下一笔累计敞口除以权重最小的出资人，平手按出资人 ID。任何层筹资不足时整笔拒绝。作废借约只影响后续借用。
- 新账期生效后，新持有单只能以当前期提交。所有未结算单按原出资向量占用后继期的同名账户，直至结算。换期不搬迁历史已消费额。账期内读数由预留绑定的所有计量源共同提交，晚到的证据须保留有效发生时刻。过期进入复核，缺少读数或超额仍保留占用。
- 结算每层先消费自有量，借额部分按原出资比例和整数尾数分配，余额退回原期原账户。后继期的未决占用全部解除，已核定用量仍归原期。重复结算返回原核定数量。无分期结算，封存后不接收原单新读数。

## 证据

输入为 UTF-8 JSONL，命令对象字段为 `id`、`op`、`data`。相同 ID 要求字节完全一致。拒绝回执及原始输入与业务状态同事务提交。格式错误终止该文件，本次已成功前缀保留。

`audit` 在临时新库重跑全部原始记录并逐项比较回执及业务表。用 `export quota.hex` 与 `--db reproduced.sqlite restore quota.hex` 可复算到另一个空库。单一整数资源、每笔最多 10,000 单位、最多 32 个计量源。运行时没有调度队列或真实网关。


## Activity eligibility

The independently operated fixed-population activity sampling and single-collector admission gate are documented in docs/activity-sampling.md. Legacy ungated tenants still use the original quota contract.
