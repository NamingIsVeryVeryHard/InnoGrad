import json
from typing import get_args

from pydantic import ValidationError
from pydantic_core import from_json

from .contract import (
    AgentAnswer, AnswerNode, ChartNode, FactBlock, LayoutNode, MetricCard, MetricNode,
    ResultEnvelope, ResultNode, TableNode, TextBlock, TextNode, UIBlock,
)


_ANSWER_TYPES = {
    tag: model
    for model in (TextBlock, FactBlock, UIBlock, LayoutNode, TextNode, MetricNode, ChartNode, TableNode, ResultNode)
    for tag in get_args((model.model_fields.get("type") or model.model_fields["component"]).annotation)
}
_ANSWER_FIELDS = set(AgentAnswer.model_fields).union(*(model.model_fields for model in _ANSWER_TYPES.values()))


def _answer_error(error: ValidationError) -> str:
    issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
    path = "answer"
    model = AgentAnswer
    for index, part in enumerate(issue["loc"]):
        if isinstance(part, int):
            path += f"[{part}]"
        elif part in _ANSWER_TYPES and index and isinstance(issue["loc"][index - 1], int):
            model = _ANSWER_TYPES[part]
            path += f"({part})"
        elif part in _ANSWER_FIELDS:
            path += f".{part}"
        else:
            path += ".<unknown>"
    if issue["type"] in {"union_tag_invalid", "union_tag_not_found"}:
        return f"{path} 类型无效。blocks 只允许 Text、Fact、Inference 或 UI，UI 的 node 需要有效的 component。"
    if path.endswith(".metric"):
        return f"{path} 不存在。只能逐字引用该 run 的 metrics 键，metrics 为空则移除该节点。"
    fields = ", ".join(model.model_fields)
    return f"{path} 不符合回答结构（{issue['type']}）。该对象仅允许字段 {fields}。"


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


class AnswerBindingError(ValueError):
    pass


