/* 右键命中行、查词选中行和播放中的行是三个不同位置；编辑入口始终传明确的行号。 */
"use strict";
function openLineEditor(index, tab="text") {
  if (state.lines[index]) action("editSegments",{index,tab,generation:state.scoreGeneration});
}
$("correctWholeLine").onclick = () => {
  const index = state.tokenLine;
  if (!state.lines[index]) return;
  if ($("correctReading").value!==state.correctionToken?.reading &&
      !confirm("当前词的读音还未保存。放弃这项修改，转到整句编辑？"))return;
  $("correctDialog").close();
  openLineEditor(index);
};

let draftNotes = [];
function setEditorTab(notes) {
  $("lineTextTab").setAttribute("aria-pressed",String(!notes));
  $("lineNotesTab").setAttribute("aria-pressed",String(notes));
  $("lineTextFields").hidden = notes;
  $("lineNoteFields").hidden = !notes;
  $("resetSentence").hidden = notes;
}
$("lineTextTab").onclick = () => setEditorTab(false);
$("lineNotesTab").onclick = () => {setEditorTab(true); $("noteInput").focus();};
function loadNoteDraft(tags) {
  draftNotes = [...tags]; $("noteInput").value = ""; drawNoteDraft();
}
function drawNoteDraft() {
  $("lineNotesTab").textContent = "笔记标签" + (draftNotes.length ? " · "+draftNotes.length : "");
  $("noteDraft").replaceChildren(...draftNotes.map((text,i) => {
    const chip = document.createElement("span"), remove = document.createElement("button");
    chip.className = "note-chip"; chip.append(text);
    remove.type="button"; remove.textContent="×"; remove.setAttribute("aria-label","移除标签："+text);
    remove.onclick = () => {draftNotes.splice(i,1);drawNoteDraft();$("noteInput").focus();};
    chip.append(remove); return chip;
  }));
}
function commitPendingNote() {
  const text=$("noteInput").value.trim();
  if(!text) return true;
  if(!draftNotes.includes(text) && draftNotes.length>=16){
    setEditorTab(true);$("segmentError").textContent="每句最多 16 个标签，请先移除一个。";$("noteInput").focus();return false;
  }
  if(!draftNotes.includes(text)) draftNotes.push(text);
  $("noteInput").value="";$("segmentError").textContent="";drawNoteDraft();return true;
}
$("noteAdd").onclick=()=>{commitPendingNote();$("noteInput").focus();};
$("noteInput").addEventListener("keydown",e=>{
  if(e.key==="Enter" && !e.isComposing && e.keyCode!==229){e.preventDefault();commitPendingNote();}
});

const lineMenu=$("lineMenu"),noteTip=$("noteTip");
let menuRow=null, tipAnchor=null, hideTimer=0;
function placePanel(panel,x,y) {
  // 两个浮层都在浏览器顶层内定位；窗口右下角亦完整可见，不被歌词滚动区裁掉。
  panel.style.left=Math.max(6,Math.min(x,innerWidth-panel.offsetWidth-6))+"px";
  panel.style.top=Math.max(6,Math.min(y,innerHeight-panel.offsetHeight-6))+"px";
}
function hideNoteTip(){
  clearTimeout(hideTimer);noteTip.hidePopover();tipAnchor=null;
}
function closeLineTools(){
  lineMenu.hidePopover();hideNoteTip();
}
function tagChip(text){
  const span=document.createElement("span");span.className="note-chip";span.textContent=text;return span;
}
function showNoteTip(button,tags){
  clearTimeout(hideTimer);
  if(!$("compactNotes").checked || lineMenu.matches(":popover-open"))return;
  tipAnchor=button;
  noteTip.replaceChildren(...tags.map(tagChip));
  noteTip.showPopover();
  const r=button.getBoundingClientRect();
  placePanel(noteTip,r.left,r.bottom+noteTip.offsetHeight+6<=innerHeight?r.bottom+4:r.top-noteTip.offsetHeight-4);
}
const deferTipClose=()=>{clearTimeout(hideTimer);hideTimer=setTimeout(hideNoteTip,160);};
noteTip.onpointerenter=()=>clearTimeout(hideTimer);
noteTip.onpointerleave=deferTipClose;
function drawLineNotes(row,line){
  row.querySelector(".line-notes")?.remove();
  const tags=line.segments?.notes;
  if(!tags?.length)return;
  const button=document.createElement("button");
  button.className="line-notes";button.type="button";
  button.setAttribute("aria-label","编辑本句笔记："+tags.join("；"));
  // SVG 来自本地固定符号；用户文字只作为文本节点，既不解释 HTML，也不参与歌词计时。
  button.innerHTML='<svg aria-hidden="true"><use href="#i-note"/></svg>';
  for(const text of tags)button.append(tagChip(text));
  button.onclick=e=>{e.stopPropagation();hideNoteTip();openLineEditor(Number(row.dataset.index),"notes");};
  button.onpointerenter=button.onfocus=()=>showNoteTip(button,tags);
  button.onpointerleave=button.onblur=deferTipClose;
  if($("notePosition").value==="above")row.prepend(button);else row.append(button);
}
function applyNotePrefs(){
  hideNoteTip(); document.body.classList.toggle("compact-notes",$("compactNotes").checked);
  for(const row of lyricRows){
    const button=row.querySelector(".line-notes");if(!button)continue;
    if($("notePosition").value==="above")row.prepend(button);else row.append(button);
  }
}
applyNotePrefs();
for(const id of ["compactNotes","notePosition"])$(id).onchange=()=>{applyNotePrefs();savePreferences();};

