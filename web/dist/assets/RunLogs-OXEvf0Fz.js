import{c as q,r as l,E as O,e as E,j as e,C as y,B as f,M as F,S as $,h as A,D as z,u as I,v as B,f as T,z as D,A as W,b}from"./index-Cr-3J4GK.js";/**
 * @license lucide-react v0.468.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const J=q("Archive",[["rect",{width:"20",height:"5",x:"2",y:"3",rx:"1",key:"1wp1u1"}],["path",{d:"M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8",key:"1s80jp"}],["path",{d:"M10 12h4",key:"a56b0p"}]]);function U({pid:a,cid:r,chapterNumber:d}){const[o,j]=l.useState([]),[_,h]=l.useState(""),[S,i]=l.useState(!1),[m,p]=l.useState("");l.useEffect(()=>{let t=!1;return j([]),h(""),i(!1),p(""),O.listCandidates(a,r).then(({candidates:x})=>{var g;t||(j(x),h(((g=x[0])==null?void 0:g.id)||""))}).catch(x=>{t||p(E(x))}),()=>{t=!0}},[a,r]);const c=o.find(t=>t.id===_);return m?e.jsx(y,{tone:"warn",title:"旧稿归档暂不可读",children:m}):o.length?e.jsxs(e.Fragment,{children:[e.jsx(f,{icon:e.jsx(J,{size:15}),onClick:()=>i(!0),children:"查看旧稿归档"}),e.jsxs(F,{open:S,onOpenChange:i,title:"旧稿归档",size:"xl",description:`第${d}章 · ${o.length} 份历史稿 · 只读`,footer:e.jsxs(e.Fragment,{children:[e.jsx(f,{icon:e.jsx(z,{size:15}),onClick:()=>A(`第${d}章-旧稿归档.md`,[...o].reverse().map(t=>`# ${t.stage_label} · ${t.id}

时间：${t.created_at}
模型：${t.model}
基线：章节 r${t.base_revision} / 世界 r${t.world_revision}

${t.content}`).join(`

---

`)),children:"导出旧稿"}),e.jsx(f,{onClick:()=>i(!1),children:"关闭归档"})]}),children:[e.jsx($,{"aria-label":"选择历史旧稿",value:_,onChange:t=>h(t.target.value),children:o.map(t=>e.jsxs("option",{value:t.id,children:[t.stage_label," · ",new Date(t.created_at).toLocaleString()]},t.id))}),c?e.jsxs("article",{"aria-label":"旧稿只读内容",children:[e.jsxs("p",{className:"v2-muted",children:[c.model," · ",c.mode," · 章节 r",c.base_revision," / 世界 r",c.world_revision]}),e.jsx("pre",{className:"v2-prose",children:c.content}),c.trace?e.jsxs("details",{children:[e.jsx("summary",{children:"历史输入与调用资料"}),e.jsx("h3",{children:"输入稿"}),e.jsx("pre",{className:"v2-prose",children:c.trace.input_content}),e.jsx("h3",{children:"调用指令"}),e.jsxs("pre",{className:"v2-prose",children:[c.trace.system_prompt,`

`,c.trace.request_prompt]})]}):null]}):null]})]}):null}function L(a){var d;if(/^srun[_-]/.test(a.run_id))return a.node_id==="voice"?"角色声线样本":"文风候选样本";const r=((d=D.find(o=>o.id===a.node_id))==null?void 0:d.name)||a.node_id;return a.system_prompt.startsWith("【上位答疑】")?`${r} · 上位答复`:a.output.trim().startsWith("【向上提问】")||/"kind"\s*:\s*"upstream_question"/.test(a.output)?`${r} · 向上提问`:a.prompt.includes("【本次上位答疑｜")?`${r} · 答疑后续写`:r}function G(){var C,k,w;const{project:a,chapter:r}=I(),[d,o]=l.useState("chapter"),[j,_]=l.useState(""),[h,S]=l.useState(""),[i,m]=l.useState([]),[p,c]=l.useState(""),[t,x]=l.useState(!1),[g,M]=l.useState(""),v=l.useRef(0),N=l.useCallback(async()=>{const s=++v.current;x(!0),c("");try{const u=await B.logs({project_id:d==="all"?"":(a==null?void 0:a.id)||"",chapter_id:d==="chapter"&&(r==null?void 0:r.id)||"",node_id:j,status:h});s===v.current&&m(u.logs)}catch(u){s===v.current&&c(E(u))}finally{s===v.current&&x(!1)}},[d,a==null?void 0:a.id,r==null?void 0:r.id,j,h]);l.useEffect(()=>(m([]),N(),()=>{v.current++}),[N]);const n=i.find(s=>s.id===g)||i[0],R=`# 运行日志（有限范围）

范围：当前筛选最近最多 500 条，本次 ${i.length} 条；不是全部历史日志。
记录时间：${((C=i[i.length-1])==null?void 0:C.created_at)||"无"} 至 ${((k=i[0])==null?void 0:k.created_at)||"无"}

---

`;return e.jsxs("main",{className:"v2-page","aria-label":"运行日志",children:[e.jsxs("div",{className:"v2-page-head",children:[e.jsxs("div",{children:[e.jsx("h1",{children:"运行日志"}),e.jsx("p",{children:"实际请求、输入版本、上游返回的推理内容、输出与失败原因。"})]}),e.jsxs("div",{className:"v2-actions",children:[e.jsx(f,{icon:e.jsx(T,{size:15}),disabled:t,onClick:()=>void N(),children:"刷新日志"}),e.jsx(f,{icon:e.jsx(z,{size:15}),disabled:t||!i.length,onClick:()=>A("六阶成文-运行日志.md",R+i.map(s=>{var u;return`# ${s.created_at} · ${s.node_id} · ${s.status}

运行：${s.run_id}
模型：${s.provider_name} / ${s.model}
输入稿：${(u=s.input_artifact_ids)==null?void 0:u.join(", ")}
耗时：${s.elapsed_seconds}秒

## 系统指令
${s.system_prompt}

## 输入
${s.prompt}

## 上游推理内容或摘要
${s.reasoning||"接口未返回"}

## 输出
${s.output}

## 错误
${s.error||"无"}
`}).join(`
---
`)),children:"导出筛选结果"})]})]}),e.jsxs("div",{className:"v2-log-filters",children:[e.jsxs($,{"aria-label":"日志范围",value:d,onChange:s=>o(s.target.value),children:[e.jsx("option",{value:"chapter",children:"当前章节"}),e.jsx("option",{value:"project",children:"当前作品"}),e.jsx("option",{value:"all",children:"全部作品"})]}),e.jsxs($,{"aria-label":"日志稿位",value:j,onChange:s=>{_(s.target.value),s.target.value&&!W.some(u=>u.id===s.target.value)&&d==="chapter"&&o(a?"project":"all")},children:[e.jsx("option",{value:"",children:"全部岗位"}),D.map(s=>e.jsx("option",{value:s.id,children:s.name},s.id))]}),e.jsxs($,{"aria-label":"日志状态",value:h,onChange:s=>S(s.target.value),children:[e.jsx("option",{value:"",children:"全部状态"}),["running","completed","failed","paused","cancelled"].map(s=>e.jsx("option",{value:s,children:b[s]},s))]}),e.jsxs("span",{className:"v2-muted",children:["当前筛选最近最多 500 条，本次 ",i.length," 条；导出仅含此范围"]})]}),a&&r?e.jsx("div",{className:"v2-actions",children:e.jsx(U,{pid:a.id,cid:r.id,chapterNumber:r.number},`${a.id}:${r.id}`)}):null,p?e.jsx(y,{tone:"error",title:"读取日志失败",children:p}):null,e.jsxs("div",{className:"v2-logs-grid",children:[e.jsx("section",{className:"v2-card v2-log-list","aria-label":"日志列表",children:i.length?i.map(s=>e.jsxs("button",{type:"button",className:`v2-log-item ${(n==null?void 0:n.id)===s.id?"is-active":""}`,onClick:()=>M(s.id),children:[e.jsxs("span",{children:[e.jsx("strong",{children:L(s)}),e.jsx("span",{className:`v2-state ${s.status}`,children:b[s.status]||s.status})]}),e.jsxs("small",{children:[s.provider_name," · ",s.model]}),e.jsxs("small",{children:[new Date(s.created_at).toLocaleString()," · ",Number(s.elapsed_seconds||0).toFixed(1)," 秒"]})]},s.id)):e.jsxs("div",{className:"v2-empty",role:"status",children:[e.jsx("h2",{children:t?"正在读取日志…":p?"日志暂时无法读取":"当前范围还没有记录"}),e.jsx("p",{children:t?"正在获取所选范围的实际运行记录。":p?"请检查后台连接后点击刷新日志。":"在六阶画布运行节点，或调整上方筛选范围。"})]})}),e.jsx("section",{className:"v2-card v2-log-detail",children:n?e.jsxs(e.Fragment,{children:[e.jsxs("h2",{children:[L(n)," · ",b[n.status]||n.status]}),e.jsxs("p",{className:"v2-muted v2-wrap",children:["运行 ",n.run_id,e.jsx("br",{}),"输入稿：",((w=n.input_artifact_ids)==null?void 0:w.join(" / "))||"作品规划与章计划",e.jsx("br",{}),"用量：",n.usage?JSON.stringify(n.usage):"上游未报告，不估造 token 和费用"]}),n.error?e.jsx(y,{tone:"error",title:"运行错误",children:n.error}):null,e.jsxs("details",{children:[e.jsx("summary",{children:"上游推理内容 / 摘要"}),e.jsx("pre",{className:"v2-prose",children:n.reasoning||"此日志没有上游提供的推理内容。"})]}),[["系统指令",n.system_prompt],["实际输入",n.prompt],["完整输出",n.output]].map(([s,u])=>e.jsxs("details",{open:s==="完整输出",children:[e.jsx("summary",{children:s}),e.jsx("pre",{className:"v2-prose",children:u||"（无）"})]},s))]}):e.jsx("p",{className:"v2-muted",children:"选择一条日志查看详情。"})})]})]})}export{G as RunLogs};
