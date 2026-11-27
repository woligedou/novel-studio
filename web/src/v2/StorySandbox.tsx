import {useEffect, useState} from 'react'
import {Check, GitBranch, Play, Plus} from 'lucide-react'
import {Button, Input, Select, Textarea} from '../components/ui'
import type {Chapter, Character} from '../types'
import {request} from './api'
import {errorMessage} from '../api'

interface Branch {
  id:string; title:string; cast:string[]; revision:number; adopted:number
  events:{actor:string; action:string; text:string; status:string}[]
}

export function StorySandbox({pid, chapters, people}:{pid:string; chapters:Chapter[]; people:Character[]}) {
  const [branches,setBranches]=useState<Branch[]>([]), [selected,select]=useState('')
  const [title,setTitle]=useState(''), [cid,setCid]=useState(''), [cast,setCast]=useState<string[]>([])
  const [actor,setActor]=useState(''), [note,setNote]=useState(''), [scene,setScene]=useState(0), [at,setAt]=useState(0)
  const [busy,setBusy]=useState(false), [error,setError]=useState('')
  const base='/projects/'+encodeURIComponent(pid)+'/sandbox', branch=branches.find(b=>b.id===selected)
  const name=(id:string)=>people.find(p=>p.id===id)?.name || id
  useEffect(()=>{let active=true; void request<{branches:Branch[]}>(base).then(v=>{if(active)setBranches(v.branches)}).catch(e=>{if(active)setError(errorMessage(e))});return()=>{active=false}},[base])
  async function post(suffix:string, body:object) {
    setBusy(true);setError('')
    try {const b=await request<Branch>(base+suffix,'POST',body);setBranches(old=>[b,...old.filter(x=>x.id!==b.id)]);select(b.id);setAt(b.events.length);setNote('')}
    catch(e){setError(errorMessage(e))}finally{setBusy(false)}
  }
  const change=(action:string)=>branch && post('/'+branch.id+'/events',{action,actor:actor||branch.cast[0],text:note,request_id:crypto.randomUUID(),expected_revision:branch.revision})
  return <details><summary>人物剧情沙盘</summary><fieldset disabled={busy}>
    <label>推演分支<Select value={selected} onChange={e=>{select(e.target.value);setActor('');setAt(0)}}><option value="">建立新场景</option>{branches.map(b=><option key={b.id} value={b.id}>{b.title}{b.adopted?' · 已采用':''}</option>)}</Select></label>
    {!branch ? <><label>场景<Input value={title} maxLength={120} onChange={e=>setTitle(e.target.value)}/></label>
      <label>起点章节<Select value={cid} onChange={e=>setCid(e.target.value)}><option value="">选择章节</option>{chapters.map(c=><option key={c.id} value={c.id}>{c.number} · {c.title}</option>)}</Select></label>
      <label>场景序号<Input type="number" min={0} max={100000} value={scene} onChange={e=>setScene(Number(e.target.value))}/></label>
      <fieldset><legend>在场人物</legend>{people.map(p=><label key={p.id}><input type="checkbox" checked={cast.includes(p.id)} onChange={e=>setCast(old=>e.target.checked?[...old,p.id]:old.filter(x=>x!==p.id))}/>{p.name}</label>)}</fieldset>
      <Button icon={<Plus size={15}/>} disabled={!title.trim()||!cid||!cast.length} onClick={()=>void post('',{title,chapter_id:cid,scene,cast})}>建立推演</Button></>:
      <><ol>{branch.events.map((e,i)=><li key={i}>{name(e.actor)} {e.text || (e.action==='adopt'?'作者采用':e.status)}</li>)}</ol>
      {!branch.adopted && <><label>行动人物<Select value={actor||branch.cast[0]} onChange={e=>setActor(e.target.value)}>{branch.cast.map(id=><option key={id} value={id}>{name(id)}</option>)}</Select></label>
      <label>场内公开行动<Textarea value={note} maxLength={4000} onChange={e=>setNote(e.target.value)}/></label>
      <Button icon={<Plus size={15}/>} disabled={!note.trim()} onClick={()=>void change('inject')}>记录作者行动</Button>
      <Button icon={<Play size={15}/>} onClick={()=>void change('simulate')}>推演一步</Button>
      <Button icon={<Check size={15}/>} disabled={!branch.events.length} onClick={()=>void change('adopt')}>采用为规划参考</Button></>}
      <label>从第几步后另开分支<Input type="number" min={0} max={branch.events.length} value={at} onChange={e=>setAt(Number(e.target.value))}/></label>
      <Button icon={<GitBranch size={15}/>} onClick={()=>void post('',{title:branch.title.slice(0,108)+' · 分支',parent_id:branch.id,fork_at:at})}>建立分支</Button></>}
    {error&&<p role="alert">{error}</p>}
  </fieldset></details>
}
