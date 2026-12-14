// 设置由原生端确认后回显；托盘菜单的修改也走同一事件，不维护两套开关状态。
let desktopPrefs={}, segmentGeneration=0;
function drawSegments(row,line){
  // 整句唱法没有可靠的词界。各自只替代同一轨的自动读音，不按斜线猜词长。
  const original=row.querySelector('.lyric-original'), ruby=$('rubyToggle').checked;
  const kana=ruby && line.segments?.kana, roman=state.romaji && line.segments?.roman;
  row.classList.toggle('manual-reading',!!kana);
  row.classList.toggle('manual-roman',!!roman);
  row.querySelectorAll('.segment-strip').forEach(strip=>strip.remove());
  for(const [text,below] of [[kana,false],[roman,ruby]]){
    if(!text)continue;
    const strip=document.createElement('div');
    strip.className='segment-strip'+(below?' segment-below':'');
    text.split('/').forEach((part,i)=>{
      if(i){const mark=document.createElement('span');mark.className='reading-cut';mark.textContent=' / ';strip.append(mark);}
      strip.append(part.trim());
    });
    if(below) original.after(strip); else original.before(strip);
  }
}
function practiceEvent(kind,data){
  if(kind==='desktop'){
    desktopPrefs=data;
    showAlignment(data.align||'center');
    const box=$('deskSwatch');
    box.style.backgroundColor=data.paper+Math.round(255*data.opacity/100).toString(16).padStart(2,'0');
    box.classList.toggle('has-shadow',!!data.shadow);
    box.style.fontSize=data.size+'px';
    $('previewInk').style.color=data.ink;$('previewInk').firstElementChild.style.color=data.highlight;
    $('previewNote').style.color=data.note;$('previewTrans').style.color=data.trans;
    // 有原文时逐组上标；只选注音时保留独立读音，预览与浮窗使用相同的层次。
    $('previewNote').textContent=data.roman?'asa no hikari':'あさ の ひかり';
    const notes=$('previewInk').querySelectorAll('rt');
    notes.forEach((el,i)=>{el.textContent=(data.roman?['asa','hikari']:['あさ','ひかり'])[i];el.style.color=data.note;el.hidden=!data.reading;});
    $('previewInk').hidden=!data.original;$('previewNote').hidden=!data.reading||data.original;$('previewTrans').hidden=!data.translation;
    for(const el of document.querySelectorAll('[data-desk]')){
      const v=data[el.dataset.desk]; if(el.type==='checkbox')el.checked=v;else el.value=v;
    }
    $('desktopQuick').setAttribute('aria-pressed',String(data.enabled));$('deskSize').textContent=data.size+' px';$('deskOpacity').textContent=data.opacity+'%';
  }else if(kind==='backupNotice' || (kind==='error' && ['backupImport','backupExport'].includes(data.operation))){
    $('backupFeedback').textContent=data.message;
  }else if(kind==='restoreDisplay'){
    localStorage.setItem('utatomo-display',JSON.stringify(data));
    // 等后端清除一次性恢复标记再刷新，避免重复恢复或重复连接。
    backend.action('displayRestored','null',()=>location.reload());
  }else if(kind==='pasteAccepted'){
    $('pasteDialog').close();$('toolsDialog').close();$('pasteText').value='';
  }else if(kind==='segmentEditor'){
    if($('segmentDialog').open)return true;
    segmentGeneration=data.generation;
    $('segmentLine').replaceChildren(...state.lines.map((l,i)=>new Option(`${i+1}. ${l.text}`,i)));
    $('segmentLine').value=data.index??Math.max(0,state.active);
    editMode='words';
    fillSegment(data.picked);
    setEditorTab(data.tab==='notes'?'notes':'words');
    showDialog($('segmentDialog'));
    if(data.tab==='notes') $('noteInput').focus();
    else {wordEditor.reveal(); $('correctReading').focus(); $('correctReading').select();}
  }else if(kind==='segmentsSaved'){
    if(state.lines[data.index]){
      const row=lyricRows[data.index],line=data.line;
      state.lines[data.index]=line;
      const original=row.querySelector('.lyric-original');
      original.replaceChildren();appendLineTokens(original,line);
      if(!line.text) original.textContent='· · ·';
      drawSegments(row,line);drawLineNotes(row,line);
      row.setAttribute('aria-label',(line.start===null?'':time(line.start)+' ')+(line.text || '间奏'));
      if(state.tokenLine===data.index){
        // 只在原本从查词进入时重选编辑后的词，不向在线词典额外发送用户修改的歌词。
        const span=original.querySelectorAll('.token')[data.picked];
        if(span?.lyricToken.language && state.dict && state.token?.text===span.lyricToken.text){
          span.classList.add('looked-up');
          state.token=span.lyricToken;
          state.tokenIndex=data.picked;
          $('dictReading').textContent=dictionaryReading(state.token);
          $('dictSource').textContent=state.token.source;
        }else{
          state.token=null;state.tokenLine=-1;$('dictEmpty').hidden=false;$('dictContent').hidden=true;
        }
      }
      activeTokens=Array.from(lyricRows[state.active]?.querySelectorAll('.token-base')||[]);
      updateHighlight(estimatedPosition());
    }
    setSaving(false);
    $('segmentDialog').close();toast('本句已保存');
  }else if(kind==='error' && ['pasteLyrics','saveSegments'].includes(data.operation)){
    if(Number.isInteger(data.retryGeneration))segmentGeneration=data.retryGeneration;
    setSaving(false);
    $(data.operation==='pasteLyrics'?'pasteError':'segmentError').textContent=data.message;
  }else return false;
  return true;
}
// 笔记与两种编辑模式共用。切到笔记不会改变上一个编辑模式，也不会把整句读音
// 自动填入逐词稿；切换两种模式可以对照，若两边都改过则保存前明确询问。
let cutField=$('segmentOriginal'), autoReadings={}, restored=false, editMode='words';
let originalDraft, editingIndex;
const sentenceInputs=[['segmentKana','kana'],['segmentRoman','roman']];
const wholeDraft=()=>JSON.stringify(Array.from(document.querySelectorAll('#lineTextFields input'),el=>el.value));
function setSaving(busy){
  $('saveReading').disabled=busy;
  $('saveReading').textContent=busy?'正在保存…':'保存本句';
  $('segmentForm').inert=busy;
}
function setEditorTab(mode){
  if(mode!=='notes')editMode=mode;
  for(const [key,name] of [['words','Word'],['text','Text'],['notes','Notes']]){
    $('line'+name+'Tab').setAttribute('aria-pressed',String(mode===key));
    $('line'+(name==='Notes'?'Note':name)+'Fields').hidden=mode!==key;
  }
  $('resetSentence').hidden=mode==='notes';
  if(mode==='words')wordEditor.reveal();
}
$('lineWordTab').onclick=()=>setEditorTab('words');
$('lineTextTab').onclick=()=>setEditorTab('text');
$('lineNotesTab').onclick=()=>{setEditorTab('notes');$('noteInput').focus();};
function fillSegment(picked){
  editingIndex=Number($('segmentLine').value);
  const line=state.lines[editingIndex];if(!line)return;
  restored=false;
  loadEditors(line,picked);
  loadNoteDraft(line.segments?.notes || []);
  setSaving(false);
}
function loadEditors(line,picked){
  wordEditor.load(line,picked);
  cutField=$('segmentOriginal');
  cutField.value=line.segments?.original||line.text;
  for(const [id,key] of sentenceInputs){
    const el=$(id);
    autoReadings[key]=displayTokens(line).map(t=>{
      if(key==='roman' && t.language==='ja'){
        if(t.romaji)return t.romaji;
        if(/^[っッｯ]+$/u.test(t.reading||t.text))return '';
      }
      return t.reading || t.text;
    }).join('');
    el.value=line.segments?.[key]||autoReadings[key];
  }
  originalDraft=wholeDraft();
  $('segmentError').textContent='';
}
for(const el of document.querySelectorAll('#lineTextFields input'))el.onfocus=()=>cutField=el;
$('insertCut').onclick=()=>{
  const pos=cutField.selectionStart;
  if(pos===0||pos===cutField.value.length||cutField.value.slice(pos-1,pos+1).includes('/')){
    $('segmentError').textContent='请把光标放在两个音节或文字之间。';cutField.focus();return;
  }
  cutField.setRangeText('/',pos,pos,'end');cutField.focus();$('segmentError').textContent='';
};
$('resetSentence').onclick=()=>{
  const line=state.lines[editingIndex];
  loadEditors({...(line.editSource||line), segments:{}, breaks:[]});
  restored=true;
  $('segmentError').textContent='保存后恢复原文和自动注音，笔记保留。';
};
for(const button of document.querySelectorAll('[data-pref]'))button.onclick=()=>{
  for(const tab of document.querySelectorAll('[data-pref]')){
    const current=tab===button;tab.setAttribute('aria-pressed',String(current));$('pref-'+tab.dataset.pref).hidden=!current;
  }
  document.querySelector('.pref-body').scrollTop=0;
};
$('desktopQuick').onclick=()=>action('desktopOption',['enabled',!desktopPrefs.enabled]);
for(const el of document.querySelectorAll('[data-desk]'))el.onchange=()=>action('desktopOption',[el.dataset.desk,el.type==='checkbox'?el.checked:el.type==='range'?Number(el.value):el.value]);
$('backupExport').onclick=()=>action('backupExport',JSON.parse(localStorage.getItem('utatomo-display')||'{}'));
$('backupImport').onclick=()=>action('backupImport');
$('pasteOpen').onclick=()=>{$('pasteError').textContent='';showDialog($('pasteDialog'));$('pasteText').focus();};
$('pasteForm').onsubmit=e=>{e.preventDefault();action('pasteLyrics',$('pasteText').value);};
$('segmentsOpen').onclick=()=>{if(state.lines.length)openLineEditor(Math.max(0,state.active));else toast('请先导入或播放有歌词的歌曲。',true);};
function hasChanges(){
  return restored || wholeDraft()!==originalDraft || wordEditor.changed() ||
    $('noteInput').value.trim() || JSON.stringify(draftNotes)!==JSON.stringify(state.lines[editingIndex]?.segments?.notes||[]);
}
$('segmentLine').onchange=()=>{
  if(hasChanges() && !confirm('本句还有未保存的修改。放弃修改并切换歌词行？')){
    $('segmentLine').value=editingIndex;return;
  }
  fillSegment();
};
// 兼容没有 dialog.requestClose() 的旧版 Qt WebEngine；Esc 和关闭按钮共用一次判断。
const discardLineDraft=()=>!$('saveReading').disabled && (!hasChanges() || confirm('放弃本句未保存的修改？'));
$('segmentDialog').addEventListener('cancel',e=>{if(!discardLineDraft())e.preventDefault();});
$('segmentDialog').querySelector('.close-dialog').onclick=()=>{if(discardLineDraft())$('segmentDialog').close();};
$('segmentForm').onsubmit=e=>{
  e.preventDefault();
  const idx=Number($('segmentLine').value),line=state.lines[idx];
  if(!line || $('saveReading').disabled || !commitPendingNote())return;
  const wordsChanged=wordEditor.changed(), wholeChanged=wholeDraft()!==originalDraft;
  if(wordsChanged && wholeChanged && !confirm('两种模式都改过。只保存'+(editMode==='words'?'逐词':'整句')+'编辑和笔记，放弃另一份修改？'))return;
  const saved=restored?{}:(line.segments||{});
  let fields=saved;
  if(wordsChanged && (!wholeChanged || editMode==='words')){
    fields=wordEditor.fields();
  }else if(wholeChanged){
    const original=$('segmentOriginal').value;
    fields={original,clearText:!original.trim()};
    // 没有改动文字时，切换整句显示或只标记换气都不应破坏查词的分词边界。
    if(saved.parts && original.replaceAll('/','')===line.text){
      fields.parts=saved.parts;fields.readingSystem=saved.readingSystem;
      fields.cuts=[];let cursor=0;
      for(const ch of original){if(ch==='/')fields.cuts.push(cursor);else cursor++;}
    }
    for(const [id,key] of sentenceInputs){
      const v=$(id).value;
      fields[key]=!saved[key] && v===autoReadings[key]?'':v;
    }
  }
  setSaving(true);
  action('saveSegments',{index:idx,generation:segmentGeneration,...fields,notes:[...draftNotes],picked:wordEditor.picked});
};

// 同一设置驱动主谱面与原生浮窗。水平对齐不改变纵向跟随模式，也不重置播放时钟。
const alignmentNames={center:'居中',left:'居左',right:'居右'};
function showAlignment(value){
  document.body.dataset.align=value;
  $('alignment').querySelector('span').textContent=alignmentNames[value];
  $('alignment').setAttribute('aria-label','歌词'+alignmentNames[value]+'，点击切换');
}
$('alignment').onclick=()=>{
  const keys=Object.keys(alignmentNames);
  const next=keys[(keys.indexOf(document.body.dataset.align||'center')+1)%keys.length];
  action('desktopOption',['align',next]);
};

$('importPopover').addEventListener('click',()=>{$('importPopover').hidePopover();});
$('importMenu').onclick=()=>{
  const r=$('importMenu').getBoundingClientRect();
  Object.assign($('importPopover').style,{top:r.bottom+5+'px',left:Math.min(r.left,innerWidth-210)+'px'});
};
