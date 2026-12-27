import { useEffect, useReducer, useState } from "react";

export const inProgress = (status) => ["queued", "running"].includes(status);
export const requiresAction = (status) =>
  ["needs_input", "failed", "partial"].includes(status);

const pageSize = 50;
const pageArgs = (offset) => (offset ? { offset, limit: pageSize } : {});

export function useIntakeJobs(client, active, selectedId, paused, role) {
  const [reload, refresh] = useReducer((value) => value + 1, 0);
  const [listPage, setListPage] = useState(null);
  const [listOffset, setListOffset] = useState(0);
  const [detailOffset, setDetailOffset] = useState(0);
  const [operationsOnly, setOperationsOnly] = useState(false);
  const [job, setJob] = useState(null);
  const [listError, setListError] = useState("");
  const [detailError, setDetailError] = useState(null);

  useEffect(() => {
    if (!active || paused) return;
    let controller;
    let timer;

    async function load() {
      clearTimeout(timer);
      if (document.hidden) return;
      controller?.abort();
      const request = new AbortController();
      controller = request;
      const { signal } = request;
      const [list, detail] = await Promise.allSettled([
        client.call(
          operationsOnly ? "list_review_operations" : "list_jobs",
          pageArgs(listOffset),
          signal,
        ),
        selectedId && !operationsOnly
          ? client.call(
              "get_job",
              { job_id: selectedId, ...pageArgs(detailOffset) },
              signal,
            )
          : null,
      ]);
      if (signal.aborted) return;

      if (list.status === "fulfilled") {
        setListPage(list.value);
        setListError("");
      } else {
        setListError(list.reason.message);
        if ([403, 404].includes(list.reason.status)) {
          setListPage(null);
          setJob(null);
          setDetailError({ id: selectedId, message: list.reason.message });
          if (role === "operator" && !operationsOnly) {
            setOperationsOnly(true);
            setListOffset(0);
            setListError("");
          }
          return;
        }
      }

      if (detail.status === "fulfilled") {
        setJob(detail.value);
        setDetailError(null);
      } else {
        setDetailError({ id: selectedId, message: detail.reason.message });
        if ([403, 404].includes(detail.reason.status)) setJob(null);
      }

      const working =
        (list.status === "fulfilled" &&
          list.value.items.some((item) => inProgress(item.status))) ||
        (detail.status === "fulfilled" && inProgress(detail.value?.status));
      timer = setTimeout(load, working ? 2000 : 12000);
    }

    function onVisibility() {
      if (document.hidden) {
        clearTimeout(timer);
        controller?.abort();
      } else void load();
    }

    void load();
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("online", onVisibility);
    return () => {
      clearTimeout(timer);
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("online", onVisibility);
    };
  }, [
    active,
    client,
    paused,
    reload,
    selectedId,
    listOffset,
    detailOffset,
    operationsOnly,
    role,
  ]);

  return {
    jobs: listPage?.items,
    operationsOnly,
    listPaging: {
      offset: listOffset,
      next: listPage?.next_offset,
      go: setListOffset,
    },
    detailPaging: {
      offset: detailOffset,
      next: job?.next_offset,
      go: setDetailOffset,
    },
    job: job?.job_id === selectedId ? job : null,
    listError,
    detailError: detailError?.id === selectedId ? detailError.message : "",
    refresh,
  };
}

export function previousOffset(offset) {
  return Math.max(0, offset - pageSize);
}
