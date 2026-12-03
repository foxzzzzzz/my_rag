import React, {useEffect, useId, useLayoutEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';

const selects = [
  {id:'kind', label:'类型', options:[['','全部类型'], ['html','网页'], ['video','视频'], ['douyin_album','图文']]},
  {id:'review', label:'审核', options:[['','全部状态'], ['pending','待审核'], ['approve','已批准'], ['rework','返工'], ['reject','拒绝']]}
];

export function LibraryFilters({filters, filter, onResetFilters, children}) {
  const prefix = useId();
  const triggers = useRef({});
  const options = useRef(null);
  const [menu, setMenu] = useState(null);
  const openSelect = selects.find(select=>select.id===menu?.id);
  const optionId = (id, index) => `${prefix}-${id}-${index}`;

  useEffect(()=>{
    if(!openSelect) return;
    function dismiss(event) {
      if(!Object.values(triggers.current).some(trigger=>trigger?.contains(event.target)) &&
        !options.current?.contains(event.target)) setMenu(null);
    }
    document.addEventListener('click', dismiss);
    return ()=>document.removeEventListener('click', dismiss);
  },[openSelect]);

  useLayoutEffect(()=>{
    if(!openSelect) return;
    const trigger = triggers.current[openSelect.id];
    const list = options.current;
    if(!trigger || !list) return;
    const controls = trigger.closest('.list-page-controls');
    const gap = parseFloat(getComputedStyle(trigger).getPropertyValue('--library-filter-gap')) || 0;
    function place(event) {
      if(event?.target===list) return;
      const rect = trigger.getBoundingClientRect();
      const clip = controls?.getBoundingClientRect();
      if(!rect.height || (clip && (rect.bottom <= clip.top || rect.top >= clip.bottom))) {
        setMenu(null);
        return;
      }
      const above = rect.top - gap;
      const below = document.documentElement.clientHeight - rect.bottom - gap;
      const height = list.scrollHeight + list.offsetHeight - list.clientHeight;
      const openAbove = below < height && above > below;
      Object.assign(list.style, {
        left:`${rect.left}px`, width:`${rect.width}px`,
        top:openAbove ? 'auto' : `${rect.bottom + gap}px`,
        bottom:openAbove ? `${window.innerHeight - above}px` : 'auto',
        maxHeight:`${Math.max(0, openAbove ? above : below)}px`,
      });
    }
    place();
    const anchorObserver = new ResizeObserver(()=>place());
    anchorObserver.observe(trigger);
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return ()=>{
      anchorObserver.disconnect();
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  },[openSelect]);

  useLayoutEffect(()=>{
    const list = options.current;
    const option = list?.querySelector('[data-active="true"]');
    if(!option) return;
    const top = option.offsetTop;
    const bottom = top + option.offsetHeight;
    if(top < list.scrollTop) list.scrollTop = top;
    else if(bottom > list.scrollTop + list.clientHeight) list.scrollTop = bottom - list.clientHeight;
  },[menu]);

  function selectOption(select, index) {
    const value = select.options[index][0];
    if(value!==filters[select.id]) filter(select.id, value);
    setMenu(null);
  }

  function onKeyDown(event, select, selectedIndex) {
    const expanded = menu?.id===select.id;
    const last = select.options.length - 1;
    if(event.key==='Tab') {
      if(expanded) selectOption(select, menu.index);
      return;
    }
    if(expanded && event.key==='Escape') {
      event.preventDefault();
      setMenu(null);
      return;
    }
    if(event.key==='F4' || (event.altKey && ['ArrowDown','ArrowUp'].includes(event.key))) {
      event.preventDefault();
      if(expanded) selectOption(select, menu.index);
      else if(event.key!=='ArrowUp') setMenu({id:select.id,index:selectedIndex});
      return;
    }
    if(event.key==='Enter' || event.key===' ') {
      event.preventDefault();
      if(expanded) selectOption(select, menu.index);
      else setMenu({id:select.id,index:selectedIndex});
      return;
    }
    let index = expanded ? menu.index : selectedIndex;
    switch(event.key) {
      case 'ArrowDown': index=Math.min(index+1,last); break;
      case 'ArrowUp': index=Math.max(index-1,0); break;
      case 'Home': index=0; break;
      case 'End': index=last; break;
      default: return;
    }
    event.preventDefault();
    if(expanded) setMenu({id:select.id,index});
    else selectOption(select,index);
  }

  return <div className="library-filters">
    <div className="toolbar">
      <label className="search"><span className="library-visually-hidden">查找</span><input value={filters.q} placeholder="搜索标题或文件名" onChange={event=>filter('q',event.target.value)}/></label>
      {selects.map(select=>{
        const id = `${prefix}-${select.id}`;
        const selectedIndex = Math.max(0, select.options.findIndex(([value])=>value===filters[select.id]));
        const expanded = menu?.id===select.id;
        return <button key={select.id} ref={node=>{triggers.current[select.id]=node;}} className="library-filter-trigger" type="button" role="combobox"
          aria-labelledby={`${id}-label ${id}-value`} aria-expanded={expanded}
          aria-controls={expanded ? `${id}-options` : undefined}
          aria-activedescendant={expanded ? optionId(select.id, menu.index) : undefined}
          onClick={()=>setMenu(expanded ? null : {id:select.id,index:selectedIndex})}
          onKeyDown={event=>onKeyDown(event,select,selectedIndex)}>
          <span id={`${id}-label`}>{select.label}</span>
          <span className="library-filter-value" id={`${id}-value`}>{select.options[selectedIndex][1]}</span>
          <span className="library-filter-chevron" aria-hidden="true"/>
        </button>;
      })}
      <button className="library-clear-filters" type="button" onClick={()=>{setMenu(null);onResetFilters();}}>清空筛选</button>
    </div>
    {children}
    {openSelect && createPortal(<ul ref={options} className="library-filter-options" id={`${prefix}-${openSelect.id}-options`}
      role="listbox" aria-labelledby={`${prefix}-${openSelect.id}-label`}>
      {openSelect.options.map(([value, label],index)=><li key={value} id={optionId(openSelect.id,index)} role="option"
        aria-selected={value===filters[openSelect.id]} data-active={menu.index===index}
        onMouseDown={event=>event.preventDefault()} onClick={()=>selectOption(openSelect,index)}>{label}</li>)}
    </ul>, document.body)}
  </div>;
}
