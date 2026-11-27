#!/usr/bin/env node
/**
 * Local static server for the built frontend.
 *
 *   node scripts/serve.mjs --fixture --port 4199
 *   node scripts/serve.mjs --real --port 4199
 *
 * --fixture implements docs/API_CONTRACT.md in memory. It exists only for
 * reproducible UI tests/screenshots; it is never used by a normal production
 * page. --real proxies /api to the actual backend on 127.0.0.1:8765.
 */
import http from 'node:http'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
const root = path.resolve(here, '..')
const dist = path.join(root, 'dist')
const args = process.argv.slice(2)
const fixture = args.includes('--fixture')
const real = args.includes('--real')
const port = Number(argValue('--port') || (fixture ? 4199 : 4173))
const backend = process.env.NOVEL_STUDIO_BACKEND || 'http://127.0.0.1:8765'

function argValue(flag) {
  const index = args.indexOf(flag)
  return index >= 0 ? args[index + 1] : undefined
}

function now() {
  return new Date().toISOString()
}

function hash(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

function json(res, status, body, headers = {}) {
  const data = Buffer.from(JSON.stringify(body), 'utf8')
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'content-length': data.length,
    'cache-control': 'no-store',
    ...headers,
  })
  res.end(data)
}

function fail(res, status, code, message, details = {}) {
  json(res, status, { error: { code, message, details } })
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let size = 0
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > 2 * 1024 * 1024) {
        reject(Object.assign(new Error('请求体过大'), { status: 413, code: 'BODY_TOO_LARGE' }))
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      const raw = Buffer.concat(chunks).toString('utf8')
      if (!raw.trim()) return resolve({})
      try {
        resolve(JSON.parse(raw))
      } catch {
        reject(Object.assign(new Error('请求体不是合法 JSON'), { status: 400, code: 'INVALID_JSON' }))
      }
    })
    req.on('error', reject)
  })
}

/* ------------------------------------------------------------------ */
/* Fixture seed: 《雾灯镇》                                             */
/* ------------------------------------------------------------------ */

const CH1 = `雾是从河心先起来的。

林晚到雾灯镇时，天还没有亮透。渡船靠岸，木板在脚下发出潮湿的吱呀声。她提着一只旧皮箱，箱角磨得发白，像被许多场雨洗过。镇上没有路灯，只有沿街屋檐下悬着的纸灯笼，一盏一盏，隔着雾气，像许多闭不上的眼睛。

“姑娘，住店？”船工在身后问。

“先找一个姓沈的。”她说。

船工的手停在缆绳上，过了好一会儿才说：“守灯人住在旧渡口。你沿着石板路走，看到第一盏还亮着的灯，就到了。”

林晚道了谢，往镇里走。雾贴着地面，路两旁的铺子都还没开门。她数着灯笼，数到第七盏时，前面忽然出现一个男人的影子。那人穿着深色长衫，左手提一盏铜灯，右腕上缠着一圈旧布。

“你找我。”男人说，不是问句。

“沈砚？”

“是。”

林晚把皮箱放在脚边，取出半枚铜钥匙。钥匙断口很新，像是刚被人掰开不久。“我哥叫林渡。三个月前，他寄给我这个，说另一半在你手里。”

沈砚低头看了一眼，没有接。“林渡死了。”

雾从他们之间漫过去。林晚听见自己的呼吸，比想象中要稳。“怎么死的？”

“灯灭的那晚，他替我去巡河。”沈砚抬起左手，铜灯的光落在他脸上，照出一条从眉骨到下颌的旧疤，“镇上的人都说，灯灭的时候不能出门。可他不信。”

林晚看着那盏灯。“你信吗？”

“我守了十二年灯。”沈砚说，“我只知道，灯亮着的时候，有些东西不会过来。”

他把灯递近了些。林晚闻到灯油里有淡淡的松香，还混着一点铁锈味。她忽然发现，灯的铜座上刻着一行小字：给晚晚。

那是哥哥的字。

雾更浓了。远处的镇子在灯影里轻轻晃了一下，像一张泡了水的纸。沈砚收回手，转身往渡口走。“天亮之前别出门。明天卯时，我带你去见他。”

“见谁？”

“你哥。”他说，“如果他还在的话。”

林晚站在原地，听见渡口的方向传来一声钟响。钟只响了一下，就断了。她抬头看天，雾里没有月亮，也没有星。只有第七盏灯笼在风里慢慢转过来，灯面上用朱砂写着一个字：

渡。`

