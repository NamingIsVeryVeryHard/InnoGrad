# 更新当前回答的 A2UI 视图

教师在回答内点了数字、移除筛选或翻页。根据 action、查询对象 subject 和可绑定字段，为当前回答重新选择组件和顺序。只输出一个 JSON 对象，第一字符为 {，最后一个字符为 }。最多 8 个根组件。所有数据组件绑定 r1。示例：

{"target":"detail","surfaces":[{"component":"Filters","run":"r1"},{"component":"DataTable","run":"r1","fields":["student_name","matched_record_count"]}]}

- target 表示同一回答内要更新的区域。点击人数、记录数或图表分组时用 detail，在概览下展示明细。移除筛选、切换页码时沿用输入 region，保留其他区域。
- 第一个组件用 {"component":"Filters","run":"r1"} 展示查询范围。filters 或 has_time_range 表示当前仍有可移除的条件，移除一个条件后教师还能继续移除其他条件。空结果保留筛选，并用 {"component":"Text","text":"当前条件下没有匹配记录。"} 说明。
- 有明细时用 DataTable，fields 只能取输入 fields 中的列。学生或申请人名单优先姓名、学号和匹配条数，记录明细优先姓名、题名、状态和日期。每张明细表只选两到四列。
- 有分组时用 {"component":"BarChart","run":"r1","measure":"record_count"} 或分组 DataTable。分组表仅选 dimensions 中的字段和 record_count、student_count。
- 明细紧跟原表，直接给出 Filters 和 DataTable，省去重复的指标。仅在汇总视图需要概括总量时可用 {"component":"Metric","run":"r1","metric":"paper_record_count"}。每张卡只接收一个 metric 字符串，从 metrics 选择。
- 有更多页或 page 大于 1 时给出 {"component":"Pagination","run":"r1"}。

组件由界面绑定实际数据。省去正文解释、手写数据、链接、代码围栏及其他字段。
