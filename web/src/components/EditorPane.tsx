import { useEffect, useLayoutEffect, useRef } from 'react'
import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  Download,
  FileText,
  Loader2,
  Plus,
  RefreshCw,
  Save,
  ScanSearch,
  ShieldCheck,
} from 'lucide-react'
import { useWorkspace } from '../workspace'
import { pointTo, statusText } from '../v2/changeMemory'
import { Badge, Button, Callout, EmptyState, IconButton, Spinner } from './ui'
import { checkIsStale, countWords, formatTime, shortHash } from '../lib/format'

export function EditorPane({
  onNewChapter,
  onNewProject,
  onOpenCommit,
  onOpenExport,
}: {
  onNewChapter: () => void
  onNewProject: () => void
  onOpenCommit: () => void
  onOpenExport: () => void
}) {
  const {
    project,
    projectLoading,
    loadError,
    chapter,
    check,
    draft,
    dirty,
    saveState,
    saveError,
    savedAt,
    updateDraft,
    saveChapter,
    reloadChapter,
    runCheck,
    checkRunning,
    checkError,
    retryBoot,
    setView, lastCommit, setMemoryHolder,
  } = useWorkspace()

  const textareaRef = useRef<HTMLTextAreaElement | null>(null)

  useLayoutEffect(() => {
    const node = textareaRef.current
    if (!node) return
    node.style.height = 'auto'
    node.style.height = `${Math.max(node.scrollHeight, 320)}px`
  }, [draft?.content, chapter?.id])

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 's') return
      if (!chapter || !dirty) return
      event.preventDefault()
      void saveChapter()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [chapter, dirty, saveChapter])

  if (project?.plot_enabled) return <section className="pane pane-center" aria-label="写作区">
    <div className="editor-scroll"><div className="editor-sheet">
      <Button onClick={()=>setView('steward')}>查看区间稿、修订与签收</Button>
      <Button onClick={onOpenExport} disabled={!chapter}>导出签收本</Button>
      {chapter ? <><h2>第 {chapter.number} 章　{chapter.title}</h2>{chapter.needs_review&&<p>前文已改签，本章待复核。</p>}
        <div style={{whiteSpace:'pre-wrap',lineHeight:2}}>{chapter.content}</div></>:<p>未签工作稿保存在 Bot 的剧情区间内。</p>}
    </div></div></section>
  if (!project) {
    return (
      <section className="pane pane-center" aria-label="写作区">
        <div className="pane-scroll">
          <div style={{ maxWidth: 560, margin: '0 auto', padding: '48px 24px' }}>
            {projectLoading ? (
              <Spinner label="正在载入作品…" />
            ) : loadError ? (
              <Callout
                tone="error"
                title="作品载入失败"
                action={
                  <Button size="sm" variant="secondary" onClick={() => void retryBoot()}>
                    重试
                  </Button>
                }
              >
                {loadError}
              </Callout>
            ) : (
              <EmptyState icon={<FileText size={20} />} title="还没有作品">
                <p style={{ margin: '0 0 12px' }}>
                  从后端的样例项目开始写作，或新建一部作品。样例项目包含《雾灯镇》的既有章节，可直接阅读正文。
                </p>
                <Button variant="primary" icon={<Plus size={15} />} onClick={onNewProject}>
                  新建作品
                </Button>
              </EmptyState>
            )}
          </div>
        </div>
      </section>
    )
  }

  if (!chapter || !draft) {
    return (
      <section className="pane pane-center" aria-label="写作区">
        <div className="pane-scroll">
          <div style={{ maxWidth: 560, margin: '0 auto', padding: '48px 24px' }}>
            {projectLoading ? (
              <Spinner label="正在载入章节…" />
            ) : (
              <EmptyState icon={<FileText size={20} />} title="这部作品还没有章节">
                <p style={{ margin: '0 0 12px' }}>新建第一章，开始写下第一段正文。</p>
                <Button variant="primary" icon={<Plus size={15} />} onClick={onNewChapter}>
                  新建章节
                </Button>
              </EmptyState>
            )}
          </div>
        </div>
      </section>
    )
  }

  const words = countWords(draft.content)
  const savedWords = countWords(chapter.content)
  const staleCheck = Boolean(check) && checkIsStale(check, chapter, project)
  const statusLabel = chapter.status === 'committed' ? '已签收' : '草稿'
  const saveText =
    saveState === 'saving'
      ? '保存中…'
      : saveState === 'saved'
        ? '已保存'
        : saveState === 'error'
          ? '保存失败'
          : dirty
            ? '有未保存修改'
            : '无未保存修改'

  return (
    <section className="pane pane-center" aria-label="写作区">
      <div className="editor-scroll">
        <div className="editor-sheet">
          <div className="editor-eyebrow">
            <span>第 {chapter.number} 章</span>
            <Badge tone={chapter.status === 'committed' ? 'ok' : 'neutral'}>{statusLabel}</Badge>
            {chapter.needs_review ? <Badge tone="warn">需复查</Badge> : null}
            <span className="sep" aria-hidden="true" />
            <span>revision r{chapter.revision}</span>
            <span className="sep" aria-hidden="true" />
            <span title={chapter.content_hash || '无内容哈希'}>hash {shortHash(chapter.content_hash)}</span>
            <span className="sep" aria-hidden="true" />
            <span>更新 {formatTime(chapter.updated_at)}</span>
          </div>

          <input
            className="chapter-title-input"
            aria-label="章节标题"
            value={draft.title}
            placeholder="未命名章节"
            onChange={(event) => updateDraft({ title: event.target.value })}
          />

          <div className="chapter-meta-row">
            <Button size="sm" variant="primary" onClick={() => setView('canvas')}>进入六阶成文</Button>
            <span>{project.title || '未命名作品'}</span>
            <span>·</span>
            <span>{words.toLocaleString('zh-CN')} 字</span>
            {words !== savedWords ? (
              <>
                <span>·</span>
                <span>已保存 {savedWords.toLocaleString('zh-CN')} 字</span>
              </>
            ) : null}
            <span>·</span>
            <span>{draft.plan.trim() ? '已填写章计划' : '未填写章计划'}</span>
          </div>

          {chapter.status === 'committed' ? (
            <div className="banner tone-info" role="status">
              <CheckCircle2 size={15} className="banner-icon" aria-hidden="true" />
              <div>
                本章已签收（第 {chapter.committed_revision ?? chapter.revision} 稿）。
                继续编辑会形成新的草稿，签收状态不会自动更新；需重新检查并再次签收。
                {lastCommit?.chapter.id===chapter.id&&lastCommit.extract_status&&<p>{statusText(lastCommit.extract_status)} <Button size="sm" onClick={()=>{pointTo(project.id,chapter.id);setMemoryHolder('god');setView('memory')}}>查看本章关键变化</Button></p>}
              </div>
            </div>
          ) : null}

          {chapter.needs_review ? (
            <div className="banner tone-warn" role="status">
              <AlertTriangle size={15} className="banner-icon" aria-hidden="true" />
              <div>
                上游设定或章节已变化，本章标记为「需复查」。请重新运行检查，再决定是否签收。
              </div>
              <div className="banner-actions">
                <Button size="sm" variant="secondary" onClick={() => void runCheck()} disabled={dirty || checkRunning}>
                  运行检查
                </Button>
              </div>
            </div>
          ) : null}

          {staleCheck ? (
            <div className="banner tone-warn" role="status">
              <AlertTriangle size={15} className="banner-icon" aria-hidden="true" />
              <div>
                当前检查结果基于 r{check?.revision}，与本章 r{chapter.revision} 不一致，签收会被拒绝。
                请先保存并重新运行检查。
              </div>
              <div className="banner-actions">
                <Button size="sm" variant="secondary" onClick={() => void runCheck()} disabled={dirty || checkRunning}>
                  重新检查
                </Button>
              </div>
            </div>
          ) : null}

          {checkError ? (
            <div className="banner tone-error" role="alert">
              <AlertTriangle size={15} className="banner-icon" aria-hidden="true" />
              <div>检查失败：{checkError}</div>
            </div>
          ) : null}

          {saveState === 'error' ? (
            <div className="banner tone-error" role="alert">
              <AlertTriangle size={15} className="banner-icon" aria-hidden="true" />
              <div>{saveError || '保存失败，请重试。'} 你的修改仍保留在编辑器中。</div>
              <div className="banner-actions">
                <Button size="sm" variant="secondary" onClick={() => void saveChapter()}>
                  重试保存
                </Button>
                <Button size="sm" variant="ghost" onClick={() => void reloadChapter()}>
                  <RefreshCw size={13} aria-hidden="true" />
                  载入服务器版本
                </Button>
              </div>
            </div>
          ) : null}

          <div className="editor-toolbar" role="toolbar" aria-label="章节操作">
            <Button
              variant="primary"
              size="sm"
              icon={<Save size={14} />}
              loading={saveState === 'saving'}
              disabled={!dirty || saveState === 'saving'}
              onClick={() => void saveChapter()}
              title="保存当前章节（Ctrl/Cmd+S）"
            >
              保存草稿
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={<ScanSearch size={14} />}
              loading={checkRunning}
              onClick={() => void runCheck()}
              disabled={dirty || checkRunning}
              title={dirty ? '请先保存，再对已保存版本运行检查' : '基于已保存正文运行检查'}
            >
              运行检查
            </Button>
            <Button
              variant="secondary"
              size="sm"
              icon={<ShieldCheck size={14} />}
              onClick={onOpenCommit}
              disabled={dirty || !check}
              title={
                dirty
                  ? '请先保存草稿'
                  : !check
                    ? '请先运行检查'
                    : '检查并签收本章（绑定 revision 与 check）'
              }
            >
              签收…
            </Button>
            <IconButton label="导出作品与检查报告" onClick={onOpenExport}>
              <Download size={16} />
            </IconButton>
            <span className="toolbar-note">
              <CircleDashed size={12} aria-hidden="true" />
              自动记忆只来自已签收内容
            </span>
          </div>

          <textarea
            ref={textareaRef}
            className="manuscript-textarea"
            aria-label="章节正文"
            value={draft.content}
            placeholder="在这里写下正文。保存后，检查与签收都基于已保存版本。"
            spellCheck={false}
            onChange={(event) => updateDraft({ content: event.target.value })}
          />

          <details className="annotations">
            <summary>
              <FileText size={14} aria-hidden="true" />
              批注与编辑备注
              <span style={{ color: 'var(--muted)', fontWeight: 400 }}>（原样保存，不进入正文与导出）</span>
            </summary>
            <div className="annotations-body">
              <p className="annotations-hint">
                用于记录修改意图、待查问题或段落批注。以字符串提交到章节目录的 <code>annotations</code> 字段。
              </p>
              <textarea
                className="textarea annotations-area"
                aria-label="章节批注"
                value={draft.annotations}
                placeholder={'例如：\n- 第二节需要补一段雾灯镇的街道描写\n- 核对人物「沈砚」的称呼是否一致'}
                onChange={(event) => updateDraft({ annotations: event.target.value })}
              />
            </div>
          </details>
        </div>
      </div>

      <div className="editor-footer">
        <span className={`save-state is-${saveState === 'idle' ? (dirty ? 'dirty' : 'saved') : saveState}`}>
          {saveState === 'saving' ? (
            <Loader2 size={13} className="spin" aria-hidden="true" />
          ) : saveState === 'error' ? (
            <AlertTriangle size={13} aria-hidden="true" />
          ) : dirty ? (
            <CircleDashed size={13} aria-hidden="true" />
          ) : (
            <CheckCircle2 size={13} aria-hidden="true" />
          )}
          {saveText}
        </span>
        <span aria-hidden="true">·</span>
        <span>{words.toLocaleString('zh-CN')} 字</span>
        {savedAt ? (
          <>
            <span aria-hidden="true">·</span>
            <span>上次保存 {formatTime(savedAt)}</span>
          </>
        ) : null}
        <span className="footer-spacer" />
        <span className="footer-save-label">Ctrl/Cmd+S 保存</span>
        <Button
          className="mobile-only"
          variant="primary"
          size="sm"
          icon={<Save size={14} />}
          loading={saveState === 'saving'}
          disabled={!dirty || saveState === 'saving'}
          onClick={() => void saveChapter()}
        >
          保存
        </Button>
      </div>
    </section>
  )
}
