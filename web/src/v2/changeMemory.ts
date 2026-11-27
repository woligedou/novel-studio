import type { ExtractStatus } from '../types'
import { ApiError } from '../lib/transport'
import { request, workflowPath } from './api'

export interface Grant { id:string; first_chapter:number; last_chapter:number; chapter_limit:number; total_limit:number; used:number; reserved:number; expires_at:string; revoked_revision:number|null }
export interface Source { chapter_id:string; revision:number; start:number; end:number; quote:string; value?:unknown }
export interface ChangeItem { item_id:string; candidate:string|null; revision?:number; action:unknown; target:unknown; source:Source; before:Source|Source[]|null }
export interface Group { id:string; kind:string; status:string; scene_no:number|null; people:string[]; items:ChangeItem[] }
export interface Card { revision:string; source_revision:number; groups:Group[]; group_count:number; overflow:number; people:{id:string;name:string;profile_id:string|null}[]; extract_status:ExtractStatus|null }
const grants=(p:string)=>`/projects/${encodeURIComponent(p)}/extract-grants`
const card=(p:string,c:string)=>workflowPath(p,c)+'/memory-v2/change-card'
export const changes={
  grants:(p:string)=>request<{grants:Grant[]}>(grants(p)), create:(p:string,data:unknown)=>request(grants(p),'POST',data),
  revoke:(p:string,id:string)=>request(grants(p)+'/'+encodeURIComponent(id)+'/revoke','POST',{}),
  card:(p:string,c:string)=>request<Card>(card(p,c)+'?expanded=1'), decide:(p:string,c:string,data:unknown)=>request<Card>(card(p,c)+'/decisions','POST',data),
}
export function statusText(s?:ExtractStatus|null) {
  if(!s) return '本章还没有提炼记录。'
  if(s.status==='completed') return '本章提炼已完成。'
  if(s.status==='running') return '正在提炼，完成后会显示本章的关键变化。'
  if(/timeout|timed out|超时/i.test(s.reason)) return '上次尝试超时。已尝试的调用计入额度；请核对额度后手动恢复。'
  const reason:Record<string,string>={NO_GRANT:'没有授权，签收后未自动提炼。',GRANT_QUOTA:`额度不足：需要 ${s.required} 次，还剩 ${s.remaining} 次。`,GRANT_REVOKED:'授权已撤回，未自动提炼。',GRANT_EXPIRED:'授权已过期，未自动提炼。',BOT_BUSY:'另一项写作任务正在进行。请等任务结束后手动提炼。',STEWARD_BUSY:'其他记忆任务正在进行。请等任务结束后手动提炼。',EXTRACT_ROUTE:'尚未配置可用的模型。请在模型与路由中设置，再手动提炼。',GRANT_INACTIVE:'授权已失效，后续段没有发送。请先核对授权。'}
  return reason[s.reason] || (s.status==='cancelled'?'提炼已停止。可手动恢复未完成的部分。':'提炼未完成。请查看任务并核对剩余额度后手动继续。')
}
export function authorError(e:unknown) {
  if(e instanceof ApiError){
    if(['CARD_STALE','EXTRACT_SOURCE_CHANGED','STALE_MEMORY_SOURCE','STALE_REVISION'].includes(e.code)) return '本章或决定已有变化。已重新读取，请对照最新依据再提交；编辑内容仍保留。'
    if(['BOT_BUSY','STEWARD_BUSY'].includes(e.code)) return '其他任务正在进行。请等它结束后再操作。'
    if(e.code==='VALIDATION_ERROR') return '这次决定未通过核对。请检查所选人物、原文依据或填写范围，再提交。'
  }
  return '未能完成操作。请刷新查看当前状态，核对后再试。'
}
// 跳转只传本次要查看的章，不从浏览器存储恢复任务，也不触发调用。
export let destination:{pid:string;cid:string}|null=null
export function pointTo(pid:string,cid:string){destination={pid,cid}}
export function clearDestination(){destination=null}