const CH2 = `天亮以后，雾没有散。

沈砚带林晚去看林渡住过的屋子。屋子在旧渡口西边，门锁着，锁孔里塞满了灰。林晚用半枚铜钥匙试了试，锁芯纹丝不动。沈砚从袖中取出另一半，两半合拢，锁开了。

屋里很干净，干净得不像有人住过。桌上放着一本册子，翻开的那页记着镇上的灯序：第一盏，渡口；第二盏，祠堂；第三盏，米行……一直记到第七盏，笔迹却突然断了，后面被人用墨涂掉。

“第二盏灯是什么时候灭的？”林晚问。

“七月初七。”沈砚说，“林渡死的那晚。”

林晚翻到册子最后一页，看见哥哥写下的半句话：灯不是自己灭的，是有人——后面的字被撕掉了。

她回头，沈砚正站在门口，背对着天光。他的左手垂在身侧，指节微微发白。“你哥查到了不该查的东西。”

“比如？”

“比如，镇上每年霜降都要点七盏灯。灯在，河里的东西就不上岸。灯灭一盏，就要有一个人替它守着。”沈砚停了停，“你哥想改这个规矩。”

林晚合上册子。“你想吗？”

沈砚没有回答。他抬起左手，铜灯在白天里也亮着，火苗细得像一根线。“今晚第二盏灯还会灭。”他说，“你要不要去看看，是谁点的火？”

那天夜里，林晚藏在祠堂的横梁上。

子时三刻，门被推开。进来的人穿着蓑衣，帽檐压得很低。他提着一桶水，走到第二盏灯前，抬手就把灯浇灭了。黑暗里，林晚听见他低声说了一句话。

“还差一个。”

她认出了那个声音。

是船工。

---

第二天清晨，祠堂门口围满了人。第二盏灯灭了一夜，镇上的井水泛出铁锈色。沈砚站在人群外，看见林晚从祠堂里出来，手里拿着那本册子。

“是他。”林晚说。

沈砚看着她，目光很静。“你有证据吗？”

“册子上的灯序被人改过。七月初七那一页，原本记的是第二盏灯由船工值守。”林晚把册子翻给他看，“我哥撕掉的那半页，就在船工的船篷里。”

人群安静下来。船工站在最外面，蓑衣上还在滴水。他忽然笑了一声，说：“守灯人，你也要改规矩？”

沈砚没有看他，只看着林晚。“规矩不是我定的。”

“可灯在你手里。”

沈砚低下头。铜灯的光照着他左腕上的旧布，布下那道伤，今晚又在渗血。他沉默了很久，才说：“灯灭的时候，不能出门。这是第一条。”

“那你为什么让我哥出门？”林晚问。

雾从河面漫过来，把所有人的脚踝都淹没了。沈砚抬起眼，声音很轻：“因为我想让他活着离开。”

---

第二盏灯重新亮起时，已经是第三天的黄昏。

林晚站在渡口，看沈砚把灯一盏一盏点过去。他的动作很慢，像在数什么。点到第七盏时，他停下来，回头看她。

“你哥没死。”他说。

“我知道。”

“他在河对岸。灯全亮的时候，渡船才能过去。”

林晚看着河面。雾下面，隐约有一条船的影子，正从对岸慢慢移过来。她握紧手里的半枚铜钥匙，忽然觉得它比这三个月里任何时候都重。

“那现在，”她问，“灯全亮了吗？”

沈砚没有回答。他身后，第一盏灯的火苗晃了一下。

然后灭了。`

const CH3 = `第一盏灯灭后，镇上所有的狗都不叫了。

沈砚站在渡口，铜灯还提在手里。他望着河心，很久没有动。林晚跑到他身边时，看见河水正在退，露出黑黢黢的河床与一排半埋在泥里的旧桩。那些桩子上系着红绳，每根绳头都挂着一枚铜钱。

“别下去。”沈砚说。

“我哥在对岸。”

“船还没来。”

林晚抓住他的手腕。布下的伤口烫得吓人，血已经渗到袖口。“你在发烧。”

“守灯人不能病。”沈砚说，“病了，灯就会灭。”

他说这话时，语气平常得像在说今日有雨。林晚忽然明白，哥哥当年为什么要改这个规矩。

河对岸的雾里，终于出现一点灯光。那光很小，却一直没灭。沈砚看着它，缓缓把铜灯放在地上。

“林晚，”他说，“如果今晚我回不来，你替我守第七盏灯。只守一夜。”

“你自己回来守。”

沈砚笑了一下。那是林晚第一次看见他笑，很浅，像雾里划开的一道缝。“你哥教我的第一句话是，人不能替别人活。”他说，“可他没教我，人能不能替别人死。”

河风起来，铜灯的火苗被压得很低。远处的船影靠了岸，船头站着一个瘦高的人。林晚看不清他的脸，只看见他抬起右手，手里也提着一盏灯。

灯是亮的。

沈砚往前走了一步，又停住。他没有回头，只说：“别跟来。”

林晚站在原地，看着他的背影一点点走进雾里。她数着自己的呼吸，数到第七下时，河心传来一声钟响。

这一次，钟声没有断。`

