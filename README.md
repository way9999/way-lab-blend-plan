# Blend Plan

多张订单共用同一批库存时，先满足宽松订单可能耗尽严规格订单需要的原料。Blend Plan 同时规划所有订单，给出各批投料量、采购量、剩余库存、损耗和总成本。也可以按原顺序逐单求解，比较两种安排。

## 状态

可用 · 本地命令行 · MIT。模型适用于可拆分的批次、固定收率和可信的保留物成分区间。结果用于离线计划，未做现场工艺验证或产品认证。

## 运行

在本目录用 [uv](https://docs.astral.sh/uv/) 安装锁定依赖。求解和自检均可离线运行。

```sh
uv sync --frozen --python 3.11
uv run --frozen python project.py demo.json --compare
uv run --frozen python selfcheck.py
```

`demo.json` 中两张合成订单各需 100 kg。联合规划把 100 kg 低杂质料留给严规格订单，普通订单用 125 kg 常规料，收率 80%，损耗 25 kg。逐单规划先把低杂质料分给普通订单，随后需采购 100 kg。两者总成本分别为 350 和 700 个货币单位。把严规格订单排在前面，两者均为 350。数据只说明这组库存与订单的差异。

## 输入

传入 UTF-8 JSON 文件，结构见 [demo.json](demo.json)。也可以传入一个目录，放入下面两张 UTF-8 表并运行 `uv run --frozen python project.py <目录> --compare`。

`lots.csv` 给出每批原料的投料上限。`stock` 表示库存，`purchase` 表示可购买的额度。成本按投入的每公斤原料计，收率为成品质量与投料质量之比。

```csv
id,kind,limit_kg,cost_per_kg,yield,A_min,A_max
low,stock,100,1,1,0.001,0.002
regular,stock,125,2,0.8,0.008,0.010
supply,purchase,100,6,1,0.001,0.002
```

`orders.csv` 给出成品需求和允许的成分范围。

```csv
id,demand_kg,A_min,A_max
standard,100,0,0.010
strict,100,0,0.002
```

每张表内的 `id` 必须唯一。成分以质量分数表示，`0.01` 表示 1%。可添加成对的 `B_min,B_max` 等列。每单至少指定一种成分，未约束的成分可在订单表中同时留空。每个批次必须提供所有订单涉及的成分区间。JSON 中批次用 `assay`，订单用 `spec`，各成分均写为 `[下限, 上限]`。

## 结果

标准输出为 JSON。默认输出联合方案，`--compare` 同时输出 `joint`、`sequential` 和两者的成本差 `cost_difference`（逐单减联合）。逐单的 `optimal` 仅表示每一步在当时的剩余库存上最优。任一方案不可行时差额为 `null`。

- `orders` 给出各单投料、交付质量和最坏情况下的成分区间。`lots` 给出用量和剩余额度，采购批次的余额表示尚可购买的量。
- `infeasible` 时，联合计划给出保留成分限制时最少缺少的成品质量 `shortfall_kg`。逐单计划只报告第一张失败订单及其缺口。
- 退出码 `0` 表示联合方案可行且求解器报告最优，`2` 表示输入错误，`3` 表示联合约束不可行，`4` 表示求解或复算出错。

详见[计算方法和适用条件](docs/design.md)及[验收条件](contract.json)。