export function safeLink(url) {
  try { const u = new URL(url); return ['http:', 'https:'].includes(u.protocol) ? u.href : null; } catch { return null; }
}

function escapedAt(text, index) {
  let start=index;
  while(text[start-1]==='\\')start--;
  return (index-start)%2!==0;
}

function codeSpanEnds(text) {
  const ends=new Map(), nextRun=new Map();
  for(const run of [...text.matchAll(/`+/g)].reverse()){
    const length=run[0].length;
    if(nextRun.has(length))ends.set(run.index,nextRun.get(length));
    nextRun.set(length,run.index+length);
  }
  return ends;
}

export function parseInline(text) {
  text=String(text);
  const tokens=[];
  const codeEnds=codeSpanEnds(text);

  let bold=null;
  let cursor=0;
  const pattern=/`+|!?\[[^\]]*\]\([^)]*\)|(?<!\*)\*\*(?!\*)/g;
  function appendText(end){
    if(end>cursor)(bold??tokens).push({type:'text',text:text.slice(cursor,end)});
  }
  for(let match; (match=pattern.exec(text)); ){
    const [token]=match;
    const start=match.index;
    const codeEnd=token[0]==='`'&&!escapedAt(text,start)?codeEnds.get(start):undefined;
    if(codeEnd!==undefined){
      appendText(start);
      cursor=start;
      appendText(codeEnd);
      cursor=pattern.lastIndex=codeEnd;
      continue;
    }
    if(token==='**'&&!escapedAt(text,start)){
      if(bold&&/\S/.test(text[start-1]||'')){
        appendText(start);
        tokens.push({type:'strong',children:bold});
        bold=null;
      }else if(!bold&&/\S/.test(text[pattern.lastIndex]||'')){
        appendText(start);
        bold=[];
      }else{
        continue;
      }
      cursor=pattern.lastIndex;
      continue;
    }
    const link=token.match(/^(!?)\[([^\]]*)\]\(([^)]*)\)$/);
    if(link){
      appendText(start);
      const href=link[1]?null:safeLink(link[3]);
      (bold??tokens).push(href
        ?{type:'link',children:parseInline(link[2]),href}
        :{type:'text',text:link[2]});
      cursor=pattern.lastIndex;
    }
  }
  appendText(text.length);
  return bold?tokens.concat({type:'text',text:'**'},bold):tokens;
}

const brackets = {'(':')','（':'）','[':']','［':'］','【':'】','{':'}','｛':'｝','《':'》','〈':'〉','〔':'〕'};
const quotes = {'“':'”','‘':'’','「':'」','『':'』','"':'"',"'":"'"};
const ordinals = '一二三四五六七八九十';
const circledOrdinals = '①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳';
const caveat = /^(?:\*\*)?(?:作者(?:特别|还|同时)?强调|(?:需要|值得)注意|(?:取证边界|局限(?:性)?)(?:\*\*)?[：:]|材料(?:存在|仍有)(?:多处)?(?:字幕与画面不一致|文字遮挡|拼写异常|不确定性|局限|限制|缺失))/;
const speculativeCaveat = /^作者对[^。！？；;\n]+等设想多为暗示性表述/;

