# 义齿返工次日取送路线召回接口与数据契约

取送路线索引与走廊召回 → 承接时窗 → 冻单覆盖 → 取送承诺单。同一查询固定读一个 SQLite 版本。配置表不变时，发布复用之前的模块版本；倒排只复制原有效切片并替换受影响的键。

## 业务请求

- `POST /api/promise-handoff` 接受 `query`、`scope`、`limit`、`facts` 及可选 `thread`。`query` 最长 480 个字符，结果量上限 20。样本业务字段为 `pickup_from`, `pickup_at`, `handoff_grade`, `max_courier_minutes`, `minimum_signed_stops`, `min_prep_minutes`。回执的 `context.trial` 写明本次用了两套路线排序中的哪一套（`arm`、`ordering`、`epoch`、`receipt`），`context.pickup_offer_receipt.trial` 同步写入。
- `POST /api/outcomes` 回填签收结果，接受 `receipt`（即取送承诺回执号）、可选的 `scope`、`routes`（路线标识到签收真假的映射）及重放时钟的 `at`。只有出现在该回执 `result` 里的路线才计入签收成败，其余在应答的 `ignored` 中列出。同一回执、同一路线重试上报不重复计数（`replayed`）；同一回执、同一路线改判返回 409 `feedback_conflict`；未知回执返回 `unknown_receipt`。应答的 `epoch` 为原曝光所属批次，换版后迟到的签收记录仍归原批次，当前分流不受影响。
- `POST /api/releases` 接受 `command`、`expected`、`reason`、按模块传递的 `operations`、`withdrawals` 或独立 `restore`。每项变更全量替换同键记录，`{"ref":"物料标识","delete":true}` 删除原记录。相同命令重试返回原回执；以同一标识提交不同内容返回 409。
- `GET /api/status` 返回已提交的版本号、当前模块摘要和最近 15 次发布。每条查询也记录版本、请求者和结果数量。有效期及窗口为 `[starts, ends)`，时间字段按 UTC 秒处理，样本用独立重放时钟。
- 结果信用度与候选筛选属于业务规则。主要文本通道以标题、别名和原文的命中权重结合当前可见集合的逆文档频率打分；另一条按业务字段独立召回。秩融合对每路第 r 位累加 `权重 / (常数 + r)`，同分按记录号。窗口、权限、禁用和版本条件仍能淘汰命中项。

## 发布表字段

| 模块表 | 职责 | 字段 |
|---|---|---|
| `handoff_terms` | 组合词条按业务域和有效期解析，再沿别名展开。 | `form`, `expansions`, `scope`, `priority` |
| `courier_routes` | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `label`, `group`, `field`, `keywords`, `location_code`, `quality`, `hub`, `pickup_starts`, `handoff_by`, `custody`, `route_duration`, `tray_positions`, `temperature_band`, `signed_stops`, `corridor_walk`, `vehicle_margin`, `route_drift`, `release_clock`, `pack_time`, `remaining_handoff`, `shuttle_wait`, `tamper_seals`, `lab_gates`, `turning_space`, `chain_grade`, `freezer_pending`, `handoff_agents`, `return_delay`, `lockdown_reach` |
| `laboratory_corridors` | 按取件点到加工所走廊的最短交接时间召回 | `origin`, `target`, `cost`, `cap` |
| `pickup_deadlines` | 校验截单后剩余时间能否覆盖保管交接 | `start_field`, `end_field`, `span`, `cutoff` |
| `route_custody` | 校验义齿返工包的交接标签与交接方资格 | `offers`, `requires`, `unknown` |
| `route_embargo` | 调度冻结优先于距离和预计时效 | `target`, `mode`, `why` |
| `pickup_offer` | 按交付门槛生成业务动作，附参考数据和诊断。 | `group_cap`, `min_score`, `trial_experiment`, `trial_candidate`, `trial_min_samples`, `trial_candidate_cap` |

### 路线排序试跑

`pickup_offer` 的试跑字段可选；缺省时用内置的 `route-ranking-v2`。两套排序由 `control`（`deadline-first`：先看交接完成时间）与 `candidate`（`evidence-first`：先看证据得分）组成。批次 `epoch` 取自 `pickup_offer` 配置自身的发布版本。

- 某取件点的新排序签收样本不足 `trial_min_samples` 时，继续给它新排序曝光，避免没有本地签收样本的取件点被全站签收率一直压住；每个取件点每批次的新排序出单回执上限为 `trial_candidate_cap`，超过后回到对照排序，避免放量太快挤掉已证实可靠的班次。
- 样本足够后，比较该取件点的签收率与全站对照排序的签收率（对照尚无所属样本时取其余排序的合并签收率）；只有严格更高才继续新排序，同分或更低回到对照排序。
- 没有 `pickup_from` 的请求无法按取件点归集签收，固定使用对照排序。
- 签收记录随曝光写入原批次；换版后的新批次只统计本批次样本。

## 异常与恢复

单行时间区间倒置、重复业务键、已删除记录重复删或同一作用域内规则重叠时，发布回执登记原因码，保留同批其他有效变更。
通过 `restore` 指向已提交版本，系统提交一个新的发布号。撤回登记及当前的权限或禁用表继续生效，可由发布者单独调整。
查询降级统一由相同业务路径输出。无匹配时 `result` 为空，`context.decision` 返回带 `no_action` 的结论。