function seed() {
  const created = new Date(Date.now() - 86400000 * 9).toISOString()
  const project = {
    id: 'proj-wudeng',
    title: '雾灯镇',
    genre: '悬疑 / 民俗 / 长篇',
    premise: '一个替哥哥寻找死因的姑娘来到终年雾锁的小镇，发现守灯人用七盏灯把某种东西拦在河对岸，而每一盏灯都需要一个人去守。',
    world:
      '雾灯镇位于两条河交汇处的旧渡口，终年多雾。镇规：霜降夜起，七盏灯依次点亮，灯在则河中的“归客”不上岸。灯灭一盏，须有一人守灯到天明。守灯人一脉单传，以左腕血养灯。河对岸是“旧岸”，只有灯全亮时渡船才通行。',
    outline:
      '第一卷「灯灭」：林晚入镇，调查哥哥林渡之死，发现船工与灯序的秘密。\n第二卷「守灯」：沈砚旧伤恶化，林晚学习守灯，旧岸的“归客”开始上岸。\n第三卷「渡」：林渡从旧岸归来，三人必须在“改规矩”与“守规矩”之间做出选择。',
    characters: [
      {
        id: 'char-lin',
        name: '林晚',
        description: '二十五岁，城市里长大的调查记者。冷静、执拗，擅长从细节里找矛盾。来雾灯镇寻找失踪的哥哥林渡，随身带着半枚铜钥匙。',
      },
      {
        id: 'char-shen',
        name: '沈砚',
        description: '三十岁上下，雾灯镇守灯人。寡言，左腕有旧伤，提一盏铜灯。守灯十二年，知道镇上的规矩从何而来，也知道林渡当年为何要改规矩。',
      },
      {
        id: 'char-boat',
        name: '船工',
        description: '五十多岁，摆渡人，住在渡口的旧船篷里。熟悉河性与灯序，是七月初七那晚最后见过林渡的人。',
      },
    ],
    world_revision: 3,
    created_at: created,
    updated_at: now(),
  }

  const mkChapter = (id, number, title, plan, content, revision, status, committedRevision, needsReview, ageHours) => ({
    id,
    project_id: project.id,
    number,
    title,
    plan,
    content,
    annotations: number === 2 ? '第二盏灯灭的段落需要再核对一次船工的时间线。' : '',
    revision,
    content_hash: hash(content),
    status,
    committed_revision: committedRevision,
    needs_review: needsReview,
    updated_at: new Date(Date.now() - ageHours * 3600000).toISOString(),
  })

  const chapters = [
    mkChapter(
      'ch-1',
      1,
      '雾里来客',
      '林晚在雾夜抵达雾灯镇，找到守灯人沈砚；用半枚铜钥匙引出哥哥林渡之死。建立雾、灯、渡口的氛围，结尾留下“明天卯时见你哥”的钩子。',
      CH1,
      4,
      'committed',
      4,
      false,
      30,
    ),
    mkChapter(
      'ch-2',
      2,
      '灯下无人',
      '林晚进入林渡旧屋，发现被涂改的灯序册；夜里在祠堂目睹第二盏灯被船工浇灭。白天当众对质，沈砚承认想让林渡活着离开。结尾第二盏灯亮起，第一盏又灭。',
      CH2,
      2,
      'draft',
      null,
      false,
      6,
    ),
    mkChapter(
      'ch-3',
      3,
      '旧渡口',
      '第一盏灯灭，河水退去，露出旧桩与红绳。沈砚发烧，交代守灯人的禁忌。林渡的船从旧岸驶来，沈砚独自走入雾中。本章要收束第一卷，并让林晚第一次主动选择留下。',
      CH3,
      1,
      'draft',
      null,
      false,
      2,
    ),
  ]

  const checks = {
    'ch-1': makeCheck('ch-1', 4, hash(CH1), 3, 'pass', [], 1),
    'ch-2': makeCheck(
      'ch-2',
      2,
      hash(CH2),
      3,
      'warn',
      [
        {
          code: 'PLAN_COVERAGE',
          severity: 'warn',
          message: '章计划提到“当众对质”，正文中的对质缺少镇民的具体反应，覆盖度可能不足。',
          evidence: '人群安静下来。船工站在最外面，蓑衣上还在滴水。',
          payload: { plan_item: '白天当众对质', suggestion: '补充两到三个镇民的反应或一句窃窃私语。' },
        },
        {
          code: 'POV_DRIFT',
          severity: 'info',
          message: '对质段落短暂切到船工视角，提示：全文以林晚限知视角为主。',
          evidence: '他忽然笑了一声，说：“守灯人，你也要改规矩？”',
          payload: { paragraph: 9 },
        },
      ],
      2,
    ),
  }

  function makeCheck(chapterId, revision, contentHash, worldRevision, verdict, issues, minutesAgo) {
    return {
      id: `check-${chapterId}-${revision}`,
      chapter_id: chapterId,
      revision,
      content_hash: contentHash,
      world_revision: worldRevision,
      verdict,
      coverage: {
        plan: 0.86,
        characters: 1,
        world_facts: 0.93,
        pov: 0.8,
        outline: 1,
      },
      issues,
      created_at: new Date(Date.now() - minutesAgo * 60000).toISOString(),
    }
  }

  return {
    project,
    chapters,
    checks,
    ai: {
      base_url: '',
      model: 'demo-novel-v0.1',
      has_api_key: false,
      mode: 'demo',
    },
    apiKey: '',
    candidates: new Map(),
    commits: new Map(),
    activeProjectId: project.id,
    nextChapter: 4,
    projects: new Map([[project.id, { project, chapters, checks, nextChapter: 4 }]]),
  }
}

let state = seed()

function activeBundle() {
  return {
    project: state.project,
    chapters: state.chapters,
    checks: state.checks,
    nextChapter: state.nextChapter,
  }
}

/** 切换活动作品；每个作品保留自己的章节、检查与编号。 */
function activate(projectId) {
  if (!state.projects.has(projectId)) return false
  if (projectId === state.project.id) {
    state.activeProjectId = projectId
    return true
  }
  state.projects.set(state.project.id, activeBundle())
  const bundle = state.projects.get(projectId)
  state.project = bundle.project
  state.chapters = bundle.chapters
  state.checks = bundle.checks
  state.nextChapter = bundle.nextChapter
  state.activeProjectId = projectId
  state.candidates.clear()
  return true
}

