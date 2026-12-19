import { useMemo } from "react";
import { useSignalValue } from "@a2ui/react";
import {
  createFunctionImplementation,
  peekValue,
  setValue,
  signal,
} from "@a2ui/web_core";
import { z } from "zod";

function controlPath(id) {
  const segment = id.replaceAll("~", "~0").replaceAll("/", "~1");
  return "/controls/component-" + segment;
}

const value = z.string();
const controls = {
  selectTab: {
    args: { index: z.number().int().nonnegative() },
    update: (_, { index }) => ({ selected: index }),
  },
  searchRecords: {
    args: { value },
    update: (state, { value }) => ({ ...state, query: value }),
  },
  filterRecords: {
    args: { field: z.string(), value },
    update: (state, { field, value }) => ({
      ...state,
      choices: { ...state.choices, [field]: value },
    }),
  },
  sortRecords: {
    args: { value },
    update: (state, { value }) => ({ ...state, sort: value }),
  },
  resetRecords: {
    args: {},
    update: () => ({}),
  },
};

export const rendererFunctions = Object.entries(controls).map(
  ([name, { args, update }]) =>
    createFunctionImplementation(
      {
        name,
        returnType: "boolean",
        allowedCallers: "rendererOnly",
        requiresUserActivation: true,
        schema: z.object({ componentId: z.string(), ...args }).strict(),
      },
      ({ componentId, ...args }, context) => {
        const path = controlPath(componentId);
        context.set(path, update(context.dataModel.get(path) ?? {}, args));
        return true;
      },
    ),
);

export function useLocalControls(context) {
  const componentId = context?.componentModel.id;
  const model = context?.dataContext.dataModel;
  // Legacy TeacherVisual renders these views without a native component context.
  const state = useMemo(
    () => (model ? model.getSignal(controlPath(componentId)) : signal({})),
    [model, componentId],
  );
  const current = useSignalValue(state);
  function run(name, args = {}) {
    if (!context) {
      setValue(state, controls[name].update(peekValue(state), args));
      return;
    }
    context.dataContext.resolveAction({
      functionCall: { "@call": name, args: { componentId, ...args } },
    });
  }
  return [current ?? {}, run];
}
