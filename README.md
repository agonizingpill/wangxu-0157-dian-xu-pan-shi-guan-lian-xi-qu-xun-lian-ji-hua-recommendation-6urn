# 垫序 · 攀石馆练习区训练计划推荐

攀石馆教练用开放练习区和已完成动作生成训练候选表。习练者登记自己希望复习的难度窗与动作类型，教练记录每次完成；研究计划不替代场馆的现场检查。

## 启动

```sh
python3 -m app demo
python3 -m unittest -q
docker compose up --build --wait
```

API 默认监听 `127.0.0.1:19916`。本地 CLI 操作通过 `python3 -m app commands --role operator` 查看。
服务端使用 Python 3.11.2 标准库。SQLite 持久化、HTTP 调用、权限及备份流程见 [运行文档](docs/operating.md)。
演示账号及登录方式见 [角色说明](docs/roles.md)。

## 业务记录

- **练习区开放登记**。区位名唯一，临时关闭即从在线练习区域移除。写入 `open-zone`，查询 `list-zones`，操作 `set-zone-status`, `active-zones`。
- **动作练习路线**。路线由区位颜色识别，关闭区与拆除路线不进入搜索。写入 `set-route`，查询 `list-routes`，操作 `current-routes`, `remove-route`。
- **训练者难度目标**。难度目标可调整，超过目标窗的路线不参与候选。写入 `enroll`，查询 `list-members`，操作 `revise-goals`, `matches-goals`。
- **练习完成回执**。以训练者路线日期去重，只读取过去七日已完成动作。写入 `log-practice`，查询 `list-practice`，操作 `recent-completed`。
- **练习轮换计划**。按近期完成动作计数逐次重排，支持偏好优先或动作覆盖优先。写入 `request-plan`，查询 `list-session`，操作 `recommend-practice`。

## CLI 示例

```sh
python3 -m app seed
python3 -m app call recommend-practice --role viewer --body '{"record_id": "s1"}'
python3 -m app call set-zone-status --role admin --body '{"record_id": "z1", "expected": 1, "status": "closed"}'
python3 -m app call recommend-practice --role viewer --body '{"record_id": "s1"}'
```

示例记录和验证命令在 `fixtures/`、`tests/`。授权边界和动作返回的记录版次均可从 HTTP 响应核查。

## 双人互教配对

`domain/classroom.py` 固化题面的 20 人课例：1 个开放互教墙、4 条三级颜色线、蓝/绿/橙/白各 5 名学员、每人昨日一条登顶回执和一条未完成尝试，以及当天每人一条 `limit_count=1` 的个人计划。

```sh
python3 -m app classroom-demo
python3 -m unittest -q tests.test_pairing
```

配对命令：

- `recommend-pairs`：只读取当前计划、目标窗、开放路线和回执，返回确定性的 10 对建议，不写库。
- `confirm-pairing`：按 `record_id`（课次 ID）幂等开课确认；两位教练并发提交同一课次时，SQLite 写事务和课次唯一约束保证只生成同一组 10 对。
- `get-pairing` / `list-pairings`：按课次回查每对成员、互教路线、需求类型和失效状态。
- `revise-goals` 把学员改为只练四级后，若其配对学习线仍是三级，`domain.pairing.dissolve_goal_incompatible_pairs` 会把该对标记为 `dissolved`；原课次确认重试不会重建该对，也不会把两人重新配回，其余九对保持 `active`。
- 已有 `recommend-practice` 在学员当天存在有效配对时，优先返回搭档要教的那条路线，并附带 `pair_teaching`；配对失效后自动回到普通候选算法。

默认 `balanced` 策略输出 6 个“今天想学”、8 个“继续昨日难点”和 6 个有效轮换交换；`policy=difficulty-first` 会给出蓝↔橙、绿↔白各 5 对的全难点方案，`wanted-first` 则沿今日动作循环生成 10 个想学名额。五场首次配对的端到端中位数断言在 `tests/test_pairing.py` 中限制为 40 毫秒。
