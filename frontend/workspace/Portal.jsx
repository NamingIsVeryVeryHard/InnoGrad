import React, { useLayoutEffect, useState } from "react";
import { createPortal } from "react-dom";
import { workspaceClient } from "./api.js";
import { AgentWorkspace } from "./AgentWorkspace.jsx";
import "./workspace.css";

export function WorkspacePortal() {
  const [mount, setMount] = useState(null);

  useLayoutEffect(() => {
    const app = document.getElementById("app");
    const host = document.createElement("div");
    let session;
    let active = false;
    let generation = 0;

    function attach() {
      const content = app.querySelector('nav[data-current="dashboard"]')
        ? app.querySelector("main.content")
        : null;
      const nextActive = Boolean(session && content);
      if (nextActive && host.parentElement !== content) {
        const heading = content.querySelector(".page-heading");
        if (heading) heading.after(host);
        else content.prepend(host);
      }
      if (!nextActive) host.remove();
      if (nextActive !== active) {
        active = nextActive;
        setMount(session ? { ...session, host, active } : null);
      }
    }

    function sessionChanged({ detail }) {
      session?.controller.abort();
      if (detail?.user) {
        const controller = new AbortController();
        session = {
          controller,
          generation: ++generation,
          user: detail.user,
          client: workspaceClient(
            detail.api,
            controller.signal,
            detail.randomId,
          ),
        };
        attach();
        setMount({ ...session, host, active });
      } else {
        session = null;
        attach();
        setMount(null);
      }
    }

    // The campus renderer replaces the shell on navigation and refresh.
    // Move the same React host to keep the current intake and reply intact.
    const observer = new MutationObserver(attach);
    observer.observe(app, { childList: true });
    window.addEventListener("innograd:session", sessionChanged);
    return () => {
      window.removeEventListener("innograd:session", sessionChanged);
      observer.disconnect();
      session?.controller.abort();
      host.remove();
    };
  }, []);

  return mount
    ? createPortal(
        <AgentWorkspace
          key={mount.generation}
          user={mount.user}
          client={mount.client}
          active={mount.active}
        />,
        mount.host,
      )
    : null;
}
