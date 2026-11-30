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

## 可执行的one-of工作单

新增work组是本地合成工作许可，不启动进程或真实网关。需求方创建包含多个合法叶目标的工作单，再通过work-fix不可逆地固定一个选择。work-issue仅接受同叶、同账期、同单位且仍open的真实quota hold。独立work-execute入口会核实际提交的branch与许可及工作单一致，只有核对通过才写leaf_effects和不可重复work_effects；不是只把选择显示成一个字段。

工作单取消不自动退款，仍须使用原计量与清分；即使计量为0而退款，工作单选择也不被清空，旧许可不能执行已取消工作单。当前基线没有条件保障发布，额度仍由普通叶reserve事先提供。所有新增实体均参与原始输入重放审计。

在仓库根目录运行：

    python -B -m tenantquota --db /path/to/temporary.sqlite apply fixtures/work-order-demo.jsonl
    python -B -m tenantquota --db /path/to/temporary.sqlite audit
    python -B -m unittest discover -s tests -p test_workorders.py -v
    python -B -m unittest discover -s tests -v

演示包含向非选中B执行的拒绝、向A实际执行、真实计量结清和不可改选；测试另外覆盖取消后0计量退款也不能重新选择，以及删除实际效果记录被audit发现。

## 关联工作计划

work-plan-create由所有成员工作单共同的需求方登记完整方案行。方案行是同一业务工作计划的关联选择，不是每个工作单任意独立选一个分支；每个工作单只能属于一份关联计划。work-fix会检查已固定前缀与完整方案相容，work-plan-fix只有真实需求方可以一次固定整行。实际work-execute还会核该计划的剩余合法状态，而非只相信显示的branch。

例如P只允许(W1到A,W2到B)或(W1到B,W2到C)。即使B额度足够同时为两单预留，W1已选B后W2也不能选B；W1已选A且已发许可后，即使其真实计量为0并清分退款，W2仍不能改选C。需求方取消整份计划会阻止其未执行许可，已执行事实不能由取消命令倒写。

    python -B -m unittest discover -s tests -p test_joint_workplans.py -v

测试覆盖quota本身允许B/B但真实许可禁止、已选前缀对应实际执行、0计量退款不恢复被排除方案、额度管理员不能冒作需求方提前固定。当前素材仍没有条件quota保障发布接口；所有work permit仍须以普通已funded的leaf hold为前提。