const memoryFacts = [
  {
    ref: 'fact-1',
    summary: '雾灯镇霜降夜起要点亮七盏灯；灯在，河里的“归客”不上岸。',
    status: 'canon',
    chapter: 1,
    visibility: 'public',
  },
  {
    ref: 'fact-2',
    summary: '守灯人一脉单传，以左腕血养灯；沈砚已守灯十二年。',
    status: 'canon',
    chapter: 1,
    visibility: 'public',
  },
  {
    ref: 'fact-3',
    summary: '沈砚左腕的旧伤在灯灭之夜会重新渗血，且他会发烧。',
    status: 'canon',
    chapter: 2,
    visibility: 'author',
  },
  {
    ref: 'fact-4',
    summary: '林渡没有死在七月初七；他在河对岸的旧岸，只有灯全亮时渡船才能过去。',
    status: 'canon',
    chapter: 2,
    visibility: 'author',
  },
  {
    ref: 'fact-5',
    chapter: 2,
    content: '',
    subject: '沈砚',
    predicate: '持有',
    object: '半枚铜钥匙',
    status: 'canon',
    visibility: 'public',
  },
]

const memoryEvents = [
  {
    ref: 'event-1',
    chapter: 1,
    summary: '林晚在雾夜抵达雾灯镇，用半枚铜钥匙找到守灯人沈砚，得知哥哥林渡已“死”。',
    status: 'canon',
  },
  {
    ref: 'event-2',
    chapter: 2,
    summary: '林晚在祠堂目睹船工浇灭第二盏灯；次日当众对质，沈砚承认想让林渡活着离开。',
    status: 'canon',
  },
]

const memoryUnits = [
  {
    holder: 'char-lin',
    ref: 'unit-lin-1',
    chapter: 1,
    summary: '林晚认为沈砚知道哥哥的死因，但他在隐瞒。',
    belief: '沈砚在替什么人守秘密；哥哥留下的半枚钥匙是突破口。',
    status: 'active',
    visible_props: { 随身物: ['半枚铜钥匙', '旧皮箱', '录音笔'], 外表: '黑色风衣，鞋底沾着河泥' },
  },
  {
    holder: 'char-lin',
    ref: 'unit-lin-2',
    chapter: 2,
    summary: '林晚确认船工在七月初七值守第二盏灯，并亲眼看见他浇灭灯。',
    belief: '船工不是独自行动，镇上还有其他人知道灯序被改。',
    status: 'active',
    visible_props: { 持有物: ['被撕下的半页灯序', '林渡的册子'] },
  },
  {
    holder: 'char-shen',
    ref: 'unit-shen-1',
    chapter: 1,
    summary: '沈砚认出林晚是林渡的妹妹，也认出她手里的半枚钥匙。',
    belief: '林渡还是把妹妹卷进来了；不能让林晚走上她哥的路。',
    status: 'active',
    visible_props: { 持有物: ['铜灯', '另一半铜钥匙'], 可见伤口: '左腕旧伤，缠着旧布' },
  },
  {
    holder: 'char-shen',
    ref: 'unit-shen-2',
    chapter: 2,
    summary: '沈砚知道林渡没死，但不确定旧岸的“他”还是不是原来的林渡。',
    belief: '灯全亮之前不能说；说了，林晚会立刻渡河。',
    status: 'active',
    visible_props: { 持有物: ['铜灯'], 状态: '发烧，左腕渗血' },
  },
  {
    holder: 'char-boat',
    ref: 'unit-boat-1',
    chapter: 2,
    summary: '船工受镇上某人指使，在七月初七浇灭第二盏灯。',
    belief: '只要每年照旧献灯，河里的东西就不会找上他的家人。',
    status: 'active',
    visible_props: { 持有物: ['蓑衣', '水桶', '半页灯序'], 可见状态: '蓑衣滴水' },
  },
]

/* ------------------------------------------------------------------ */
/* Fixture API                                                        */
/* ------------------------------------------------------------------ */

function findChapter(id) {
  return state.chapters.find((chapter) => chapter.id === id) || null
}

function projectPayload() {
  return state.project
}

function chapterEnvelope(chapter) {
  return { chapter, check: state.checks[chapter.id] || null }
}

function markdownFilename(project, suffix) {
  return `${project.title}-${suffix}.md`
}

function disposition(filename) {
  return `attachment; filename="novel-studio.md"; filename*=UTF-8''${encodeURIComponent(filename)}`
}

function exportContent() {
  const committed = state.chapters.filter((chapter) => chapter.status === 'committed')
  const lines = [`# ${state.project.title}`, '', state.project.genre ? `**题材**：${state.project.genre}` : '', '']
  if (state.project.premise) lines.push(`> ${state.project.premise}`, '')
  lines.push('---', '')
  if (committed.length === 0) lines.push('（暂无已签收章节）', '')
  committed.forEach((chapter) => {
    lines.push(`## 第 ${chapter.number} 章　${chapter.title || '未命名章节'}`, '', chapter.content.trim(), '')
    if (chapter.annotations.trim()) {
      lines.push(`<!-- 编辑批注：${chapter.annotations.trim()} -->`, '')
    }
  })
  return lines.join('\n')
}

function exportReport() {
  const lines = [`# ${state.project.title} · 检查报告`, '', `世界版本：r${state.project.world_revision}`, '']
  const committed = state.chapters.filter((chapter) => chapter.status === 'committed')
  if (committed.length === 0) lines.push('（暂无已签收章节）', '')
  committed.forEach((chapter) => {
    const check = state.checks[chapter.id]
    lines.push(`## 第 ${chapter.number} 章　${chapter.title || '未命名章节'}`, '')
    lines.push(`- revision：r${chapter.revision}`)
    lines.push(`- content_hash：\`${chapter.content_hash}\``)
    lines.push(`- 检查：${check ? `${check.verdict}（check_id: ${check.id}）` : '无检查记录'}`)
    if (check) {
      lines.push(`- 覆盖度：${JSON.stringify(check.coverage)}`)
      lines.push('')
      if (check.issues.length === 0) lines.push('未发现问题。')
      check.issues.forEach((issue) => {
        lines.push(`- [${issue.severity}] ${issue.code}：${issue.message}`)
        if (issue.evidence) lines.push(`  - 证据：${issue.evidence}`)
      })
    }
    lines.push('')
  })
  return lines.join('\n')
}

