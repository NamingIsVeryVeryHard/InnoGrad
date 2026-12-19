"""Compile teacher prose and Express with the same SDK for streaming and replay."""

import re
from collections.abc import Iterable
from functools import cache
from pathlib import Path

from a2ui.core.catalog import Catalog, CatalogApi
from a2ui.core.schema.v1_0.agent_to_renderer import (
    CreateSurfaceMessage,
    UpdateComponentsMessage,
)
from a2ui.inference_formats.express import ExpressFormat
from a2ui.parser.response_part import A2uiPart, ErrorPart, TextPart
from a2ui.skill import SkillGenerator
from pydantic import TypeAdapter

from .answer import AnswerBindingError, binding_options
from .contract import MetricCard, ResultEnvelope

Message = dict[str, object]
_components = TypeAdapter(list[Message])
_fields = TypeAdapter(list[str])


@cache
def teacher_catalog() -> CatalogApi:
    document = TypeAdapter(Message).validate_json(
        Path(__file__).with_name("catalog.json").read_bytes()
    )
    return Catalog.from_json(document)


@cache
def teacher_format() -> ExpressFormat:
    return ExpressFormat([teacher_catalog()])


@cache
def catalog_skill() -> str:
    generator = SkillGenerator(teacher_format())
    return (
        generator.generate_core_skill().content.strip()
        + "\n\n"
        + generator.generate_catalog_skill(include_examples=False).content.strip()
        + "\n"
    )


