import{c as x}from"./index-DOk9KWKS.js";/**
 * @license lucide-react v0.468.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const $=x("ArrowRight",[["path",{d:"M5 12h14",key:"1ays0h"}],["path",{d:"m12 5 7 7-7 7",key:"xquz4c"}]]);/**
 * @license lucide-react v0.468.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const y=x("Play",[["polygon",{points:"6 3 20 12 6 21 6 3",key:"1oa8hb"}]]);/**
 * @license lucide-react v0.468.0 - ISC
 *
 * This source code is licensed under the ISC license.
 * See the LICENSE file in the root directory of this source tree.
 */const q=x("Square",[["rect",{width:"18",height:"18",x:"3",y:"3",rx:"2",key:"afitv7"}]]);function S(g,m){const r=[];let n,i,a=0;const e=()=>{n&&r.push({...n,text:n.text.replace(/\r?\n$/,"")}),n=void 0},l=(t,s)=>{n||(n={start:a,kind:s,text:""}),n.text+=t};for(const t of g.match(/[^\n]*(?:\n|$)/g)||[]){if(!t)continue;const s=t.replace(/\r?\n$/,""),c=s.trim(),h=t.endsWith(`
`)||!m,o=/^ {0,3}(`{3,}|~{3,})(.*)$/.exec(s);if(i)l(t,"code"),h&&o&&o[1][0]===i.marker&&o[1].length>=i.length&&!o[2].trim()&&(e(),i=void 0);else if(h&&o)e(),i={marker:o[1][0],length:o[1].length},l(t,"code");else if(!c&&h)e();else if(!h)l(t,"paragraph");else if(/^(?:-{3,}|\*{3,}|_{3,}|={3,}|─{3,}|━{3,}|(?:-[ \t]+){2,}-|(?:\*[ \t]+){2,}\*|(?:_[ \t]+){2,}_)$/.test(c))e(),r.push({start:a,kind:"separator",text:s});else{const p=/^ {0,3}#{1,6}[ \t]+(\S.*)$/.exec(s),f=/^\*\*([^\n]{1,100})\*\*([：:]?)$/.exec(c),d=/^[ \t]*(?:([-+*•])[ \t]+|((?:\d{1,6}[.)])(?=[ \t])|\d{1,6}、|[一二三四五六七八九十百]{1,6}[、．]|[（(][一二三四五六七八九十百\d]{1,6}[)）])[ \t]*)(\S.*)$/.exec(s),u=/^ {0,3}>[ \t]?(.*)$/.exec(s);p||f||/^【[^【】\n]{1,80}】$/.test(c)?(e(),r.push({start:a,kind:"heading",text:(p==null?void 0:p[1])||(f?f[1]+f[2]:c)})):d?(e(),r.push({start:a,kind:"item",text:d[3],marker:d[1]||d[2]})):u?(e(),r.push({start:a,kind:"quote",text:u[1]})):l(t,"paragraph")}a+=t.length}return e(),r}export{$ as A,y as P,q as S,S as s};