async function fixtureApi(req, res, url) {
  const pathname = url.pathname

  if (pathname === '/api/health') {
    return json(res, 200, { ok: true, version: '0.1.0', fixture: true })
  }

  // Legacy writing-page fixtures have no steward jobs or adopted baselines.
  // Steward mutations are covered by the isolated real-backend browser test.
  if (pathname === '/api/v2/steward' && req.method === 'GET') {
    return json(res, 200, { jobs: [], memories: [] })
  }

  if (pathname === '/__fixture/reset' && req.method === 'POST') {
    state = seed()
    return json(res, 200, { ok: true })
  }

  if (pathname === '/__fixture/state') {
    return json(res, 200, {
      world_revision: state.project.world_revision,
      chapters: state.chapters.map((chapter) => ({
        id: chapter.id,
        revision: chapter.revision,
        status: chapter.status,
        needs_review: chapter.needs_review,
      })),
      ai: state.ai,
      candidates: state.candidates.size,
    })
  }

  if (pathname === '/api/bootstrap' && req.method === 'GET') {
    return json(res, 200, {
      projects: [...state.projects.values()].map((bundle) => bundle.project),
      active_project_id: state.activeProjectId,
      ai: state.ai,
    })
  }

  if (pathname === '/api/projects' && req.method === 'POST') {
    const body = await readBody(req)
    if (!body.title || !String(body.title).trim()) {
      return fail(res, 400, 'INVALID_TITLE', '书名不能为空。', { field: 'title' })
    }
    // 新建作品前，先把当前活动作品的章节/检查快照进项目表。
    state.projects.set(state.project.id, activeBundle())
    const project = {
      id: `proj-${randomUUID()}`,
      title: String(body.title).trim(),
      genre: String(body.genre || ''),
      premise: String(body.premise || ''),
      world: '',
      outline: '',
      characters: [],
      world_revision: 1,
      created_at: now(),
      updated_at: now(),
    }
    state.project = project
    state.chapters = []
    state.checks = {}
    state.activeProjectId = project.id
    state.nextChapter = 1
    state.projects.set(project.id, activeBundle())
    return json(res, 201, project)
  }

  if (pathname === '/api/settings/ai') {
    if (req.method === 'GET') return json(res, 200, state.ai)
    if (req.method === 'PUT') {
      const body = await readBody(req)
      const mode = String(body.mode || state.ai.mode)
      if (!['unconfigured', 'remote', 'demo'].includes(mode)) {
        return fail(res, 400, 'INVALID_MODE', 'mode 必须是 unconfigured、remote 或 demo。', { field: 'mode' })
      }
      if (body.base_url !== undefined) state.ai.base_url = String(body.base_url)
      if (body.model !== undefined) state.ai.model = String(body.model)
      state.ai.mode = mode
      if (body.api_key !== undefined) {
        const key = String(body.api_key)
        state.apiKey = key
        state.ai.has_api_key = key.length > 0
      }
      if (mode === 'remote' && (!state.ai.base_url || !state.ai.model)) {
        return fail(res, 400, 'INVALID_AI_SETTINGS', '远端模式需要 base_url 与 model。')
      }
      return json(res, 200, state.ai)
    }
  }

  const projectMatch = pathname.match(/^\/api\/projects\/([^/]+)$/)
  if (projectMatch) {
    const projectId = decodeURIComponent(projectMatch[1])
    if (!activate(projectId)) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', { project_id: projectId })
    }
    if (req.method === 'GET') {
      return json(res, 200, { project: state.project, chapters: state.chapters })
    }
    if (req.method === 'PUT') {
      const body = await readBody(req)
      if (!body.title || !String(body.title).trim()) {
        return fail(res, 400, 'INVALID_TITLE', '书名不能为空。', { field: 'title' })
      }
      const worldChanged =
        (body.world !== undefined && String(body.world) !== state.project.world) ||
        (body.characters !== undefined && JSON.stringify(body.characters) !== JSON.stringify(state.project.characters))
      state.project = {
        ...state.project,
        title: String(body.title).trim(),
        genre: String(body.genre ?? state.project.genre),
        premise: String(body.premise ?? state.project.premise),
        world: String(body.world ?? state.project.world),
        outline: String(body.outline ?? state.project.outline),
        characters: Array.isArray(body.characters) ? body.characters : state.project.characters,
        world_revision: state.project.world_revision + (worldChanged ? 1 : 0),
        updated_at: now(),
      }
      return json(res, 200, state.project)
    }
  }

  const exportMatch = pathname.match(/^\/api\/projects\/([^/]+)\/(export|report)$/)
  if (exportMatch && req.method === 'GET') {
    if (!activate(decodeURIComponent(exportMatch[1]))) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', {})
    }
    const kind = exportMatch[2]
    const text = kind === 'export' ? exportContent() : exportReport()
    const filename = markdownFilename(state.project, kind === 'export' ? '正文' : '检查报告')
    const data = Buffer.from(text, 'utf8')
    res.writeHead(200, {
      'content-type': 'text/markdown; charset=utf-8',
      'content-length': data.length,
      'content-disposition': disposition(filename),
      'cache-control': 'no-store',
    })
    res.end(data)
    return
  }

  const chaptersMatch = pathname.match(/^\/api\/projects\/([^/]+)\/chapters$/)
  if (chaptersMatch && req.method === 'POST') {
    if (!activate(decodeURIComponent(chaptersMatch[1]))) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', {})
    }
    const body = await readBody(req)
    const number = state.nextChapter
    state.nextChapter += 1
    const chapter = {
      id: `ch-${number}-${randomUUID().slice(0, 6)}`,
      project_id: state.project.id,
      number,
      title: String(body.title || `第${number}章`),
      plan: String(body.plan || ''),
      content: '',
      annotations: '',
      revision: 1,
      content_hash: hash(''),
      status: 'draft',
      committed_revision: null,
      needs_review: false,
      updated_at: now(),
    }
    state.chapters.push(chapter)
    state.project.updated_at = now()
    return json(res, 201, chapter)
  }

  const chapterMatch = pathname.match(/^\/api\/projects\/([^/]+)\/chapters\/([^/]+)$/)
  if (chapterMatch) {
    if (!activate(decodeURIComponent(chapterMatch[1]))) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', {})
    }
    const chapter = findChapter(decodeURIComponent(chapterMatch[2]))
    if (!chapter) return fail(res, 404, 'CHAPTER_NOT_FOUND', '章节不存在。', {})
    if (req.method === 'GET') return json(res, 200, chapterEnvelope(chapter))
    if (req.method === 'PUT') {
      const body = await readBody(req)
      const expected = Number(body.expected_revision)
      if (!Number.isInteger(expected)) {
        return fail(res, 400, 'INVALID_REVISION', 'expected_revision 必须是整数。', {})
      }
      if (expected !== chapter.revision) {
        return fail(res, 409, 'STALE_REVISION', '章节已在别处更新，请先载入最新版本。', {
          current_revision: chapter.revision,
        })
      }
      if (body.title !== undefined) chapter.title = String(body.title)
      if (body.plan !== undefined) chapter.plan = String(body.plan)
      if (body.annotations !== undefined) chapter.annotations = String(body.annotations)
      if (body.content !== undefined) {
        const content = String(body.content)
        if (content !== chapter.content && chapter.status === 'committed') {
          chapter.status = 'draft'
        }
        chapter.content = content
      }
      chapter.revision += 1
      chapter.content_hash = hash(chapter.content)
      chapter.updated_at = now()
      state.project.updated_at = now()
      return json(res, 200, chapter)
    }
  }

  const actionMatch = pathname.match(/^\/api\/projects\/([^/]+)\/chapters\/([^/]+)\/(check|commit|generate)$/)
  if (actionMatch && req.method === 'POST') {
    if (!activate(decodeURIComponent(actionMatch[1]))) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', {})
    }
    const action = actionMatch[3]
    const chapter = findChapter(decodeURIComponent(actionMatch[2]))
    if (!chapter) return fail(res, 404, 'CHAPTER_NOT_FOUND', '章节不存在。', {})
    const body = await readBody(req)

    if (action === 'check') {
      const expected = Number(body.expected_revision)
      if (expected !== chapter.revision) {
        return fail(res, 409, 'STALE_REVISION', '检查基于旧 revision，请刷新后重试。', {
          current_revision: chapter.revision,
        })
      }
      const issues = []
      let verdict = 'pass'
      if (chapter.content.trim().length < 60) {
        verdict = 'insufficient'
        issues.push({
          code: 'INSUFFICIENT_CONTENT',
          severity: 'info',
          message: '正文过短，覆盖度不足以判断本章是否完成计划。',
          evidence: `当前 ${chapter.content.trim().length} 字`,
          payload: { min_chars: 60 },
        })
      } else if (chapter.content.includes('冲突设定') || chapter.content.includes('<ERROR>')) {
        verdict = 'fail'
        issues.push({
          code: 'WORLD_CONFLICT',
          severity: 'error',
          message: '正文与已签收世界设定冲突：守灯人不能离开渡口，但此处写到沈砚已离镇三日。',
          evidence: chapter.content.slice(0, 48),
          payload: { fact_ref: 'fact-2', expected: '沈砚留在渡口守灯', found: '沈砚离镇三日' },
        })
      } else {
        if (!chapter.plan.trim()) {
          verdict = 'warn'
          issues.push({
            code: 'PLAN_MISSING',
            severity: 'warn',
            message: '本章缺少章计划，检查无法核对事件与人物变化是否覆盖。',
            evidence: 'plan 为空',
            payload: { field: 'plan' },
          })
        }
        if (/灯/.test(chapter.content) && /熄灭|灭了/.test(chapter.content)) {
          verdict = 'warn'
          issues.push({
            code: 'MOTIF_REUSE',
            severity: 'warn',
            message: '核心意象“灯”出现频次较高，且有两次“熄灭/灭了”的相似描写，建议合并或改写。',
            evidence: chapter.content.includes('第一盏灯的火苗晃了一下') ? '第一盏灯的火苗晃了一下。然后灭了。' : '灯灭了',
            payload: { motif: '灯', suggestion: '保留最强的一次熄灭，其余改为温度、气味或声音。' },
          })
        }
        if (chapter.content.length > 1200) {
          issues.push({
            code: 'LONG_CHAPTER',
            severity: 'info',
            message: '本章超过 1200 字，信息密度较高；提示可分场或补充留白。',
            evidence: `${chapter.content.length} 字符`,
            payload: { chars: chapter.content.length },
          })
        }
      }
      const check = {
        id: `check-${randomUUID().slice(0, 8)}`,
        chapter_id: chapter.id,
        revision: chapter.revision,
        content_hash: chapter.content_hash,
        world_revision: state.project.world_revision,
        verdict,
        coverage: {
          plan: chapter.plan.trim() ? 0.86 : 0,
          characters: 1,
          world_facts: 0.93,
          pov: 0.8,
          outline: 1,
        },
        issues,
        created_at: now(),
      }
      state.checks[chapter.id] = check
      return json(res, 200, check)
    }

    if (action === 'generate') {
      const expected = Number(body.expected_revision)
      if (expected !== chapter.revision) {
        return fail(res, 409, 'STALE_REVISION', '候选绑定旧 revision，请先保存当前修改。', {
          current_revision: chapter.revision,
        })
      }
      if (state.ai.mode === 'remote') {
        return fail(res, 502, 'AI_UNAVAILABLE', '本地 fixture 不调用真实模型；请使用演示模式或真实后端。', {})
      }
      const task = body.task === 'revise' ? 'revise' : 'draft'
      const instruction = String(body.instruction || '')
      const revision = chapter.revision
      const content =
        task === 'revise'
          ? `（演示候选 · 未调用真实模型）\n\n${chapter.content.trim().slice(0, 180)}……\n\n【修订示范】\n\n雾从河心漫上来时，林晚正站在第七盏灯下。灯影被风吹得偏了一寸，她伸手扶住，指尖沾了一层冷油。远处旧渡口传来一声钟响，只响了一下，就断了。\n\n她没有回头。身后，沈砚的脚步声停在雾里。\n\n“你哥当年也这样听过钟。”他说。\n\n林晚把半枚铜钥匙攥进掌心。铜齿硌着掌纹，像一句没有说完的话。`
          : `（演示候选 · 未调用真实模型）\n\n${chapter.plan ? `本章按计划推进：${chapter.plan}\n\n` : ''}雾在卯时之前退过一次，又漫回来。\n\n林晚沿着旧渡口的石阶往下走，数到第十三阶时，看见沈砚蹲在河滩上。他的铜灯放在脚边，灯芯烧出一截黑灰，左腕的旧布被河水浸透了，颜色深得像墨。\n\n“第二盏灯不是船工一个人灭的。”他说。\n\n林晚没有立刻接话。她把册子翻到被撕掉的那一页，对着天光看纸背留下的压痕——上面有一个浅浅的指纹，还有半行被墨盖住的字。\n\n“镇上还有第三个人知道灯序。”\n\n沈砚抬起头。雾从他身后推过来，把两个人之间的距离压得很窄。远处，祠堂的钟忽然响了一声。\n\n这一声比昨夜长。\n\n林晚看见沈砚的手按在铜灯上，指节一寸寸收紧。\n\n“走。”他说，“灯要灭了。”`
      const candidate = {
        candidate_id: `cand-${randomUUID().slice(0, 8)}`,
        chapter_id: chapter.id,
        revision,
        world_revision: state.project.world_revision,
        content,
        mode: 'demo',
        model: 'demo-novel-v0.1',
        context_summary: `演示上下文：作品《${state.project.title}》、第 ${chapter.number} 章计划、已签收事实 ${memoryFacts.length} 条；未调用网络。${instruction ? `指令：${instruction}` : ''}`,
      }
      state.candidates.set(candidate.candidate_id, candidate)
      return json(res, 200, candidate)
    }

    if (action === 'commit') {
      const expected = Number(body.expected_revision)
      const checkId = String(body.check_id || '')
      const idempotencyKey = String(body.idempotency_key || '')
      if (!idempotencyKey) {
        return fail(res, 400, 'MISSING_IDEMPOTENCY_KEY', '签收必须携带 idempotency_key。', {})
      }
      if (state.commits.has(idempotencyKey)) {
        return json(res, 200, state.commits.get(idempotencyKey))
      }
      if (!Number.isInteger(expected) || expected !== chapter.revision) {
        return fail(res, 409, 'STALE_REVISION', '章节 revision 已变化，签收被拒绝。', {
          current_revision: chapter.revision,
        })
      }
      const check = state.checks[chapter.id]
      if (!check || check.id !== checkId) {
        return fail(res, 409, 'CHECK_NOT_FOUND', '找不到与该章节匹配的检查结果。', { check_id: checkId })
      }
      if (check.revision !== chapter.revision || check.content_hash !== chapter.content_hash) {
        return fail(res, 409, 'CHECK_STALE', '检查结果与当前正文不一致，请重新检查。', {
          check_revision: check.revision,
          current_revision: chapter.revision,
        })
      }
      if (check.verdict === 'fail' || check.verdict === 'error' || check.issues.some((issue) => issue.severity === 'error')) {
        return fail(res, 422, 'CHECK_BLOCKED', '检查存在错误级问题，不能签收。', { check_id: check.id })
      }
      const needsAck = check.verdict === 'warn' || check.verdict === 'insufficient'
      if (needsAck) {
        if (body.acknowledge_insufficient !== true || !String(body.acknowledgement_reason || '').trim()) {
          return fail(res, 422, 'ACK_REQUIRED', '该检查结果为警告/信息不足，签收需承认问题并填写理由。', {
            verdict: check.verdict,
          })
        }
      }
      const previousCommitted = chapter.status === 'committed'
      chapter.status = 'committed'
      chapter.committed_revision = chapter.revision
      chapter.needs_review = false
      chapter.updated_at = now()
      state.project.world_revision += 1
      state.project.updated_at = now()
      const affected = state.chapters.filter((item) => item.number > chapter.number).map((item) => item.number)
      state.chapters
        .filter((item) => item.number > chapter.number)
        .forEach((item) => {
          item.needs_review = true
        })
      const result = {
        chapter,
        world_revision: state.project.world_revision,
        affected_chapters: affected,
        readiness: 'ready',
      }
      state.commits.set(idempotencyKey, result)
      void previousCommitted
      return json(res, 200, result)
    }
  }

  const memoryMatch = pathname.match(/^\/api\/projects\/([^/]+)\/memory$/)
  if (memoryMatch && req.method === 'GET') {
    if (!activate(decodeURIComponent(memoryMatch[1]))) {
      return fail(res, 404, 'PROJECT_NOT_FOUND', '作品不存在。', {})
    }
    const holder = url.searchParams.get('holder') || 'god'
    const chapterParam = url.searchParams.get('chapter')
    const committed = state.chapters.filter((item) => item.status === 'committed')
    const latest = committed.length ? committed[committed.length - 1].number : 1
    const chapterNumber = chapterParam ? Number(chapterParam) : latest
    const isGod = holder === 'god'
    const character = state.project.characters.find((item) => item.id === holder)
    if (!isGod && !character) {
      return fail(res, 404, 'HOLDER_NOT_FOUND', '指定的记忆持有者不存在。', { holder })
    }
    const facts = isGod
      ? memoryFacts.filter((fact) => fact.chapter <= chapterNumber)
      : memoryFacts.filter((fact) => fact.visibility === 'public' && fact.chapter <= chapterNumber)
    const events = memoryEvents.filter((event) => event.chapter <= chapterNumber)
    const units = isGod
      ? []
      : memoryUnits.filter((unit) => unit.holder === holder && unit.chapter <= chapterNumber)
    return json(res, 200, {
      world_revision: state.project.world_revision,
      chapter: chapterNumber,
      holder,
      characters: state.project.characters.map((item) => ({ id: item.id, name: item.name })),
      facts,
      events,
      units,
      coverage: { facts: facts.length, events: events.length, units: units.length },
      readiness: 'ready',
      empty: facts.length === 0 && events.length === 0 && units.length === 0,
    })
  }

  return fail(res, 404, 'NOT_FOUND', '接口不存在。', { path: pathname })
}

