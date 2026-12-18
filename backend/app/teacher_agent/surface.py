"""Compile a bound teacher answer into A2UI 0.9 messages for one turn."""

from .contract import AgentAnswer, AnswerNode, LayoutNode, UIBlock

CATALOG = "https://innograd.local/teacher/catalog.json"


def surface_messages(
    answer: AgentAnswer | None, run_ids: list[str], *, target: str | None = None
) -> list[dict[str, object]]:
    region = target or "main"
    components: list[dict[str, object]] = []
    messages: list[dict[str, object]] = []
    if target is None:
        messages.append(
            {
                "version": "v0.9",
                "createSurface": {"surfaceId": "answer", "catalogId": CATALOG},
            }
        )
        components.extend(
            [
                {"id": "root", "component": "Reply", "children": ["main", "detail"]},
                {
                    "id": "detail",
                    "component": "Region",
                    "region": "detail",
                    "children": [],
                },
            ]
        )

    def add(kind: str, **props: list[int] | list[str]) -> str:
        path = props.get("indices", ())
        start = path[:1] if kind == "Paragraph" else path
        key = "-".join(map(str, start)) if start else str(props["children"][0])
        ident = f"{region}-{kind}-{key}"
        components.append({"id": ident, "component": kind, "region": region, **props})
        return ident

    def visit(node: AnswerNode, path: list[int]) -> str:
        children = [
            visit(child, [*path, i])
            for i, child in enumerate(
                node.children if isinstance(node, LayoutNode) else []
            )
        ]
        return add(node.component, indices=path, children=children)

    blocks = (
        [*answer.blocks, *(UIBlock(type="UI", node=node) for node in answer.surfaces)]
        if answer
        else []
    )
    children: list[str] = []
    i = 0
    while i < len(blocks):
        start = i
        if blocks[i].type == "UI":
            visuals: list[str] = []
            while i < len(blocks) and isinstance(block := blocks[i], UIBlock):
                visuals.append(visit(block.node, [i]))
                i += 1
            children.append(add("Visual", children=visuals))
            continue
        if (
            (i == 0 or blocks[i - 1].type == "UI")
            and blocks[i].type == "Fact"
            and (i + 1 < len(blocks) and blocks[i + 1].type == "Text")
        ):
            i += 1
        if blocks[i].type == "Text":
            while (
                i + 2 < len(blocks)
                and blocks[i + 1].type == "Fact"
                and blocks[i + 2].type == "Text"
            ):
                i += 2
        i += 1
        children.append(add("Paragraph", indices=[start, i]))
    components.append(
        {"id": region, "component": "Region", "region": region, "children": children}
    )
    if target == "main":
        components.append(
            {"id": "detail", "component": "Region", "region": "detail", "children": []}
        )
    messages.extend(
        [
            {
                "version": "v0.9",
                "updateDataModel": {
                    "surfaceId": "answer",
                    "path": f"/{region}",
                    "value": run_ids,
                },
            },
            {
                "version": "v0.9",
                "updateComponents": {"surfaceId": "answer", "components": components},
            },
        ]
    )
    return messages
