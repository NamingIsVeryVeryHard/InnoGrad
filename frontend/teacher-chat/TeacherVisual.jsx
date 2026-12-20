import React, {
  createContext,
  useContext,
  useMemo,
  useLayoutEffect,
  useRef,
} from "react";
import { A2uiSurface, createComponentImplementation } from "@a2ui/react/v0_9";
import { Catalog, MessageProcessor, peekValue } from "@a2ui/web_core/v0_9";
import { z } from "zod";
import { layouts, literals, chartTypes, resultViews } from "./answer.js";
import { ResultView, Tabs } from "./ResultViews.jsx";
import { assistantText } from "./field-labels.js";

const TurnData = createContext(null);

function View({ props, buildChild }) {
  const turn = useContext(TurnData);
  const { regions, submit, renderParagraph, surface, onBack } = turn;
  const region = regions[props.region];
  const children = props.children?.map((id) => (
    <React.Fragment key={id}>{buildChild(id)}</React.Fragment>
  ));
  if (props.kind === "Reply") return children;
  if (!region) return null;
  if (props.kind === "Region") {
    if (props.region === "main" && !region.messages) return children;
    const ids = peekValue(surface.dataModel.getSignal("/" + props.region));
    if (ids?.[0] !== region.runIds[0]) return null;
    return (
      <div className="answer-detail" data-run-id={ids[0]}>
        {onBack && (props.region === "detail" || !regions.detail) && (
          <button
            type="button"
            className="view-back"
            aria-label="上一步"
            title="上一步"
            onClick={onBack}
          >
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="m9 5-5 5 5 5M4 10h10a6 6 0 0 1 0 12" />
            </svg>
          </button>
        )}
        {children}
      </div>
    );
  }
  if (props.kind === "Paragraph")
    return renderParagraph(region, ...props.indices);
  if (props.kind === "Visual")
    return (
      <section className="teacher-visual" aria-label="查询结果可视化">
        {children.map((child) => (
          <div
            key={child.key}
            className="teacher-view"
            data-surface={surface.id}
          >
            {child}
          </div>
        ))}
      </section>
    );
  const [index, ...path] = props.indices;
  const node = path.reduce(
    (parent, i) => parent?.children?.[i],
    region.answer.blocks[index]?.node,
  );
  if (!node) return null;
  const { component, result } = node;
  const text = assistantText(node.text);
  if (component === "Tabs") return <Tabs node={node}>{children}</Tabs>;
  if (component === "Accordion")
    return (
      <details data-component={component}>
        <summary>{text || "展开详情"}</summary>
        {children}
      </details>
    );
  return (
    <div data-component={component} data-run={node.run}>
      {component === "Followup" ? (
        <button
          type="button"
          className="agent-link"
          onClick={() => submit(node.text, text)}
        >
          {text}
        </button>
      ) : component === "Text" ? (
        <p>{text}</p>
      ) : (
        text && <h3>{text}</h3>
      )}
      {children}
      {result && (
        <ResultView
          key={result.query_run_id}
          node={node}
          region={region}
          {...turn}
        />
      )}
    </div>
  );
}

const names = [
  "Reply",
  "Region",
  "Paragraph",
  "Visual",
  ...layouts,
  ...literals,
  ...Object.keys(chartTypes),
  ...resultViews,
  "Metric",
  "DataTable",
  "RecordSearch",
];
const catalog = new Catalog(
  "https://innograd.local/teacher/catalog.json",
  "v0.9",
  names.map((name) =>
    createComponentImplementation(
      {
        name,
        schema: z.object({
          region: z.enum(["main", "detail"]).optional(),
          indices: z.array(z.number()).optional(),
          children: z.array(z.string()).optional(),
        }),
      },
      (args) => <View {...args} props={{ ...args.props, kind: name }} />,
    ),
  ),
  [],
);

export default function TeacherVisual({
  messages,
  regions,
  streaming,
  ...actions
}) {
  const initial = useRef(messages);
  const baseline = streaming ? initial.current : messages;
  const processor = useMemo(() => {
    const instance = new MessageProcessor([catalog]);
    instance.processMessages(baseline);
    return instance;
  }, [baseline]);
  const applied = useRef({});
  const [current, setCurrent] = React.useState(regions);
  useLayoutEffect(() => {
    const previous = applied.current;
    if (
      streaming &&
      messages !== initial.current &&
      messages !== previous.messages
    ) {
      processor.processMessages(
        messages.filter((message) => !message.createSurface),
      );
    }
    if (previous.main && !regions.main.messages) {
      processor.processMessages(
        baseline.filter((message) => !message.createSurface),
      );
    }
    for (const name of ["main", "detail"]) {
      const update = regions[name]?.messages;
      if (
        update &&
        (previous[name] !== update || previous.processor !== processor)
      ) {
        processor.processMessages(update);
      }
    }
    applied.current = {
      processor,
      messages,
      main: regions.main.messages,
      detail: regions.detail?.messages,
    };
    setCurrent(regions);
  }, [processor, regions, streaming, messages, baseline]);
  const surface = processor.getSurface("answer");
  return (
    <TurnData.Provider value={{ regions: current, surface, ...actions }}>
      <A2uiSurface surface={surface} />
    </TurnData.Provider>
  );
}