function openLineMenu(row,x,y){
  const index=Number(row.dataset.index),line=state.lines[index];if(!line)return;
  hideNoteTip();menuRow=row;
  $("lineMenuTitle").textContent="第 "+(index+1)+" 句 · "+(line.text || "间奏");
  const timed=line.start!==null && state.canSeek;
  for(const key of ["play","loop"])lineMenu.querySelector('[data-line-action="'+key+'"]').hidden=!timed;
  lineMenu.querySelector('[data-line-action="copy"]').disabled=!line.text;
  lineMenu.showPopover();placePanel(lineMenu,x,y);
  lineMenu.querySelector("button").focus({preventScroll:true});
}
$("lyrics").addEventListener("contextmenu",e=>{
  const row=e.target.closest(".lyric-line");if(!row)return;
  e.preventDefault();
  const r=row.getBoundingClientRect();
  openLineMenu(row,e.clientX || r.left+12,e.clientY || r.top+12);
});
$("lyrics").addEventListener("keydown",e=>{
  if(e.key==="ContextMenu" || (e.key==="F10" && e.shiftKey)){
    const row=e.target.closest(".lyric-line");if(!row)return;
    e.preventDefault();const r=row.getBoundingClientRect();openLineMenu(row,r.left+12,r.top+12);
  }
});
lineMenu.onclick=e=>{
  const key=e.target.closest("button")?.dataset.lineAction;
  if(!key || !menuRow?.isConnected)return;
  const index=Number(menuRow.dataset.index),line=state.lines[index];
  lineMenu.hidePopover();menuRow.focus({preventScroll:true});
  if(key==="edit" || key==="notes")openLineEditor(index,key==="notes"?"notes":"text");
  if(key==="copy")action("copyLyric",{index,generation:state.scoreGeneration});
  if(key==="play")action("seekAndPlay",Math.max(0,Math.min(state.duration,line.start+state.offset)));
  if(key==="loop")action("loop",[Math.max(0,line.start+state.offset),Math.min(state.duration,lineEnd(index)+state.offset)]);
};
lineMenu.onkeydown=e=>{
  if(["Escape","Tab"].includes(e.key)){
    lineMenu.hidePopover();menuRow?.focus({preventScroll:true});if(e.key==="Escape")e.preventDefault();return;
  }
  const items=[...lineMenu.querySelectorAll("button:not([hidden]):not(:disabled)")];
  const i=items.indexOf(document.activeElement),n=items.length;
  const next={ArrowDown:(i+1)%n,ArrowUp:(i+n-1)%n,Home:0,End:n-1}[e.key];
  if(next!==undefined){e.preventDefault();items[next].focus();}
};
document.addEventListener("keydown",e=>{if(e.key==="Escape" && tipAnchor)hideNoteTip();});
$("lyricViewport").addEventListener("scroll",()=>{if(tipAnchor)hideNoteTip();},{passive:true});
window.addEventListener("resize",closeLineTools);
