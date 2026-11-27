import { useEffect, useRef } from 'react'
import {
  AlertTriangle,
  BookMarked,
  Globe2,
  Plus,
  RotateCcw,
  Save,
  Trash2,
  Users,
  Sparkles,
  ArrowLeft,
} from 'lucide-react'
import { useWorkspace } from '../workspace'
import { Badge, Button, Callout, EmptyState, Field, IconButton, Spinner } from './ui'
import { countWords } from '../lib/format'

function newCharacterId(): string {
  return `char-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`
}

export function PlanView() {
  const {
    project,
    projectLoading,
    planDraft,
    planDirty,
    planSaving,
    planSaveError,
    updatePlanDraft,
    savePlan,
    resetPlanDraft,
    setView,
    progressTarget,
  } = useWorkspace()
  const appliedProgressTarget = useRef<typeof progressTarget>(null)
  useEffect(() => {
    if (!planDraft || !progressTarget || progressTarget === appliedProgressTarget.current || progressTarget.projectId !== project?.id || progressTarget.target.view !== 'plan') return
    const fields: Record<string, string> = { characters: 'character-name-0', world: 'plan-world', outline: 'plan-outline', premise: 'plan-premise' }
    const id = fields[progressTarget.target.material || ''] || 'plan-title'
    appliedProgressTarget.current = progressTarget
    document.getElementById(id)?.scrollIntoView({ block: 'center' })
  }, [planDraft, project?.id, progressTarget])

  if (!project) {
    return (
      <section className="pane pane-center" aria-label="作品资料">
        <div className="pane-scroll">
          <div style={{ maxWidth: 560, margin: '0 auto', padding: '48px 24px' }}>
            {projectLoading ? (
              <Spinner label="正在载入作品…" />
            ) : (
              <EmptyState title="还没有作品">
                新建或选择一个作品后，可在这里编辑书名、题材、世界设定、全书规划与角色。
              </EmptyState>
            )}
          </div>
        </div>
      </section>
    )
  }

  if (!planDraft) {
    return (
      <section className="pane pane-center" aria-label="作品资料">
        <div style={{ padding: 32 }}>
          <Spinner label="正在准备作品资料…" />
        </div>
      </section>
    )
  }

  const titleError = planDraft.title.trim() ? '' : '书名不能为空，保存前请填写。'
  const outlineWords = countWords(planDraft.outline)
  const worldWords = countWords(planDraft.world)

  return (
    <section className="pane pane-center" aria-label="作品资料">
      <div className="plan-scroll">
        <div className="plan-sheet">
          <div className="view-head">
            <div>
              <h2 className="view-title">作品资料</h2>
              <p className="view-sub">
                {project.title} · 作者设定
              </p>
            </div>
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              <Button size="sm" icon={<ArrowLeft size={14} />} onClick={() => setView('creation')}>返回主编</Button>
              <Button
                size="sm"
                variant="ghost"
                icon={<RotateCcw size={14} />}
                onClick={resetPlanDraft}
                disabled={!planDirty || planSaving}
                title="放弃未保存的资料修改，恢复为服务器版本"
              >
                重置
              </Button>
              <Button
                size="sm"
                icon={<Sparkles size={14} />}
                disabled={planDirty || planSaving}
                onClick={() => setView('steward')}
                title={planDirty ? '先保存资料，再交给 Bot 补全' : '前往 Bot 交代设定补全要求'}
              >
                交给 Bot 补全
              </Button>
              <Button
                size="sm"
                variant="primary"
                icon={<Save size={14} />}
                loading={planSaving}
                onClick={() => void savePlan()}
                disabled={!planDirty || planSaving || Boolean(titleError)}
                title={titleError || '保存作品资料与角色设定'}
              >
                保存资料
              </Button>
            </div>
          </div>

          {planDirty ? (
            <div className="banner tone-warn" role="status" style={{ marginBottom: 12 }}>
              <AlertTriangle size={15} className="banner-icon" aria-hidden="true" />
              <div>
                资料有未保存修改。切换视图不会丢失这些修改，但关闭或刷新页面前请先保存。
              </div>
              <div className="banner-actions">
                <Badge tone="warn">未保存</Badge>
              </div>
            </div>
          ) : null}

          {planSaveError ? (
            <Callout tone="error" title="资料保存失败">
              {planSaveError}
            </Callout>
          ) : null}

          <div className="form-grid">
            <div className="card span-2">
              <div className="card-head">
                <h3 className="card-title">
                  <BookMarked size={15} aria-hidden="true" />
                  基本资料
                </h3>
                <Badge tone="neutral">世界版本 r{project.world_revision}</Badge>
              </div>
              <div className="form-grid">
                <Field label="书名" htmlFor="plan-title" required error={titleError}>
                  <input
                    id="plan-title"
                    className="input"
                    value={planDraft.title}
                    placeholder="例如：雾灯镇"
                    onChange={(event) => updatePlanDraft({ title: event.target.value })}
                  />
                </Field>
                <Field label="题材" htmlFor="plan-genre" hint="例如：悬疑 / 民俗 / 长篇">
                  <input
                    id="plan-genre"
                    className="input"
                    value={planDraft.genre}
                    placeholder="未设题材"
                    onChange={(event) => updatePlanDraft({ genre: event.target.value })}
                  />
                </Field>
                <div className="span-2">
                  <Field label="创作意图" htmlFor="plan-premise" hint="故事的核心问题、目标读者与想写的味道。">
                    <textarea
                      id="plan-premise"
                      className="textarea"
                      value={planDraft.premise}
                      placeholder="用一两段话写清这本书为什么值得写、要写成什么样。"
                      onChange={(event) => updatePlanDraft({ premise: event.target.value })}
                    />
                  </Field>
                </div>
              </div>
            </div>

            <div className="card">
              <div className="card-head">
                <h3 className="card-title">
                  <Globe2 size={15} aria-hidden="true" />
                  世界设定
                </h3>
                <span className="card-desc" style={{ margin: 0 }}>{worldWords} 字</span>
              </div>
              <p className="card-desc">
                地点、时代、规则、组织与不可违背的设定。签收章节后的记忆会引用这里的世界版本。
              </p>
              <Field label="世界设定" htmlFor="plan-world">
                <textarea
                  id="plan-world"
                  className="textarea"
                  style={{ minHeight: 188 }}
                  value={planDraft.world}
                  placeholder="雾灯镇的来历、地理、民俗禁忌、关键场所……"
                  onChange={(event) => updatePlanDraft({ world: event.target.value })}
                />
              </Field>
            </div>

            <div className="card">
              <div className="card-head">
                <h3 className="card-title">
                  <BookMarked size={15} aria-hidden="true" />
                  全书规划参考
                </h3>
                <span className="card-desc" style={{ margin: 0 }}>{outlineWords} 字</span>
              </div>
              <p className="card-desc">
                作者提供的全书主线与规划资料；分层方案在主编工作区确认。
              </p>
              <Field label="规划内容" htmlFor="plan-outline">
                <textarea
                  id="plan-outline"
                  className="textarea"
                  style={{ minHeight: 188 }}
                  value={planDraft.outline}
                  placeholder="全书主线、各阶段目标、关键转折与结局要求。"
                  onChange={(event) => updatePlanDraft({ outline: event.target.value })}
                />
              </Field>
            </div>

            <div className="card span-2">
              <div className="card-head">
                <h3 className="card-title">
                  <Users size={15} aria-hidden="true" />
                  角色设定
                </h3>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <Badge tone="neutral">{planDraft.characters.length} 个角色</Badge>
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<Plus size={14} />}
                    onClick={() =>
                      updatePlanDraft({
                        characters: [
                          ...planDraft.characters,
                          { id: newCharacterId(), name: '新角色', description: '' },
                        ],
                      })
                    }
                  >
                    添加角色
                  </Button>
                </div>
              </div>
              <p className="card-desc">
                角色名与描述会作为记忆视图与检查的作者基线。角色 id 保存时一并提交。
              </p>
              {planDraft.characters.length === 0 ? (
                <div className="character-empty">还没有角色。添加角色后，记忆视图可按角色查看其认知。</div>
              ) : (
                <div className="character-list">
                  {planDraft.characters.map((character, index) => (
                    <div className="character-item" key={character.id || `character-${index}`}>
                      <div className="field">
                        <label className="field-label" htmlFor={`character-name-${index}`}>
                          角色名
                        </label>
                        <input
                          id={`character-name-${index}`}
                          className="input character-name"
                          value={character.name}
                          placeholder="角色名"
                          onChange={(event) =>
                            updatePlanDraft({
                              characters: planDraft.characters.map((item, itemIndex) =>
                                itemIndex === index ? { ...item, name: event.target.value } : item,
                              ),
                            })
                          }
                        />
                      </div>
                      <div className="field">
                        <label className="field-label" htmlFor={`character-desc-${index}`}>
                          角色描述
                        </label>
                        <textarea
                          id={`character-desc-${index}`}
                          className="textarea character-desc"
                          value={character.description}
                          placeholder="身份、目标、秘密、与主角的关系、语言习惯……"
                          onChange={(event) =>
                            updatePlanDraft({
                              characters: planDraft.characters.map((item, itemIndex) =>
                                itemIndex === index ? { ...item, description: event.target.value } : item,
                              ),
                            })
                          }
                        />
                      </div>
                      <IconButton
                        className="character-delete"
                        label={`删除角色 ${character.name || index + 1}`}
                        onClick={() =>
                          updatePlanDraft({
                            characters: planDraft.characters.filter((_, itemIndex) => itemIndex !== index),
                          })
                        }
                      >
                        <Trash2 size={16} />
                      </IconButton>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="plan-actions">
            {planDirty ? <Badge tone="warn">有未保存修改</Badge> : <Badge tone="ok">已保存</Badge>}
            <Button
              variant="primary"
              icon={<Save size={15} />}
              loading={planSaving}
              onClick={() => void savePlan()}
              disabled={!planDirty || planSaving || Boolean(titleError)}
            >
              保存资料
            </Button>
          </div>
        </div>
      </div>
    </section>
  )
}
