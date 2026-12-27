import { useRef, useState } from "react";
import { uploadEntry } from "./files.js";

// start_intake accepts at most 30 file references per job.
export const batchLimit = 30;

export function useIntakeBatch(client, onStarted) {
  const [entries, setEntries] = useState([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const batch = useRef(null);
  const submitting = useRef(false);
  const selected = entries.slice(0, batchLimit);
  const delivered = selected.filter((entry) => entry.fileId).length;
  const retryOnly = selected.some((entry) => entry.error);

  function addFiles(files) {
    if (!files.length || submitting.current) return;
    const additions = files.map((entry) => ({
      ...entry,
      key: client.randomId(),
    }));
    setEntries((current) => [...current, ...additions]);
    setError("");
    setMessage("");
  }

  function remove(key) {
    if (entries.length === 1) batch.current = null;
    setEntries(entries.filter((entry) => entry.key !== key));
    setError("");
    setMessage("");
  }

  function updateEntry(key, changes) {
    setEntries((current) =>
      current.map((entry) =>
        entry.key === key ? { ...entry, ...changes } : entry,
      ),
    );
  }

  async function uploadPending(uploadId, uploaded) {
    const knownIds = new Set(uploaded.values());
    for (const entry of selected) {
      if (entry.fileId) continue;
      updateEntry(entry.key, { uploading: true, error: "" });
      try {
        const fileId = await uploadEntry(client, uploadId, entry, knownIds);
        uploaded.set(entry.key, fileId);
        knownIds.add(fileId);
        updateEntry(entry.key, { fileId, uploading: false });
      } catch (error) {
        updateEntry(entry.key, { error: error.message, uploading: false });
        if ([401, 403].includes(error.status) || error.name === "AbortError")
          throw error;
      }
    }
  }

  async function send(purpose, onlyDelivered = false) {
    if (submitting.current || !selected.length) return;
    submitting.current = true;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      batch.current ??= { key: client.randomId() };
      if (!batch.current.id) {
        const ticket = await client.write(
          "prepare_upload",
          {},
          batch.current.key,
        );
        batch.current.id = ticket.upload_id;
      }
      const uploaded = new Map(
        selected
          .filter((entry) => entry.fileId)
          .map((entry) => [entry.key, entry.fileId]),
      );
      if (!onlyDelivered) await uploadPending(batch.current.id, uploaded);
      if (
        !uploaded.size ||
        (!onlyDelivered && uploaded.size !== selected.length)
      ) {
        setError(
          uploaded.size
            ? "部分文件上传失败。可重试，或先处理已上传的文件。"
            : "文件上传失败。请查看各文件的错误说明。",
        );
        return;
      }

      const fileIds = selected
        .map((entry) => uploaded.get(entry.key))
        .filter(Boolean);
      const result = await client.write("start_intake", {
        upload_id: batch.current.id,
        file_ids: [...new Set(fileIds)],
        purpose,
      });
      const remaining = entries.filter((entry) => !uploaded.has(entry.key));
      batch.current = null;
      setEntries(remaining);
      if (remaining.length) {
        setMessage(
          `已投递 ${uploaded.size} 个文件。还剩 ${remaining.length} 个，请继续投递。`,
        );
      }
      onStarted(result, remaining.length);
    } catch (error) {
      if (error.name !== "AbortError") setError(error.message);
    } finally {
      setBusy(false);
      submitting.current = false;
    }
  }

  return {
    entries,
    busy,
    error,
    message,
    delivered,
    retryOnly,
    addFiles,
    remove,
    send,
    setError,
    setMessage,
  };
}