def parse_answer(text: str, results: list[ResultEnvelope]) -> AgentAnswer:
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("请返回不超过 65536 字符的 JSON 对象。")
    try:
        payload = json.loads(text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        raise ValueError("请返回单个 JSON 对象，不要使用重复键或 Markdown。") from None
    try:
        answer = AgentAnswer.model_validate(payload, strict=True)
    except ValidationError as error:
        raise ValueError(_answer_error(error)) from None
    try:
        validate_bindings(answer, results)
    except ValueError as exc:
        raise AnswerBindingError(str(exc)) from exc
    return answer


def preview_text(text: str, results: list[ResultEnvelope]) -> str:
    """Project public prose from a streaming AgentAnswer. Never return the wire payload."""
    try:
        data = from_json(text, allow_partial="trailing-strings", cache_strings=False)
        if not isinstance(data, dict) or data.keys() - AgentAnswer.model_fields.keys():
            return ""
        blocks = data.get("blocks")
        if not isinstance(blocks, list) or not blocks or len(blocks) > 64:
            return ""
        # The unfinished last object can still acquire a comparison or a group key.
        last = blocks[-1]
        if not isinstance(last, dict) or last.get("type") != "Text" or not last.get("text"):
            blocks = blocks[:-1]
        if not blocks:
            return ""
        answer = AgentAnswer.model_validate({"blocks": blocks}, strict=True)
        validate_bindings(answer, results)
        parts = []
        for block in answer.blocks:
            if isinstance(block, UIBlock):
                break
            if isinstance(block, TextBlock):
                if block.type == "Inference":
                    break
                parts.append(block.text)
            elif block.compare_run or block.group_key:
                break
            else:
                cards = results[int(block.run[1:]) - 1].summary.metrics
                parts.append(str(next(m.value for m in cards if m.key == block.metric and m.group_key is None)))
        return "".join(parts)
    except (ValueError, RecursionError):
        return ""


def _table_fields(result: ResultEnvelope) -> set[str]:
    internal = {"id", "item_kind", "date_field", "version_number", "simulation", "review_actor_type"}
    columns = []
    for item in result.items:
        row = item.model_dump(mode="json", by_alias=True)
        if item.item_kind == "achievement_record":
            row = row["fields"] | row
        columns.append({
            key for key, value in row.items()
            if key not in internal and not key.endswith(("_id", "_ids", "_key", "_url"))
            and not isinstance(value, (dict, list))
        })
    return set.intersection(*columns) if columns else set()


def binding_options(result: ResultEnvelope) -> dict:
    rows = result.summary.breakdown
    # Charts render every group key, including keys other than the selected dimension.
    dimensions = set.intersection(*(set(row.group_key) for row in rows)) if rows else set()
    if any(key == "id" or key.endswith(("_id", "_ids", "_key", "_url")) for row in rows for key in row.group_key):
        dimensions.clear()
    return {
        "fields": sorted(_table_fields(result)),
        "dimensions": sorted(dimensions),
        "evidence": bool(result.sources),
        "portrait": bool(result.portrait),
        "drilldown": [m.key for m in result.summary.metrics if m.drilldown_patch],
    }


def validate_bindings(answer: AgentAnswer, results: list[ResultEnvelope]) -> None:
    def resolve(run: str) -> ResultEnvelope:
        index = int(run[1:]) - 1
        if index >= len(results) or results[index].status != "ok":
            raise ValueError("run 只能引用本轮成功查询的 r1、r2 等编号。")
        return results[index]

    def metric(result: ResultEnvelope, key: str) -> MetricCard:
        cards = [card for card in result.summary.metrics if card.key == key and card.group_key is None]
        if len(cards) != 1:
            raise ValueError("metric 必须对应所引用结果中唯一的汇总指标。")
        return cards[0]

    roots = []
    for block in answer.blocks:
        if isinstance(block, UIBlock):
            roots.append(block.node)
            continue
        if isinstance(block, TextBlock):
            for run in block.runs:
                resolve(run)
            continue
        result = resolve(block.run)
        if block.group_key is not None:
            if sum(row.group_key == block.group_key for row in result.summary.breakdown) != 1:
                raise ValueError("分组计数必须携带该 run 的 breakdown 中唯一且完整的 group_key。")
            continue
        current = metric(result, block.metric)
        if block.compare_run:
            other = metric(resolve(block.compare_run), block.metric)
            if (current.unit, current.subject) != (other.unit, other.subject):
                raise ValueError("比较指标的单位和对象必须一致。")
            if block.operation == "ratio" and not other.value:
                raise ValueError("ratio 的 compare_run 指标不能为零。")

    def visit(node: AnswerNode) -> None:
        if isinstance(node, LayoutNode):
            for child in node.children:
                visit(child)
            return
        if isinstance(node, TextNode):
            return
        result = resolve(node.run)
        if isinstance(node, (ChartNode, TableNode)):
            rows = result.summary.breakdown
            options = binding_options(result)
            dimensions = set(options["dimensions"])
            if isinstance(node, ChartNode):
                if not dimensions or (node.dimension and node.dimension not in dimensions):
                    raise ValueError("图表需要 breakdown，dimension 必须来自 group_key。")
                return
            fields = set(node.fields)
            if any(key == "id" or key.endswith(("_id", "_ids", "_key", "_url")) for key in fields):
                raise ValueError("表格不能显示内部标识或链接。")
            if len(fields) != len(node.fields):
                raise ValueError("表格列名不能重复。")
            if rows and fields <= dimensions | {"record_count", "student_count"}:
                return
            if not fields <= set(options["fields"]):
                raise ValueError("fields 只能选择可见的明细列或分组维度与计数。")
            return
        card = metric(result, node.metric) if node.metric else None
        if node.component == "Drilldown" and (not card or not card.drilldown_patch):
            raise ValueError("Drilldown 需要有 drilldown_patch 的指标。")
        if node.component == "Portrait" and not result.portrait:
            raise ValueError("Portrait 需要有画像的查询结果。")
        if node.component == "Evidence" and not result.sources:
            raise ValueError("Evidence 需要有来源的查询结果。")

    for root in roots + answer.surfaces:
        visit(root)


def history_answer(answer: AgentAnswer) -> dict | None:
    def skeleton(nodes: list[AnswerNode]) -> list[dict]:
        kept = []
        for node in nodes:
            if isinstance(node, TextNode):
                continue
            if isinstance(node, LayoutNode):
                children = skeleton(node.children)
                if children:
                    kept.append({"component": node.component, "children": children})
            else:
                kept.append(node.model_dump(exclude_none=True))
        return kept

    if answer.kind != "answer":
        return None
    blocks = []
    for block in answer.blocks:
        if isinstance(block, FactBlock) and block.group_key is None:
            blocks.append(block.model_dump(exclude_none=True))
        elif isinstance(block, UIBlock):
            for node in skeleton([block.node]):
                blocks.append({"type": "UI", "node": node})
    surfaces = skeleton(answer.surfaces)
    if not blocks and not surfaces:
        return None
    return {"kind": answer.kind, "blocks": blocks, "surfaces": surfaces}
