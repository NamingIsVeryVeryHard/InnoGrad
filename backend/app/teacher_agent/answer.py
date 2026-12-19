import json
import re
from typing import TypedDict, TypeGuard, get_args

from pydantic import ValidationError
from pydantic_core import from_json

from .contract import (
    AgentAnswer,
    AnswerNode,
    ChartNode,
    FactBlock,
    LayoutNode,
    MetricCard,
    MetricNode,
    ResultEnvelope,
    ResultNode,
    ResultSummary,
    SearchNode,
    TableNode,
    TextBlock,
    TextNode,
    UIBlock,
)
from .surface import surface_messages

__all__ = [
    "AnswerBindingError", "BindingOptions", "_preview_result", "binding_options",
    "history_answer", "parse_answer", "parse_surface", "preview_surface", "preview_text", "validate_bindings",
]

_Object = dict[str, object]


class BindingOptions(TypedDict):
    fields: list[str]
    dimensions: list[str]
    evidence: bool
    portrait: bool
    drilldown: list[str]


def _is_object(value: object) -> TypeGuard[_Object]:
    return isinstance(value, dict)


def _is_array(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _summary(result: ResultEnvelope) -> ResultSummary:
    if result.summary is None:
        raise ValueError("run 只能引用本轮成功查询的 r1、r2 等编号。")
    return result.summary


_ANSWER_TYPES = {
    tag: model
    for model in (TextBlock, FactBlock, UIBlock, LayoutNode, TextNode, MetricNode, ChartNode, TableNode, SearchNode, ResultNode)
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
        elif part in _ANSWER_TYPES and index and (
            isinstance(issue["loc"][index - 1], int) or issue["loc"][index - 1] == "node"
        ):
            model = _ANSWER_TYPES[part]
            path += f"({part})"
        elif part in _ANSWER_FIELDS:
            path += f".{part}"
        else:
            path += ".<unknown>"
    if issue["type"] in {"union_tag_invalid", "union_tag_not_found"}:
        if model in (UIBlock, LayoutNode):
            return f"{path} 需要合法的 component。请只用契约中列出的组件和属性，无法绑定的组件直接省略。"
        return f"{path} 类型无效。blocks 只允许 Text、Fact、Inference 或 UI，UI 的 node 需要有效的 component。"
    if model is FactBlock and issue["type"] == "value_error":
        return (f"{path} 汇总指标不要传 group_key。只有 record_count 和 student_count "
                "必须传完整 group_key。比较仅限汇总指标，同时传 compare_run 和 operation。")
    if ".metric" in path:
        return f"{path} 不存在。只能逐字引用该 run 的 metrics 键，metrics 为空则移除该节点。"
    fields = ", ".join(model.model_fields)
    return f"{path} 不符合回答结构（{issue['type']}）。该对象仅允许字段 {fields}。"


def _unique_keys(pairs: list[tuple[str, object]]) -> _Object:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


class AnswerBindingError(ValueError):
    pass


def _decode_answer(text: object) -> object:
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("请返回不超过 65536 字符的 JSON 对象。")
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except json.JSONDecodeError as error:
        # Some models repeat a closing delimiter after completing a nested panel.
        # Drop only redundant closing punctuation, never a field or a value.
        if error.msg == "Expecting ',' delimiter" and re.fullmatch(r"[}\]\s]+", text[error.pos:]):
            prefix = text[:error.pos]
            try:
                return json.loads(prefix + text[error.pos + 1:], object_pairs_hook=_unique_keys)
            except ValueError:
                pass
        location = f"第 {error.lineno} 行第 {error.colno} 列 JSON 语法错误。"
        if error.msg == "Extra data":
            raise ValueError(location + "对象结束后还有内容。所有块必须放在同一个 blocks 数组内。") from None
        raise ValueError(
            location + "检查引号、逗号与括号，仅返回完整对象，字符串内的双引号需要转义。"
        ) from None
    except (ValueError, RecursionError):
        raise ValueError("请返回单个 JSON 对象，不要使用重复键或 Markdown。") from None


def _compose(blocks: object, *, streaming: bool = False) -> list[_Object]:
    """Assemble a stream of parent-linked components in the order chosen by the agent."""
    if not _is_array(blocks):
        raise ValueError("blocks 必须是数组")
    layouts: dict[str, list[_Object]] = {}
    output: list[_Object] = []
    containers = get_args(LayoutNode.model_fields["component"].annotation)

    def append(block: object, enclosing: list[_Object] | None = None, depth: int = 1) -> None:
        if not _is_object(block) or depth > 8:
            raise ValueError("组件必须是对象且嵌套不超过 8 层")
        kind = block.get("type")
        if kind == "UI" and set(block) == {"type", "node"}:
            append(block["node"], enclosing, depth)
            return
        if enclosing is None and "parent" not in block and "component" not in block and kind in (
            "Text", "Fact", "Inference"
        ):
            output.append(block)
            return
        node = block.copy()
        if "component" not in node:
            node["component"] = node.pop("type", None)
        component = node["component"]
        if "title" in node:
            if component == "Metric":
                node.pop("title")
            elif component in containers and "text" not in node:
                node["text"] = node.pop("title")
        parent = node.pop("parent", None)
        key = node.pop("id", None)
        if parent is not None:
            if not isinstance(parent, str) or parent not in layouts:
                raise ValueError("parent 必须指向已声明的容器 id")
            if enclosing is not None and enclosing is not layouts[parent]:
                raise ValueError("parent 与所属容器不一致")
            enclosing = layouts[parent]
        if enclosing is None:
            output.append({"type": "UI", "node": node})
        else:
            enclosing.append(node)
        if component not in containers:
            return
        children = node.get("children", [])
        if not _is_array(children):
            raise ValueError("children 必须是数组")
        nested: list[_Object] = []
        node["children"] = nested
        if key is not None:
            if not isinstance(key, str) or not key or key in layouts:
                raise ValueError("每个容器使用唯一的字符串 id")
            layouts[key] = nested
        for child in children:
            append(child, nested, depth + 1)

    for block in blocks:
        append(block)
    if streaming:
        # A container can arrive several frames before its first child.
        for children in reversed(layouts.values()):
            children[:] = [child for child in children if child.get("children") != []]
        output = [
            block for block in output
            if not _is_object(node := block.get("node")) or node.get("children") != []
        ]
    return output


def parse_answer(text: str, results: list[ResultEnvelope]) -> AgentAnswer:
    payload = _decode_answer(text)
    if _is_object(payload) and "blocks" in payload:
        payload["blocks"] = _compose(payload["blocks"])
    return _bound_answer(payload, results)


def parse_surface(text: str, result: ResultEnvelope, default_target: str) -> tuple[str, AgentAnswer]:
    payload = _decode_answer(text)
    if not _is_object(payload):
        raise ValueError("需要一个视图对象")
    target = payload.pop("target", default_target)
    if not isinstance(target, str) or target not in ("main", "detail"):
        raise ValueError("未知更新区域")
    return target, _bound_answer(payload, [result])


def _bound_answer(payload: object, results: list[ResultEnvelope]) -> AgentAnswer:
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
        if not _is_object(data) or data.keys() - AgentAnswer.model_fields.keys():
            return ""
        blocks = data.get("blocks")
        if not _is_array(blocks) or not blocks or len(blocks) > 64:
            return ""
        # The unfinished last object can still acquire a comparison or a group key.
        last = blocks[-1]
        if not _is_object(last) or last.get("type") != "Text" or not last.get("text"):
            blocks = blocks[:-1]
        for index, block in enumerate(blocks):
            if not _is_object(block) or block.get("type") not in ("Text", "Fact"):
                blocks = blocks[:index]
                break
        if not blocks:
            return ""
        answer = AgentAnswer.model_validate({"blocks": blocks}, strict=True)
        validate_bindings(answer, results)
        parts: list[str] = []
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
                cards = _summary(results[int(block.run[1:]) - 1]).metrics
                parts.append(str(next(m.value for m in cards if m.key == block.metric and m.group_key is None)))
        return "".join(parts)
    except (ValueError, RecursionError):
        return ""


_STRUCTURE = re.compile(r'"(?:[^"\\]|\\.)*(?:"|$)|[{}\[\]]')


def _preview_blocks(text: str) -> list[object]:
    data = from_json(text, allow_partial="trailing-strings", cache_strings=False)
    if not _is_object(data) or data.keys() - AgentAnswer.model_fields.keys():
        return []
    blocks = data.get("blocks", [])
    if not _is_array(blocks):
        return []
    if (
        blocks and not data.get("surfaces") and _is_object(last := blocks[-1])
        and last.get("type") == "Text" and last.get("text")
    ):
        return blocks

    # End at the last closed array element, keeping its enclosing layouts.
    # A half-written leaf could otherwise acquire default fields and appear valid.
    stack: list[str] = []
    prefix = None
    for token in _STRUCTURE.finditer(text):
        char = token[0][0]
        if char in "[{":
            if len(stack) > 32:
                return []
            stack.append("]" if char == "[" else "}")
        elif char in "]}":
            if not stack or stack.pop() != char:
                return []
            if char == "}" and stack and stack[-1] == "]":
                prefix = token.end(), "".join(reversed(stack))
    if not prefix:
        return []
    end, closing = prefix
    data = _decode_answer(text[:end] + closing)
    if not _is_object(data):
        return []
    blocks = data.get("blocks", [])
    surfaces = data.get("surfaces", [])
    if not _is_array(blocks) or not _is_array(surfaces):
        return []
    return [*blocks, *({"type": "UI", "node": node} for node in surfaces)]


def _preview_result(
    result: ResultEnvelope, fields: set[str] | None, metrics: set[str], groups: bool,
) -> dict[str, object]:
    if result.applied_query is None:
        raise ValueError("run 只能引用本轮成功查询的 r1、r2 等编号。")
    summary = _summary(result)
    items: list[_Object] = []
    if fields:
        for item in result.items:
            row = item.model_dump(mode="json", by_alias=True)
            if item.item_kind == "achievement_record":
                row = row["fields"] | row
            items.append({key: row[key] for key in fields if key in row and not isinstance(row[key], (list, dict))})
    return {
        "domain": result.applied_query.domain,
        "items": items,
        "metrics": [card.model_dump(include={"key", "label", "value", "unit", "subject"})
                    for card in summary.metrics if card.key in metrics and card.group_key is None],
        "breakdown": [row.model_dump(include={"group_key", "record_count", "student_count"})
                      for row in summary.breakdown] if groups else [],
    }


def preview_surface(text: str, results: list[ResultEnvelope]) -> dict[str, object] | None:
    """Project bound display values without live actions, source links or receipts."""
    try:
        blocks = _compose(_preview_blocks(text), streaming=True)
        if not any(block.get("type") == "UI" for block in blocks):
            return None
        answer = _bound_answer({"blocks": blocks}, results)
        fields: dict[str, set[str]] = {}
        metrics: dict[str, set[str]] = {}
        groups: set[str] = set()

        def visible(node: AnswerNode) -> bool:
            if isinstance(node, LayoutNode):
                node.children[:] = [child for child in node.children if visible(child)]
                return bool(node.children)
            if isinstance(node, TableNode):
                rows = _summary(results[int(node.run[1:]) - 1]).breakdown
                if rows and not isinstance(node, SearchNode) and all(
                    set(node.fields) <= row.group_key.keys() | {"record_count", "student_count"} for row in rows
                ):
                    groups.add(node.run)
                else:
                    fields.setdefault(node.run, set()).update(node.fields)
            elif isinstance(node, MetricNode):
                metrics.setdefault(node.run, set()).add(node.metric)
            elif isinstance(node, ChartNode):
                groups.add(node.run)
            elif isinstance(node, ResultNode) or node.component == "Followup":
                return False
            return True

        answer.blocks[:] = [b for b in answer.blocks if not isinstance(b, UIBlock) or visible(b.node)]
        if not any(isinstance(b, UIBlock) for b in answer.blocks):
            return None
        for block in answer.blocks:
            if isinstance(block, FactBlock):
                if block.group_key:
                    groups.add(block.run)
                else:
                    metrics.setdefault(block.run, set()).add(block.metric)
                    if block.compare_run:
                        metrics.setdefault(block.compare_run, set()).add(block.metric)
        aliases = [f"r{i}" for i in range(1, len(results) + 1)]
        raw = answer.model_dump(mode="json", exclude_none=True)
        return {
            "answer": raw,
            "messages": surface_messages(answer, aliases),
            "bindings": [
                _preview_result(result, fields.get(alias), metrics.get(alias, set()), alias in groups)
                if alias in fields or alias in metrics or alias in groups else None
                for result, alias in zip(results, aliases)
            ],
        }
    except (ValueError, RecursionError, TypeError):
        return None


def _table_fields(result: ResultEnvelope) -> set[str]:
    internal = {"id", "item_kind", "date_field", "version_number", "simulation", "review_actor_type"}
    columns: list[set[str]] = []
    for item in result.items:
        row = item.model_dump(mode="json", by_alias=True)
        if item.item_kind == "achievement_record":
            row = row["fields"] | row
        columns.append({
            key for key, value in row.items()
            if key not in internal and not key.endswith(("_id", "_ids", "_key", "_url"))
            and not isinstance(value, (dict, list))
        })
    return set[str].intersection(*columns) if columns else set()


def binding_options(result: ResultEnvelope) -> BindingOptions:
    summary = _summary(result)
    rows = summary.breakdown
    # Charts render every group key, including keys other than the selected dimension.
    dimensions: set[str] = set[str].intersection(*(set(row.group_key) for row in rows)) if rows else set()
    if any(key == "id" or key.endswith(("_id", "_ids", "_key", "_url")) for row in rows for key in row.group_key):
        dimensions.clear()
    return {
        "fields": sorted(_table_fields(result)),
        "dimensions": sorted(dimensions),
        "evidence": bool(result.sources),
        "portrait": bool(result.portrait),
        "drilldown": [m.key for m in summary.metrics if m.drilldown_patch],
    }


def validate_bindings(answer: AgentAnswer, results: list[ResultEnvelope]) -> None:
    def resolve(run: str) -> ResultEnvelope:
        index = int(run[1:]) - 1
        if index >= len(results) or results[index].status != "ok":
            raise ValueError("run 只能引用本轮成功查询的 r1、r2 等编号。")
        return results[index]

    def metric(result: ResultEnvelope, key: str) -> MetricCard:
        cards = [card for card in _summary(result).metrics if card.key == key and card.group_key is None]
        if len(cards) != 1:
            raise ValueError("metric 必须对应所引用结果中唯一的汇总指标。")
        return cards[0]

    roots: list[AnswerNode] = []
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
            if sum(row.group_key == block.group_key for row in _summary(result).breakdown) != 1:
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
            rows = _summary(result).breakdown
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
            if isinstance(node, SearchNode):
                if not set(node.filters) <= fields or len(set(node.filters)) != len(node.filters):
                    raise ValueError("检索筛选项须从 fields 中选择，不能重复。")
            elif rows and fields <= dimensions | {"record_count", "student_count"}:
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


def history_answer(answer: AgentAnswer) -> _Object | None:
    def skeleton(nodes: list[AnswerNode]) -> list[_Object]:
        kept: list[_Object] = []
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
    blocks: list[_Object] = []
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
