import { useEffect, useRef, useState } from 'react'
import { Plus, RefreshCw, Save, ShieldCheck, Cable, Trash2 } from 'lucide-react'
import { errorMessage } from '../api'
import { Button, Callout, Field, Input, Modal, Select } from '../components/ui'
import { ALL_ROLES, CREATION_ROLES, v2, type ModelCatalog, type Provider, type Routes } from './api'
import { useWorkspace } from '../workspace'

const blank = { name: '', base_url: '', api_key: '', protocol: 'openai-chat', mode: 'remote', timeout: 300, temperature: 0.8 }
export function ModelCenter() {
  const { notify } = useWorkspace()
  const [providers, setProviders] = useState<Provider[]>([])
  const [routes, setRoutes] = useState<Routes>({})
  const [selected, setSelected] = useState<string | null>(null)
  const [form, setForm] = useState(blank)
  const [catalogs, setCatalogs] = useState<Record<string, ModelCatalog>>({})
  const [testModel, setTestModel] = useState('')
  const [busy, setBusy] = useState('load')
  const requestSequence = useRef(0)
  const [error, setError] = useState('')
  const [result, setResult] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<Provider | null>(null)
  const [deleteError, setDeleteError] = useState('')
  const savedForm = useRef(JSON.stringify(blank))
  const savedRoutes = useRef('{}')
  const formEdited = JSON.stringify(form) !== savedForm.current
  const routesEdited = JSON.stringify(routes) !== savedRoutes.current
  const choose = (provider?: Provider, force = false) => {
    if (!force && formEdited && !window.confirm('接入设置尚未保存，切换会丢弃这些编辑。确定切换？')) return
    const next = provider ? { ...blank, ...provider, api_key: '' } : { ...blank }
    setSelected(provider?.id || null); setForm(next); savedForm.current = JSON.stringify(next)
    setResult(''); setError(''); setTestModel(provider ? catalogs[provider.id]?.models[0]?.id || '' : '')
  }
  const load = async () => {
    const sequence = ++requestSequence.current
    setBusy('load'); setError('')
    try { const data = await v2.providers(); if (sequence !== requestSequence.current) return; setProviders(data.providers); setCatalogs(data.model_catalogs || {}); setRoutes(data.routes); savedRoutes.current = JSON.stringify(data.routes); choose(data.providers[0], true); setTestModel(data.model_catalogs?.[data.providers[0]?.id]?.models[0]?.id || '') }
    catch (err) { if (sequence === requestSequence.current) setError(errorMessage(err)) } finally { if (sequence === requestSequence.current) setBusy('') }
  }
  useEffect(() => { void load(); return () => { requestSequence.current++ } }, [])
  useEffect(() => {
    if (!formEdited && !routesEdited) return
    const unload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    const navigation = (event: Event) => { if (!window.confirm('模型中心有未保存设置。离开会丢弃编辑，确定离开？')) event.preventDefault() }
    window.addEventListener('beforeunload', unload); window.addEventListener('novel-v2-navigation', navigation)
    return () => { window.removeEventListener('beforeunload', unload); window.removeEventListener('novel-v2-navigation', navigation) }
  }, [formEdited, routesEdited])
  const save = async () => {
    setBusy('save'); setError(''); setResult('')
    try {
      const { provider } = await v2.saveProvider(selected, form)
      const old = providers.find((p) => p.id === provider.id)
      const changed = !old || old.base_url !== provider.base_url || old.protocol !== provider.protocol || old.mode !== provider.mode || !!form.api_key.trim()
      if (changed) { setCatalogs((prev) => { const next = { ...prev }; delete next[provider.id]; return next }) }
      setProviders((items) => [...items.filter((p) => p.id !== provider.id), provider]); choose(provider, true)
      if (changed) setTestModel('')
      notify('success', '模型接入已保存，尚未自动发起上游请求。')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }
  const discover = async () => {
    if (!selected) return
    setBusy('models'); setError(''); setResult('')
    try {
      const data = await v2.models(selected); setCatalogs((prev) => ({ ...prev, [selected]: data }))
      setResult(`获取到 ${data.models.length} 个模型。模型列表成功不代表生成调用一定可用。`)
      setTestModel(data.models[0]?.id || '')
    } catch (err) { setError(errorMessage(err)) } finally { setBusy('') }
  }
  const remove = async () => {
    if (!deleteTarget) return
    const target = deleteTarget
    setBusy('delete'); setDeleteError('')
    try {
      const data = await v2.deleteProvider(target.id)
      const remaining = providers.filter((p) => p.id !== target.id)
      setProviders(remaining)
      setCatalogs((prev) => { const next = { ...prev }; delete next[target.id]; return next })
      setRoutes((prev) => Object.fromEntries(Object.entries(prev).filter(([, route]) => route?.provider_id !== target.id)))
      savedRoutes.current = JSON.stringify(Object.fromEntries(Object.entries(JSON.parse(savedRoutes.current) as Routes).filter(([, route]) => route?.provider_id !== target.id)))
      choose(remaining[0], true); setDeleteTarget(null)
      notify('success', `接入已删除，清除 ${data.cleared_nodes.length} 项模型分配；稿件和历史日志保留。`)
    } catch (err) { setDeleteError(errorMessage(err)) } finally { setBusy('') }
  }
  return <main className="v2-page" aria-label="模型中心">
    <div className="v2-page-head"><div><h1>模型中心</h1><p>统一接入上游，为每个稿位和辅助角色分别选模型。</p></div>
      <Button icon={<Plus size={15} />} onClick={() => choose()} disabled={!!busy}>添加接入</Button></div>
    <div className="v2-model-grid">
      <aside className="v2-card v2-providers"><h2><Cable size={17} /> 上游接入</h2>
        {!providers.length ? <p className="v2-muted">暂无接入。填写你自己的 Base URL 和密钥；也可选择本地演示验证链路。</p> : providers.map((provider) => <button type="button" className={`v2-provider ${selected === provider.id ? 'is-active' : ''}`} key={provider.id} onClick={() => choose(provider)} disabled={!!busy}>
          <strong>{provider.name}</strong><small>{provider.mode === 'demo' ? '本地演示 · 不联网' : provider.base_url}</small><span>{provider.has_api_key ? '密钥已保存' : '未保存密钥'}</span></button>)}
        <Button size="sm" variant="ghost" onClick={() => { if ((formEdited || routesEdited) && !window.confirm('刷新会丢弃未保存的接入和分配设置，确定刷新？')) return; void load() }} disabled={!!busy}>刷新接入</Button>
      </aside>
      <section className="v2-card"><h2>{selected ? '编辑接入' : '新建接入'}</h2>
        <fieldset className="v2-fields" disabled={!!busy}>
          <Field label="名称" htmlFor="provider-name"><Input id="provider-name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="我的写作模型" /></Field>
          <Field label="模式" htmlFor="provider-mode"><Select id="provider-mode" value={form.mode} onChange={(e) => setForm({ ...form, mode: e.target.value })}><option value="remote">真实上游</option><option value="demo">本地演示（不是 AI 创作）</option></Select></Field>
          <Field label="Base URL" htmlFor="provider-url" hint="保留上游要求的路径前缀，如 /v1；不自动切换供应商。"><Input id="provider-url" value={form.base_url} onChange={(e) => setForm({ ...form, base_url: e.target.value })} placeholder="https://你的上游/v1" autoComplete="off" disabled={form.mode === 'demo'} /></Field>
          <Field label="API Key" htmlFor="provider-key" hint={selected ? '已保存密钥不回显；留空保留，输入新值替换。使用 Windows 当前用户加密保护，不写入日志。' : '密钥仅用于请求鉴权，使用 Windows 当前用户加密保存，不回显、不写入日志。'}><Input id="provider-key" type="password" value={form.api_key} placeholder={selected && providers.find((p) => p.id === selected)?.has_api_key ? '••••••••（已保存，留空保留）' : '输入 API Key'} onChange={(e) => setForm({ ...form, api_key: e.target.value })} autoComplete="new-password" autoCapitalize="none" spellCheck={false} disabled={form.mode === 'demo'} /></Field>
          <Field label="协议" htmlFor="provider-protocol" hint="按上游提供的接口协议选择，不按模型名字猜测。"><Select id="provider-protocol" value={form.protocol} onChange={(e) => setForm({ ...form, protocol: e.target.value })}><option value="openai-chat">OpenAI 兼容 · Chat Completions</option><option value="anthropic">Anthropic · Messages</option><option value="gemini">Gemini · generateContent</option></Select></Field>
          <div className="v2-two-cols"><Field label="超时（秒）" htmlFor="provider-timeout"><Input id="provider-timeout" type="number" min={1} max={600} value={form.timeout} onChange={(e) => setForm({ ...form, timeout: Number(e.target.value) })} /></Field>
            <Field label="Temperature" htmlFor="provider-temp" hint={form.protocol === 'anthropic' ? 'Anthropic 不发送采样参数，使用上游默认值。' : undefined}><Input id="provider-temp" type="number" min={0} max={2} step={0.1} disabled={form.protocol === 'anthropic'} value={form.temperature} onChange={(e) => setForm({ ...form, temperature: Number(e.target.value) })} /></Field></div>
        </fieldset>
        <div className="v2-actions"><Button variant="primary" icon={<Save size={15} />} onClick={() => void save()} disabled={!!busy || !form.name.trim()} loading={busy === 'save'}>保存接入</Button>
          <Button icon={<RefreshCw size={15} />} disabled={!selected || !!busy || formEdited} loading={busy === 'models'} onClick={() => void discover()}>获取上游模型</Button>
          {selected ? <Button variant="danger" icon={<Trash2 size={15} />} disabled={!!busy} onClick={() => { setDeleteTarget(providers.find((p) => p.id === selected) || null); setDeleteError('') }}>删除接入</Button> : null}</div>
        <div className="v2-test-row"><Select aria-label="测试模型 ID" value={testModel} disabled={!!busy || formEdited || !catalogs[selected || '']?.models.length} onChange={(e) => setTestModel(e.target.value)}>
          <option value="">请先获取上游模型后选择</option>{(catalogs[selected || '']?.models || []).map((model) => <option key={model.id} value={model.id}>{model.id}</option>)}</Select>
          <Button disabled={!selected || !testModel.trim() || !!busy || formEdited || !catalogs[selected || '']?.models.some((m) => m.id === testModel)} loading={busy === 'test'} onClick={() => {
            if (!selected) return
            setBusy('test'); setError(''); setResult('')
            void v2.test(selected, testModel).then((data) => setResult(`${data.ok ? '调用成功' : '调用未通过'} · ${data.elapsed_seconds.toFixed(1)} 秒\n${data.output}`)).catch((err) => setError(errorMessage(err))).finally(() => setBusy(''))
          }}>真实调用测试</Button></div><p className="v2-muted">{formEdited ? '接入有未保存修改，请先保存，再获取模型或测试。' : '模型选项来自上游最近一次成功获取的列表，刷新页面后保留。测试会消耗少量上游额度；演示模式不联网。'}</p>
        {selected && catalogs[selected] ? <p className="v2-muted">列表更新时间：{new Date(catalogs[selected].fetched_at).toLocaleString()} · {catalogs[selected].models.length} 个模型{catalogs[selected].models.length ? '' : '，上游没有返回可用的文本生成模型。'}</p> : null}
        {result ? <Callout tone="info" title="接入结果"><pre className="v2-wrap">{result}</pre></Callout> : null}
      </section>
      <section className="v2-card v2-routing"><h2><ShieldCheck size={17} /> 稿位与角色路由</h2><p className="v2-muted">先为对应接入获取上游模型，再从下拉列表分配。不混用不同接入的模型列表。</p>
        <Button size="sm" disabled={!!busy || !routes.chief?.provider_id || !routes.chief?.model} onClick={() => setRoutes((old) => {
          const next = { ...old }
          for (const role of CREATION_ROLES) if (!next[role.id]?.provider_id && !next[role.id]?.model) next[role.id] = { ...old.chief! }
          return next
        })}>将主编模型用于未分配的创作岗位</Button>
        {ALL_ROLES.map((node) => { const route = routes[node.id]; const available = catalogs[route?.provider_id || '']?.models || []; const missing = !!route?.model && !available.some((m) => m.id === route.model); return <div className="v2-route" key={node.id}>
          <label htmlFor={`route-model-${node.id}`}>{node.name}<small>{node.subtitle}</small></label>
          <Select aria-label={`${node.name}接入`} disabled={!!busy} value={route?.provider_id || ''} onChange={(e) => setRoutes({ ...routes, [node.id]: { provider_id: e.target.value, model: '' } })}>
            <option value="">请选择接入</option>{providers.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</Select>
          <Select id={`route-model-${node.id}`} disabled={!!busy || !route?.provider_id || !available.length} value={route?.model || ''} onChange={(e) => setRoutes({ ...routes, [node.id]: { provider_id: route?.provider_id || '', model: e.target.value } })}>
            <option value="">{available.length ? '请选择上游模型' : '请先为此接入获取模型'}</option>
            {missing ? <option value={route!.model} disabled>{route!.model}（原配置，当前列表未确认）</option> : null}
            {available.map((m) => <option key={m.id} value={m.id}>{m.id}</option>)}
          </Select>
        </div> })}
        <Button variant="primary" disabled={!!busy} loading={busy === 'routes'} onClick={() => {
          const incomplete = ALL_ROLES.filter((node) => { const r = routes[node.id]; return r && (!!r.provider_id !== !!r.model.trim()) })
          if (incomplete.length) { setError(`以下分配尚未填完整：${incomplete.map((node) => node.name).join('、')}。请同时选择接入和上游模型，或清空这一项。`); return }
          setBusy('routes'); setError('')
          const complete = Object.fromEntries(Object.entries(routes).filter(([, r]) => r?.provider_id && r.model.trim())) as Routes
          void v2.routes(complete).then((data) => { savedRoutes.current = JSON.stringify(data.routes); setRoutes(data.routes); notify('success', '稿位模型分配已保存。') }).catch((err) => setError(errorMessage(err))).finally(() => setBusy(''))
        }}>保存模型分配</Button>
      </section>
    </div>
    {error ? <Callout tone="error" title="模型操作失败">{error}</Callout> : null}
    <Modal open={!!deleteTarget} onOpenChange={(open) => { if (!open && busy !== 'delete') setDeleteTarget(null) }} dismissible={busy !== 'delete'} title="删除上游接入" description="此操作只删除本机模型中心配置，不会在上游平台注销密钥。" footer={<><Button disabled={busy === 'delete'} onClick={() => setDeleteTarget(null)}>取消</Button><Button variant="danger" loading={busy === 'delete'} onClick={() => void remove()}>确认删除接入</Button></>}>
      <p>确定删除「{deleteTarget?.name}」吗？该接入保存的密钥、模型列表和关联稿位分配将被移除，需要重新配置后才能使用。</p>
      <p>已有作品、稿件版本、快照和历史日志不会删除。旧版 AI 设置如有独立配置，将继续保留。</p>
      {formEdited ? <p>当前接入的未保存修改也会丢弃。</p> : null}
      {routesEdited ? <p>其他接入的未保存分配会保留；指向本接入的分配会清除。</p> : null}
      {deleteError ? <Callout tone="error" title="删除失败">{deleteError}</Callout> : null}
    </Modal>
  </main>
}
