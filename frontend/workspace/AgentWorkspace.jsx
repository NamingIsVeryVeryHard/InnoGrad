import React, { useLayoutEffect, useRef, useState } from "react";
import { IntakeComposer } from "./IntakeComposer.jsx";
import { JobInbox, ReviewOperations } from "./JobInbox.jsx";
import { JobDetails } from "./JobDetails.jsx";
import { useIntakeJobs } from "./useIntakeJobs.js";

export function AgentWorkspace({ client, user, active }) {
  const [selectedId, setSelectedId] = useState(null);
  const [filter, setFilter] = useState("open");
  const [paused, setPaused] = useState(false);
  const {
    jobs,
    job,
    listError,
    detailError,
    refresh,
    listPaging,
    detailPaging,
    operationsOnly,
  } = useIntakeJobs(client, active, selectedId, paused, user.role);
  const workspace = useRef(null);
  const focusTarget = useRef(null);

  useLayoutEffect(() => {
    if (!active || !workspace.current || !focusTarget.current) return;
    const target = focusTarget.current;
    const element =
      typeof target === "string"
        ? workspace.current.querySelector(target)
        : target;
    (element?.isConnected
      ? element
      : workspace.current.querySelector("#mcp-jobs")
    )?.focus();
    focusTarget.current = null;
  });

  function openJob(id) {
    focusTarget.current = "#mcp-detail-title";
    detailPaging.go(0);
    setSelectedId(id);
    refresh();
  }

  function closeJob(addFiles = false) {
    focusTarget.current = addFiles
      ? "#mcp-receive"
      : (workspace.current.querySelector(
          ".mcp-workspace__job-list button[aria-current]",
        ) ?? "#mcp-jobs");
    setSelectedId(null);
  }

  if (operationsOnly)
    return (
      <ReviewOperations
        jobs={jobs}
        loadError={listError}
        onRefresh={refresh}
        paging={listPaging}
      />
    );

  return (
    <section
      ref={workspace}
      className="mcp-workspace"
      aria-labelledby="mcp-title"
    >
      <header className="mcp-workspace__heading">
        <h2 id="mcp-title">Agent 工作台</h2>
        {selectedId && (
          <button type="button" onClick={() => closeJob(true)}>
            补交或投递新材料
          </button>
        )}
      </header>
      <div className="mcp-workspace__columns">
        <JobInbox
          jobs={jobs}
          loadError={listError}
          selectedId={selectedId}
          filter={filter}
          onFilter={setFilter}
          onSelect={openJob}
          onRefresh={refresh}
          paging={listPaging}
        />
        <div hidden={Boolean(selectedId)}>
          <IntakeComposer
            client={client}
            role={user.role}
            onStarted={({ job_id }, remaining) => {
              listPaging.go(0);
              setFilter("all");
              if (remaining) refresh();
              else openJob(job_id);
            }}
            onStatusRequest={(openOnly) => {
              focusTarget.current = "#mcp-jobs";
              setFilter(openOnly ? "open" : "all");
              refresh();
            }}
          />
        </div>
        {selectedId && (
          <JobDetails
            key={selectedId}
            client={client}
            job={job}
            role={user.role}
            loading={!job}
            loadError={detailError}
            pause={setPaused}
            paging={detailPaging}
            refresh={refresh}
            onClose={() => closeJob()}
          />
        )}
      </div>
    </section>
  );
}