/* ------------------------------------------------------------------ */
/* Static files / proxy                                               */
/* ------------------------------------------------------------------ */

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.json': 'application/json; charset=utf-8',
  '.woff2': 'font/woff2',
}

function serveStatic(res, pathname) {
  const normalized = path.normalize(decodeURIComponent(pathname)).replace(/^([/\\])+/, '')
  const target = path.join(dist, normalized)
  if (!target.startsWith(dist)) {
    res.writeHead(403)
    res.end('Forbidden')
    return
  }
  fs.stat(target, (err, stat) => {
    if (!err && stat.isFile()) {
      res.writeHead(200, {
        'content-type': MIME[path.extname(target).toLowerCase()] || 'application/octet-stream',
        'cache-control': 'no-cache',
      })
      fs.createReadStream(target).pipe(res)
      return
    }
    const index = path.join(dist, 'index.html')
    fs.stat(index, (indexErr) => {
      if (indexErr) {
        res.writeHead(503, { 'content-type': 'text/plain; charset=utf-8' })
        res.end('dist/index.html 不存在，请先运行 npm run build。')
        return
      }
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-cache' })
      fs.createReadStream(index).pipe(res)
    })
  })
}

function proxyApi(req, res) {
  const target = new URL(req.url, backend)
  const upstream = http.request(
    target,
    {
      method: req.method,
      headers: { ...req.headers, host: target.host },
    },
    (response) => {
      res.writeHead(response.statusCode || 502, response.headers)
      response.pipe(res)
    },
  )
  upstream.on('error', (error) => {
    fail(res, 502, 'BACKEND_UNREACHABLE', `无法连接真实后端：${error.message}`, { backend })
  })
  req.pipe(upstream)
}

const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', `http://127.0.0.1:${port}`)
  const isApi = url.pathname.startsWith('/api/') || url.pathname.startsWith('/__fixture/')
  if (isApi) {
    if (fixture) {
      fixtureApi(req, res, url).catch((error) => {
        fail(res, error.status || 500, error.code || 'INTERNAL', error.message || '内部错误', {})
      })
    } else if (real) {
      if (url.pathname.startsWith('/__fixture/')) return fail(res, 404, 'NOT_FOUND', '真实模式没有 fixture 接口。')
      proxyApi(req, res)
    } else {
      fail(res, 503, 'MODE_NOT_SET', '请用 --fixture 或 --real 启动。')
    }
    return
  }
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.writeHead(405)
    res.end('Method Not Allowed')
    return
  }
  serveStatic(res, url.pathname)
})

server.listen(port, '127.0.0.1', () => {
  const modeLabel = fixture ? 'fixture API（仅测试）' : real ? `proxy -> ${backend}` : 'static only'
  console.log(`[novel-studio-web] http://127.0.0.1:${port} (${modeLabel})`)
})

for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => {
    server.close(() => process.exit(0))
  })
}
