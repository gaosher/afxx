# 精度取证与布局专项分析

按需使用张量比较、布局分析或 wrapper 探针，不要求所有精度问题都执行布局分析。

## 张量比较

张量文件可用 [tensor_compare.py](../scripts/tensor_compare.py) 生成诊断报告：`python tensor_compare.py --actual actual.pt --expected expected.pt --atol <绝对容差> --rtol <相对容差>`。输入为 `torch.save` 保存的单个 Tensor；输出比较条件、超差数量及比例、最大有限值绝对误差、NaN/Inf 数量及默认最多 32 个代表超差坐标。浮点/复数使用 `torch.isclose`，整数精确比较；NaN 默认不相等，仅按原比较规则需要时加 `--equal-nan`。这些统计不替代平台验收。

可传 `--error-pattern all|scattered` 和 `--error-ratio '100%'`（也支持 `'<=0.1%'`、`'<100%'` 或 0–1 数值）提供同一输出的平台描述。脚本核对实际分布，差异写入 `sampling.hint_discrepancies`；以实际结果采样：少量超差全部保留，其余分散取点，优先保留最大有限误差和各类非有限值的代表点；离散样本补充逻辑展平顺序中的前后邻点。`--max-examples` 设置上限（1–1024），每个离散样本最多附带两个邻点，`truncated` 表示是否省略超差点。代表点不保证覆盖全部错误模式。

## 布局专项分析

当误差大面积出现、连续或有周期，或者多个失败输出共享张量时，可用索引映射排查布局问题。

1. **沿依赖找共同上游。** 用 case spec 或编译后的 FX 图把失败输出映射到生产节点。多个输出有分支时，先找最近的共同上游。结合本次执行的 Inductor IR、ASCIR 和生成 wrapper，追踪该张量在 fallback 算子返回、`reinterpret_tensor`、buffer 复用、内核入参和输出之间的交接。区分编译期推导的 layout 和运行时实际 stride。
2. **预测错位位置。** 从证据提出具体的轴交换、stride、storage offset、广播或分块假设。按 shape 计算逻辑坐标对应的实际与预期存储位置，必要时比较广播后对应的源坐标。有逐元素数据时核对错位集合和少量区分度高的坐标。只有汇总指标时，比较匹配数、连续区间或周期，并尽量用另一个 shape 交叉检查。相同存储位置只提供预期匹配的线索，重复值、容差和后续算子都可能改变最终通过数。
3. **抓交接前后两个张量。** 在同一输入下比较变换前后的逻辑值，同时记录 `shape`、`stride()`、`storage_offset()` 和复用关系。优先选两种映射对应不同元素的坐标。遇到原地复用，在内核启动前取快照。检查观测手段是否改了融合内核或布局；检查发生在强制重解释之后时，其通过结果只覆盖重解释后的元数据。前值与参考一致、后值偏离才能确认该边界首次引入偏差。若前值已偏离，继续向上游追；若两侧均对齐，检查内核输出及后续消费者。
4. **交付证据到达的边界。** 记录最后一个已对齐的张量、首个已观测偏离的张量，以及二者之间尚未观察的步骤。现有 dump 缺少中间值时，标记最可疑的交接点和能证伪它的一次观测。对于轻微舍入、累加或非有限值问题，仍可做边界对照，按对应的 dtype、累加或异常值证据判断。

## 补采中间张量

当 dump 缺少所需的计算图中间张量时，在原执行环境用 [probe_wrapper.py](../scripts/probe_wrapper.py) 运行已确认来源的 `output_code.py`，补采 wrapper 中可访问的算子或融合内核输入、输出；内核内部的中间值需另行插桩获取。脚本只修改内存副本，保留原调用顺序和 buffer 复用。适用于提供 `call(list(args))` 的 wrapper，每个观测点须为唯一的单行语句且只执行一次；采样同步可能改变时序。准备两个小文件：

- `setup.py` 提供 `prepare()`，返回 `(call_args, original_outputs, references)`。参数来自同一次复跑保存的输入，`original_outputs` 是对应 attempt 的原融合输出张量列表，`references` 是可选的中间参考张量字典（无参考时传 `{}`）。设备放置和输入布局应与原执行一致。
- `probes.json` 是观测点数组。每项写 `name`、`tensor`、`anchor`（wrapper 中单行原语句）、`position`（`before` 或 `after`）和 `coords`（逻辑坐标列表）。需要全量误差统计时再加 `reference` 指向参考字典中的键；可选 `error_pattern`、`error_ratio` 只填写该张量对应的描述，不将最终输出的形态套到所有中间张量。脚本在每个点立即取指定坐标，按逻辑坐标分块比较参考，不保留整份快照。原地写入前的值用内核调用前的探针采集。

```bash
python probe_wrapper.py --wrapper output_code.py --setup setup.py --probes probes.json
```

输出 JSON 分开记录 `observation_complete`（观测点是否齐全）、`output_reproduction.matched`（是否复现原输出）和 `reference_comparisons.matched`（中间参考是否一致，无参考时为 null）。各观测点包含位置、布局、采样值及可选比较报告，共用上述张量比较模块。

`--atol`、`--rtol` 和 `--equal-nan` 仅用于参考比较；原输出复现始终按精确值比较，并将对应位置的 NaN 视为一致。缺少观测点或原输出变化时非零退出；参考不一致仍可正常退出，因为它可能正是定位证据。退出成功不代表精度通过。