class TeacherStream:
    def __init__(self, results: list[ResultEnvelope]) -> None:
        self.parser = teacher_format().create_parser()
        self.stream = self.parser.open_stream(after_rejected_block="continue")
        self.has_surface = False
        self.messages: list[Message] = []
        self.results = {f"r{i}": result for i, result in enumerate(results, 1)}
        self.data = {
            run: {
                "metrics": {
                    m.key: m.value
                    for m in result.summary.metrics
                    if m.group_key is None
                }
            }
            for run, result in self.results.items()
            if result.status == "ok" and result.summary
        }
        self.text = ""
        self.index = 0
        self.error: ValueError | None = None

    def _require_run(self, kind: str, run: str) -> ResultEnvelope:
        if run not in self.data:
            available = ", ".join(self.data) or "无"
            raise AnswerBindingError(
                f"{kind} 的 run={run!r} 必须来自本轮工具回执（可用：{available}）"
            )
        return self.results[run]

    def _summary_metric(self, kind: str, run: str, key: str) -> MetricCard:
        result = self._require_run(kind, run)
        assert result.summary is not None
        cards = [
            m for m in result.summary.metrics if m.key == key and m.group_key is None
        ]
        if len(cards) != 1:
            available = ", ".join(sorted(self.data[run]["metrics"])) or "无"
            raise AnswerBindingError(
                f"{kind}({run}) 的 metric={key!r} 必须是该 run 的汇总指标键（可用：{available}）"
            )
        return cards[0]

    def _bind(self, node: Message) -> None:
        kind = str(node["component"])
        if kind == "CompareBars":
            runs = _fields.validate_python(node["runs"])
            labels = _fields.validate_python(node["labels"])
            if len(runs) < 2 or len(set(runs)) != len(runs):
                raise AnswerBindingError(
                    "CompareBars 的 runs 必须包含至少 2 个不重复的 run 编号"
                )
            if len(labels) != len(runs) or any(not label.strip() for label in labels):
                raise AnswerBindingError(
                    "CompareBars 的 labels 数量必须与 runs 一致，且每项不能为空"
                )
            key = str(node["metric"])
            cards = [self._summary_metric(kind, run, key) for run in runs]
            units = {card.unit for card in cards}
            if len(units) != 1:
                raise AnswerBindingError(
                    f"CompareBars 的 metric={key!r} 在各 run 中的单位不一致（{', '.join(sorted(units))}）"
                )
            return
        if "run" not in node:
            return
        run = str(node["run"])
        result = self._require_run(kind, run)
        if kind == "Metric":
            key = str(node["metric"])
            self._summary_metric(kind, run, key)
            node["value"] = {"@path": f"/results/{run}/metrics/{key}"}
            return
        options = binding_options(result)
        dimensions = set(options["dimensions"])
        if kind in ("BarChart", "DonutChart", "LineChart"):
            if not dimensions:
                raise AnswerBindingError(
                    f"{kind}({run}) 需要该 run 的分组维度，但 bindings.dimensions 为空"
                )
            if "dimension" in node and node["dimension"] not in dimensions:
                available = ", ".join(options["dimensions"])
                raise AnswerBindingError(
                    f"{kind}({run}) 的 dimension={node['dimension']!r} 不在分组维度中（可用：{available}）"
                )
            return
        if kind in ("DataTable", "RecordSearch"):
            fields = _fields.validate_python(node["fields"])
            allowed = set(options["fields"])
            if kind == "DataTable" and dimensions:
                measures = {"record_count", "student_count"}
                group_allowed = dimensions | measures
                if set(fields) <= group_allowed:
                    return
                if set(fields) <= allowed:
                    return
                if set(fields) & measures or set(fields) & dimensions:
                    invalid = [f for f in fields if f not in group_allowed]
                    raise AnswerBindingError(
                        f"DataTable({run}) 分组列包含无效字段 {invalid}（可用：{', '.join(sorted(group_allowed))}）"
                    )
            invalid_fields = [field for field in fields if field not in allowed]
            if invalid_fields:
                available = ", ".join(options["fields"]) or "无"
                raise AnswerBindingError(
                    f"{kind}({run}) 的 fields 包含无效字段 {invalid_fields}（可用：{available}）"
                )
            if "filters" in node:
                filters = _fields.validate_python(node["filters"])
                invalid_filters = [field for field in filters if field not in allowed]
                if invalid_filters:
                    available = ", ".join(options["fields"]) or "无"
                    raise AnswerBindingError(
                        f"{kind}({run}) 的 filters 包含无效字段 {invalid_filters}（可用：{available}）"
                    )
            return
        if kind in ("StudentHeader", "Portrait") and not result.portrait:
            raise AnswerBindingError(
                f"{kind}({run}) 需要学生画像，该 run 没有 portrait"
            )
        if kind == "Evidence" and not result.sources:
            raise AnswerBindingError(
                f"Evidence({run}) 需要材料来源，该 run 没有 sources"
            )

    def _emit(self, nodes: list[Message], create: bool) -> None:
        for node in nodes:
            self._bind(node)
        if create:
            self.index += 1
        surface = f"part-{self.index}"
        body: Message = {"surfaceId": surface, "components": nodes}
        if create:
            body["catalogId"] = teacher_catalog().id
        self.messages.append(
            {"version": "1.0", "createSurface" if create else "updateComponents": body}
        )
        if create and self.data and not self.text:
            self.messages.append(
                {
                    "version": "1.0",
                    "updateDataModel": {
                        "surfaceId": surface,
                        "path": "/results",
                        "value": self.data,
                    },
                }
            )

    def _apply(self, parts: Iterable[TextPart | ErrorPart | A2uiPart]) -> None:
        for part in parts:
            if isinstance(part, ErrorPart):
                raise part.error
            if isinstance(part, TextPart):
                if not self.text and not part.text.strip():
                    continue
                create = not self.text
                self.text += part.text
                if not create:
                    self.messages.pop()
                    self.index -= 1
                self._emit(
                    [{"id": "root", "component": "Text", "text": self.text}], True
                )
                continue
            self.text = ""
            for message in part.a2ui:
                if isinstance(message, CreateSurfaceMessage):
                    self.has_surface = True
                    self._emit(
                        _components.validate_python(
                            message.create_surface.components or []
                        ),
                        True,
                    )
                elif isinstance(message, UpdateComponentsMessage):
                    self._emit(
                        _components.validate_python(
                            message.update_components.components
                        ),
                        False,
                    )
                else:
                    raise AnswerBindingError("只能声明展示组件，数据由工具提供")

    def feed(self, text: str) -> None:
        if self.error is None:
            try:
                # Let the SDK recognize the closing tag, even across token boundaries.
                # Each independent Express block may reuse its default surface "main".
                for fragment in re.finditer(r"[^>]*>|[^>]+$", text):
                    self._apply(self.stream.feed(fragment[0]))
                    if self.has_surface and not self.stream.is_in_block:
                        self._apply(self.stream.close())
                        self.stream = self.parser.open_stream(
                            after_rejected_block="continue"
                        )
                        self.has_surface = False
            except ValueError as exc:
                self.error = exc

    def finish(self) -> list[Message]:
        if self.error:
            raise self.error
        self._apply(self.stream.close())
        if not self.messages:
            raise ValueError("缺少回答")
        return self.messages


def compile_reply(text: str, results: list[ResultEnvelope]) -> list[Message]:
    stream = TeacherStream(results)
    stream.feed(text)
    return stream.finish()