function summaryBlocks(paragraph) {
  const text=paragraph.text;
  const markers=[];
  const limits=[];
  const closers=[];
  const quoteClosers=[];
  let code='';
  function readMarker(offset, separator) {
    const circled=circledOrdinals.indexOf(text[offset]||' ');
    const chinese=ordinals.indexOf(text[offset]||' ');
    if(markers.at(-1)?.offset===offset)return;
    if(circled>=0)markers.push({offset,ordinal:circled,separator,style:'circled'});
    else if(separator!=='\n'&&chinese>=0&&text[offset+1]==='是'&&offset+2<text.length){
      markers.push({offset,ordinal:chinese,separator,style:'chinese'});
    }
  }
  readMarker(text.length-text.trimStart().length,'');

  for(let index=0;index<text.length;index++){
    const char=text[index];
    if(char==='\\'){index++;continue;}
    if(char==='`'&&!quoteClosers.length){
      const run=text.slice(index).match(/^`+/)[0];
      if(!code||code===run)code=code?'':run;
      index+=run.length-1;
      continue;
    }
    if(code)continue;
    const contraction=/['’]/.test(char)&&/\w/.test(text[index-1]||'')&&/\w/.test(text[index+1]||'');
    const opensQuote=Object.hasOwn(quotes,char)&&!(char==="'"&&/\w/.test(text[index-1]||''));
    if(quoteClosers.length){
      if(contraction)continue;
      if(char===quoteClosers.at(-1))quoteClosers.pop();
      else if(opensQuote)quoteClosers.push(quotes[char]);
      continue;
    }
    if(opensQuote){
      quoteClosers.push(quotes[char]);
      continue;
    }
    if(Object.hasOwn(brackets,char)){
      closers.push(brackets[char]);
      continue;
    }
    if(char===closers.at(-1)){closers.pop();continue;}
    if(closers.length||!/[：:；;。！？\n]/.test(char))continue;

    const rest=text.slice(index+1);
    const next=rest.trimStart();
    const offset=index+1+rest.length-next.length;
    if(/[；;。！？]/.test(char)&&(caveat.test(next)||speculativeCaveat.test(next)))limits.push(offset);
    readMarker(offset,char);
  }

  const first=markers.findIndex(marker=>marker.ordinal===0&&(!marker.separator||/[：:]/.test(marker.separator)));
  if(first<0||!markers[first+1]||quoteClosers.length||code||closers.length)return [paragraph];
  const listEnd=limits.find(offset=>offset>markers[first+1].offset)??text.length;
  const entries=markers.slice(first).filter(marker=>marker.offset<listEnd);
  const style=entries[0].style;
  if(entries.length<2||entries.some((marker,index)=>marker.style!==style||marker.ordinal!==index||index>0&&/[：:]/.test(marker.separator)))return [paragraph];
  const intro=text.slice(0,entries[0].offset).trimEnd();
  const items=entries.map((marker,index)=>text.slice(marker.offset,entries[index+1]?.offset??listEnd).trimEnd());
  if(style==='circled'&&items.some(item=>!item.slice(1).replace(/[\s：:；;。！？、，,.!?]/g,'')))return [paragraph];
  const blocks=[];
  if(intro)blocks.push({type:'paragraph',text:intro});
  blocks.push({type:'list',ordered:false,...(style==='circled'?{marker:'circled'}:{}),items:items.map(text=>({text,children:[]}))});
  if(listEnd<text.length)blocks.push({type:'paragraph',text:text.slice(listEnd)});
  return blocks;
}

const listMarker = line => line.match(/^( *)([-*+]|(\d{1,9})[.)])\s+(.+)$/);
// Limit nested blocks to prevent hostile input exhausting the JavaScript stack.
const MAX_BLOCK_DEPTH=32;
function cells(line) {
  const text=line.trim(), parts=[];
  const closingRun=codeSpanEnds(text);
  let start=0;
  for(let i=0;i<text.length;i++){
    if(text[i]==='`'&&!escapedAt(text,i)){
      const end=closingRun.get(i);
      if(end!==undefined){i=end-1;continue;}
    }
    if(text[i]==='|'&&!escapedAt(text,i)){parts.push(text.slice(start,i));start=i+1;}
  }
  parts.push(text.slice(start));
  const framed=parts.length>1&&(parts[0]===''||parts.at(-1)==='');
  const delimited=parts.length>1;
  if(parts.length>1&&parts[0]==='')parts.shift();
  if(parts.length>1&&parts.at(-1)==='')parts.pop();
  return {framed,delimited,values:parts.map(part=>part.trim().replace(/(\\+)\|/g,(match,slashes)=>slashes.length%2?slashes.slice(1)+'|':match))};
}
function isTable(lines,i) {
  if(i+1>=lines.length||!lines[i].includes('|'))return false;
  const header=cells(lines[i]), separator=cells(lines[i+1]);
  return header.delimited&&header.values.length===separator.values.length&&separator.values.every(cell=>/^:?-{3,}:?$/.test(cell));
}

function readSplitTableRow(lines,start) {
  if(lines[start]!=='|')return null;
  const values=[];
  let next=start+1;
  while(next<lines.length){
    let valueIndex=next;
    while(valueIndex<lines.length&&!lines[valueIndex].trim())valueIndex++;
    if(valueIndex===lines.length)break;
    const line=lines[valueIndex];
    const cell=cells(line);
    if(cell.delimited||/^\s*(?:```|~~~|#{1,6}\s|>)/.test(line))break;
    let end=valueIndex+1;
    while(end<lines.length&&!lines[end].trim())end++;
    if(end===lines.length||!/^\s+\|[ \t]*$/.test(lines[end]))break;
    values.push(cell.values[0]);
    next=end+1;
  }
  return values.length?{values,next}:null;
}

function isSplitTableHeader(lines,row) {
  if(row.values.length<2||row.next>=lines.length)return false;
  const separator=cells(lines[row.next]);
  return separator.framed&&separator.values.length===row.values.length&&
    separator.values.every(value=>/^:?-{3,}:?$/.test(value));
}

function readSplitTable(lines,start) {
  const header=readSplitTableRow(lines,start);
  if(!header||!isSplitTableHeader(lines,header))return null;

  let next=header.next+1;
  let row=readSplitTableRow(lines,next);
  if(!row)return null;
  const rows=[header.values];
  let headerGroups;
  let columns=header.values.length;
  // The converter dropped the merged-cell widths. Restore only the layout
  // confirmed by the complete header signature of the published benchmark.
  if(header.values.join('|')==='Method|Embedding|Generation|Joint'&&
      row.values.join('|')==='ImageRet.|TextRet.|Math|VQA|OCR'&&!isSplitTableHeader(lines,row)){
    headerGroups=[
      {text:header.values[0],rowSpan:2,scope:'col'},
      {text:header.values[1],colSpan:2,scope:'colgroup'},
      {text:header.values[2],colSpan:3,scope:'colgroup'},
      {text:header.values[3],rowSpan:2,scope:'col'},
    ];
    rows[0]=row.values;
    columns=row.values.length+2;
    next=row.next;
    row=readSplitTableRow(lines,next);
  }
  // A row followed by a separator belongs to the next table.
  while(row&&!isSplitTableHeader(lines,row)){
    if(row.values.length!==columns)return null;
    rows.push(row.values);
    next=row.next;
    row=readSplitTableRow(lines,next);
  }
  if(rows.length<2)return null;
  return {block:{type:'table',rows,...(headerGroups&&{headerGroups})},next};
}
function readList(lines, start, indent, depth=0) {
  const first=listMarker(lines[start]);
  const ordered=!!first[3], items=[]; let i=start;
  while(i<lines.length){
    const marker=listMarker(lines[i]);
    if(!marker||marker[1].length!==indent||!!marker[3]!==ordered)break;
    const item={text:marker[4],children:[]}; i++;
    while(i<lines.length){
      let next=i;while(next<lines.length&&!lines[next].trim())next++;
      const child=listMarker(lines[next]||'');
      if(!child)break;
      if(child[1].length===indent&&!!child[3]===ordered){i=next;break;}
      if(child[1].length<=indent||depth>=MAX_BLOCK_DEPTH)break;
      const result=readList(lines,next,child[1].length,depth+1);item.children.push(result.block);i=result.next;
    }
    items.push(item);
  }
  return {block:{type:'list',ordered,start:ordered?Number(first[3]):undefined,items},next:i};
}
export function structuredSummaryBlocks(summary) {
  if (!summary || typeof summary.overview!=='string' || !summary.overview.trim() ||
      !Array.isArray(summary.key_points) || !summary.key_points.every(point=>typeof point==='string' && point.trim()) ||
      typeof summary.limitations!=='string') return null;
  const blocks=parseDocument(summary.overview);
  if (summary.key_points.length) {
    blocks.push({type:'list',ordered:false,items:summary.key_points.map(text=>({text,children:[]}))});
  }
  if (summary.limitations.trim()) blocks.push(...parseDocument(summary.limitations));
  return blocks;
}

export function parseDocument(value, {structureSummary=false, depth=0, repairSplitTables=false}={}) {
  const lines = String(value || '').replace(/\r\n?/g, '\n').split('\n');
  const blocks = []; let i = 0;
  const beginsBlock = index => /^(#{1,6}\s|```)/.test(lines[index])||/^\s*>/.test(lines[index])&&depth<MAX_BLOCK_DEPTH||!!listMarker(lines[index])||isTable(lines,index);
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^```/.test(line)) { const code=[]; i++; while(i<lines.length && !/^```/.test(lines[i])) code.push(lines[i++]); if(i<lines.length)i++; blocks.push({type:'code',text:code.join('\n')}); continue; }
    const heading = line.match(/^(#{1,6})\s+(.+)$/); if(heading) { blocks.push({type:'heading',level:heading[1].length,text:heading[2]}); i++; continue; }
    if(isTable(lines,i)) {
      const header=cells(line), rows=[header.values];
      i+=2;
      while(i<lines.length&&lines[i].trim()&&!beginsBlock(i)){
        const row=cells(lines[i]);
        if(!row.delimited||header.framed&&!row.framed||row.values.length!==header.values.length)break;
        rows.push(row.values);
        i++;
      }
      blocks.push({type:'table',rows});
      continue;
    }
    if(repairSplitTables&&line==='|'){
      const table=readSplitTable(lines,i);
      if(table){blocks.push(table.block);i=table.next;continue;}
    }
    if(/^\s*>/.test(line)&&depth<MAX_BLOCK_DEPTH) {const quoted=[];while(i<lines.length&&/^\s*>/.test(lines[i]))quoted.push(lines[i++].replace(/^\s*> ?/,''));blocks.push({type:'quote',blocks:parseDocument(quoted.join('\n'),{depth:depth+1})});continue;}
    const marker=listMarker(line);if(marker){const result=readList(lines,i,marker[1].length);blocks.push(result.block);i=result.next;continue;}
    const paragraph=[line]; i++; while(i<lines.length && lines[i].trim() && !beginsBlock(i)) paragraph.push(lines[i++]); blocks.push({type:'paragraph',text:paragraph.join('\n')});
  }
  return structureSummary?blocks.flatMap(block=>block.type==='paragraph'?summaryBlocks(block):[block]):blocks;
}
