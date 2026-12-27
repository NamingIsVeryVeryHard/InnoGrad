async function readEntry(entry) {
  if (entry.isFile) {
    const file = await new Promise((resolve, reject) =>
      entry.file(resolve, reject),
    );
    return [{ file, path: entry.fullPath.replace(/^\//, "") }];
  }
  const reader = entry.createReader();
  const files = [];
  for (;;) {
    const children = await new Promise((resolve, reject) =>
      reader.readEntries(resolve, reject),
    );
    if (!children.length) return files;
    for (const child of children) files.push(...(await readEntry(child)));
  }
}

export function pickedFiles(files) {
  return Array.from(files, (file) => ({
    file,
    path: file.webkitRelativePath || file.name,
  }));
}

export async function droppedFiles(transfer) {
  // Capture the entries during the drop event, before the data store closes.
  const entries = Array.from(transfer.items)
    .filter((item) => item.kind === "file")
    .map((item) => item.webkitGetAsEntry?.());
  if (
    entries.some((entry) => !entry) ||
    !entries.some((entry) => entry.isDirectory)
  )
    return pickedFiles(transfer.files);
  const files = [];
  for (const entry of entries) files.push(...(await readEntry(entry)));
  return files;
}

export async function uploadEntry(client, uploadId, entry, knownIds) {
  const result = await client.upload(uploadId, entry.file, entry.key);
  if (result?.file_id) return result.file_id;
  const { files } = await client.call("get_upload", { upload_id: uploadId });
  const matches = files.filter(
    (file) => file.name === entry.file.name && !knownIds.has(file.file_id),
  );
  if (matches.length !== 1) throw new Error("无法确认文件编号，请重试。");
  return matches[0].file_id;
}
