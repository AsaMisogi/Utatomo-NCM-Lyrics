/* 导出窗口只管理格式和选区。快照与格式转换在原生端，切歌不会改变已选的句号或内容。 */
"use strict";
const exportDialog = $("exportDialog");
let exportLabels = [], exportTimed = false, exportBusy = false;
const formatHints = {
  lrc: "每句保留原时间标签，读音和译文附在同一行。",
  srt: "保留歌曲中的起止时间，可直接与原音轨对齐。",
  vtt: "保留歌曲中的起止时间，适合网页播放器。",
  md: "每句独立成段，适合放进笔记。",
  txt: "每句独立成段，使用 UTF-8 编码。",
  json: "保留所选字段，以及歌词已有的逐字时间。",
  png: "生成浅底练唱长图；超长歌词自动分成多张 PNG，保存为 ZIP。"
};
function updateExportForm() {
  const part = $("exportExcerpt").checked;
  $("exportRange").hidden = !part;
  const count = part ? Number($("exportLast").value) - Number($("exportFirst").value) + 1 : exportLabels.length;
  $("exportCount").textContent = exportBusy ? "正在准备文件…" : "已选 " + count + " 句";
  $("exportHint").textContent = (exportTimed ? "" : "无时间标签，不能导出同步歌词或字幕。") + formatHints[$("exportFormat").value];
  $("exportSave").disabled = exportBusy || !count;
  $("resetExportDir").disabled = exportBusy;
  for (const el of $("exportForm").querySelectorAll("input, select")) el.disabled = exportBusy;
}
function lyricExportEvent(kind, data) {
  if (kind === "exportLocation" || kind === "exportOpened") {
    $("exportDir").textContent = data.exportDir || "系统默认目录";
    $("resetExportDir").hidden = !data.hasExportDir;
    $("exportError").textContent = "";
    if (kind === "exportLocation" || exportDialog.open) return true;
  }
  if (kind === "exportOpened") {
    exportLabels = data.lines;
    exportTimed = data.timed;
    exportBusy = false;
    $("exportTrack").textContent = data.title + " · " + exportLabels.length + " 句";
    $("exportFormat").value = exportTimed ? "lrc" : "txt";
    for (const option of $("exportFormat").options) option.disabled = !exportTimed && ["lrc","srt","vtt"].includes(option.value);
    $("exportReading").value = $("rubyToggle").checked ? (state.romaji ? "both" : "kana") : (state.romaji ? "roman" : "none");
    $("exportTranslation").checked = $("translationToggle").checked;
    $("exportNotesChoice").hidden = !data.hasNotes;
    $("exportNotes").checked = false;
    $("exportSegments").checked = $("exportAll").checked = true;
    const start = Math.min(exportLabels.length, Math.max(1, state.active + 1));
    for (const id of ["exportFirst", "exportLast"]) {
      $(id).replaceChildren(...exportLabels.map((s, i) => new Option((i+1) + ". " + (s || "间奏"), i+1)));
      $(id).value = start;
    }
    $("exportError").textContent = "";
    updateExportForm(); showDialog(exportDialog);
  } else if (kind === "exportSaved") {
    exportDialog.close(); toast("已保存：" + data.name + (data.warning ? " · " + data.warning : ""));
  } else if (kind === "exportCancelled" || (kind === "error" && ["saveLyricExport","resetExportDir"].includes(data.operation))) {
    exportBusy = false;
    $("exportError").textContent = data.message || "";
    updateExportForm();
  } else return false;
  return true;
}
$("exportOpen").onclick = () => { if (!exportDialog.open) action("openLyricExport"); };
$("resetExportDir").onclick = () => action("resetExportDir");
exportDialog.addEventListener("close", () => {exportLabels = []; action("closeLyricExport");});
$("exportForm").onchange = event => {
  // 任选一端向外移动时保留另一端；交叉时收拢至同一句，始终允许单句导出。
  if (Number($("exportFirst").value) > Number($("exportLast").value)) {
    const movingStart = event.target.id === "exportFirst";
    $(movingStart ? "exportLast" : "exportFirst").value = event.target.value;
  }
  $("exportError").textContent = "";
  updateExportForm();
};
$("exportForm").onsubmit = event => {
  event.preventDefault();
  if (exportBusy) return;
  const part = $("exportExcerpt").checked;
  exportBusy = true; updateExportForm();
  action("saveLyricExport", {format: $("exportFormat").value, reading: $("exportReading").value,
    first: part ? Number($("exportFirst").value) : 1, last: part ? Number($("exportLast").value) : exportLabels.length,
    segments: $("exportSegments").checked, translation: $("exportTranslation").checked, notes: $("exportNotes").checked});
};
