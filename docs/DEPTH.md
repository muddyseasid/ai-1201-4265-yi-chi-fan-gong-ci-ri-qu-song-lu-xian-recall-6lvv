# 规则和回归索引

## 功能模块

| 模块 | 使用者动作 | 入口 | 核心文件 | 回归测试 |
|---|---|---|---|---|
| M1 handoff_terms | 组合词条按业务域和有效期解析，再沿别名展开。 | `handoff_terms.service` | `src/dentroute/handoff_terms/rewrite.py` `src/dentroute/handoff_terms/contracts.py` | `tests/test_handoff_terms.py` |
| M2 courier_routes | 维护倒排索引，并把业务域的独立召回与词语召回做秩融合。 | `courier_routes.service` | `src/dentroute/courier_routes/retrieval.py` `src/dentroute/courier_routes/contracts.py` | `tests/test_courier_routes.py` |
| M3 laboratory_corridors | 按取件点到加工所走廊的最短交接时间召回 | `laboratory_corridors.service` | `src/dentroute/laboratory_corridors/transitions.py` `src/dentroute/laboratory_corridors/contracts.py` | `tests/test_laboratory_corridors.py` |
| M4 pickup_deadlines | 校验截单后剩余时间能否覆盖保管交接 | `pickup_deadlines.service` | `src/dentroute/pickup_deadlines/decisions.py` `src/dentroute/pickup_deadlines/contracts.py` | `tests/test_pickup_deadlines.py` |
| M5 route_custody | 校验义齿返工包的交接标签与交接方资格 | `route_custody.service` | `src/dentroute/route_custody/decisions.py` `src/dentroute/route_custody/contracts.py` | `tests/test_route_custody.py` |
| M6 route_embargo | 调度冻结优先于距离和预计时效 | `route_embargo.service` | `src/dentroute/route_embargo/decisions.py` `src/dentroute/route_embargo/contracts.py` | `tests/test_route_embargo.py` |
| M7 pickup_offer | 按交付门槛生成业务动作，附参考数据和诊断。 | `pickup_offer.service` | `src/dentroute/pickup_offer/publication.py` `src/dentroute/pickup_offer/contracts.py` | `tests/test_pickup_offer.py` |
| M8 trial | 两套路线排序按取件点签收结果分流，并回填签收结果。 | `desk.feedback` | `src/dentroute/trial.py` `src/dentroute/journal.py` | `tests/test_trial_assignment.py` |

## 边界回归

| 编号 | 业务边界 | 处理位置 | 测试 |
|---|---|---|---|
| TRAP-73 | 回执写明本次用的路线排序。 | `src/dentroute/trial.py` `src/dentroute/pickup_offer/publication.py` | `tests/test_trial_assignment.py::TrialScenarios::test_receipt_states_which_ordering_ran` |
| TRAP-74 | 没有新排序签收样本的取件点按批次预算继续试跑，不被全站签收率饿死。 | `src/dentroute/trial.py` | `tests/test_trial_assignment.py::TestChoice::test_cold_pickup_keeps_candidate_within_budget` `tests/test_trial_assignment.py::TrialScenarios::test_new_pickup_is_not_starved_by_site_rate` |
| TRAP-75 | 每取件点每批次的放量有上限，超过后回到已证实排序。 | `src/dentroute/journal.py` `src/dentroute/trial.py` | `tests/test_trial_assignment.py::TrialScenarios::test_candidate_ramp_is_capped_per_pickup` |
| TRAP-76 | 签收率不高于全站对照时回到对照排序。 | `src/dentroute/trial.py` | `tests/test_trial_assignment.py::TestChoice::test_candidate_beats_site_rate_keeps_running` `::test_tie_keeps_the_proven_ordering` |
| TRAP-77 | 不在承诺回执里的路线不计入签收成败。 | `src/dentroute/journal.py` `src/dentroute/desk.py` | `tests/test_trial_assignment.py::TrialScenarios::test_routes_not_on_the_receipt_do_not_count` `::test_unknown_receipt_is_rejected` |
| TRAP-78 | 同一回执、同一路线重试上报不重复计数；改判返回冲突。 | `src/dentroute/journal.py` | `tests/test_trial_assignment.py::TrialScenarios::test_signature_replay_is_not_counted_twice` `::test_conflicting_signature_for_same_receipt_is_rejected` |
| TRAP-79 | 换版后迟到的签收记录归原批次，当前分流不受影响。 | `src/dentroute/journal.py` `src/dentroute/desk.py` | `tests/test_trial_assignment.py::TrialScenarios::test_late_signature_stays_in_original_batch` |
| TRAP-54 | 更新词条后下一次检索使用新展开。 | `src/dentroute/handoff_terms/rewrite.py` | `tests/test_handoff_terms.py::TestBusinessRules::test_replacement_drops_previous_expansion` |
| TRAP-50 | 两个召回通道用名次合并，重复候选未重复占位。 | `src/dentroute/courier_routes/retrieval.py` | `tests/test_courier_routes.py::TestBusinessRules::test_reciprocal_ranking` |
| TRAP-42 | 未来版本及撤回记录被排除。 | `src/dentroute/courier_routes/retrieval.py` | `tests/test_courier_routes.py::TestBusinessRules::test_visibility_clock` |
| TRAP-43 | 没有可交付候选时给出空动作和原因。 | `src/dentroute/pickup_offer/publication.py` | `tests/test_pickup_offer.py::TestBusinessRules::test_empty_decision` |
| TRAP-53 | 同条业务记录重放时其他写请求不会改写结果；重排在预期版本中确定。 | `src/dentroute/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_request_does_not_inherit_previous_candidates` |
| TRAP-26 | 两个调用方不能用同一旧版本各自推进发布。 | `src/dentroute/desk.py` | `tests/test_release_lifecycle.py::TestReleaseLifecycle::test_stale_revision_does_not_publish` |
| TRAP-14 | 同一批内重复业务键被一并隔离。 | `src/dentroute/handoff_terms/service.py` | `tests/test_handoff_terms.py::TestBusinessRules::test_reject_duplicate_references` |
| TRAP-20 | 存在环时只保留已经确定的最短合法路径。 | `src/dentroute/laboratory_corridors/transitions.py` | `tests/test_laboratory_corridors.py::TestBusinessRules::test_transfer_cycle` |
| TRAP-23 | 档期结束端点不能排入新任务。 | `src/dentroute/pickup_deadlines/decisions.py` | `tests/test_pickup_deadlines.py::TestBusinessRules::test_exclusive_end` |
