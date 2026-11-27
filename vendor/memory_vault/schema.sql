-- 角色记忆体 MVP · 数据库模式（规格 v2.0 §2）
-- 恰好 13 张表；没有多版本表、没有依赖图、没有 character_state 表。
PRAGMA foreign_keys = OFF;

CREATE TABLE IF NOT EXISTS chapter (
  chapter_no INTEGER PRIMARY KEY,
  version INTEGER NOT NULL DEFAULT 1,      -- 仅作备份标记，不提供多版本查询
  story_time_start INTEGER,
  story_time_end INTEGER,
  content TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  note TEXT
);

CREATE TABLE IF NOT EXISTS world_fact (
  fact_id TEXT PRIMARY KEY,
  subject TEXT NOT NULL,
  predicate TEXT NOT NULL,
  object TEXT NOT NULL,
  prop_key TEXT NOT NULL,
  story_time INTEGER,
  chapter_no INTEGER NOT NULL,
  superseded_by TEXT
);

CREATE TABLE IF NOT EXISTS assertion (
  assertion_id TEXT PRIMARY KEY,
  speaker_id TEXT,                         -- NULL = 无归属/叙述者
  channel TEXT NOT NULL,                   -- speech|thought|narration|letter|inner
  proposition TEXT NOT NULL,
  props TEXT NOT NULL,                     -- JSON: prop_key[]
  intent TEXT NOT NULL,                    -- claim|lie|guess|mistake|uncertain|pov
  author_explained INTEGER NOT NULL DEFAULT 0,
  author_note TEXT,
  audience_ids TEXT,
  story_time INTEGER,
  chapter_no INTEGER NOT NULL,
  scene_seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS event (
  event_id TEXT PRIMARY KEY,
  chapter_no INTEGER NOT NULL,
  story_time INTEGER,
  summary TEXT NOT NULL,
  location TEXT,
  props TEXT NOT NULL,                     -- JSON: prop_key[]
  superseded_by TEXT
);

CREATE TABLE IF NOT EXISTS participation (
  event_id TEXT NOT NULL,
  char_id TEXT NOT NULL,
  role TEXT NOT NULL,                      -- principal|secondary|witness|mentioned|absent
  PRIMARY KEY (event_id, char_id)
);

CREATE TABLE IF NOT EXISTS acquisition (
  acq_id TEXT PRIMARY KEY,
  holder_id TEXT NOT NULL,
  ref_kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  source TEXT NOT NULL,                    -- lived|witnessed|told|inferred|read
  told_by_id TEXT,
  scope TEXT NOT NULL,                     -- full|partial|identity_only
  visible_props TEXT NOT NULL,             -- JSON: 明确知道哪些 prop_key
  confidence REAL NOT NULL,
  story_time INTEGER,
  chapter_no INTEGER NOT NULL,
  scene_seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS relation_truth (
  relation_id TEXT PRIMARY KEY,
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  type TEXT NOT NULL,
  attitude INTEGER,
  since_story_time INTEGER,
  evidence_chapter INTEGER,
  evidence_quote TEXT
);

CREATE TABLE IF NOT EXISTS character_profile (
  char_id TEXT PRIMARY KEY,
  names TEXT NOT NULL,                     -- JSON: 正名/别名/称谓/禁用称谓
  age INTEGER,
  age_basis_story_time INTEGER,
  identity TEXT,
  tier TEXT NOT NULL DEFAULT 'minor',
  voice TEXT,
  status TEXT NOT NULL DEFAULT 'alive',
  status_chapter INTEGER
);

CREATE TABLE IF NOT EXISTS promise (
  promise_id TEXT PRIMARY KEY,
  promisor_id TEXT NOT NULL,
  promisee_id TEXT,
  content TEXT NOT NULL,
  props TEXT NOT NULL,
  deadline_chapter INTEGER,
  deadline_story_time INTEGER,
  status TEXT NOT NULL,                    -- open|kept|broken|cancelled
  evidence_chapter INTEGER
);

CREATE TABLE IF NOT EXISTS ledger (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  tx_id TEXT NOT NULL,
  cmd_id TEXT NOT NULL,
  op TEXT NOT NULL,
  target_table TEXT NOT NULL,
  target_id TEXT NOT NULL,
  before TEXT,
  after TEXT,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS command_log (
  cmd_id TEXT PRIMARY KEY,
  op TEXT NOT NULL,
  idem_key TEXT NOT NULL UNIQUE,
  request_hash TEXT NOT NULL,
  result_json TEXT NOT NULL,
  tx_id TEXT NOT NULL,
  ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS belief_event (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  holder_id TEXT NOT NULL,
  kind TEXT NOT NULL,                      -- acquire|revise|distort|exempt|suppress|recall
  ref_kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  payload TEXT NOT NULL,                   -- JSON，逐 kind 必填
  story_time INTEGER,
  chapter_no INTEGER NOT NULL,
  scene_seq INTEGER NOT NULL,
  idem_key TEXT NOT NULL UNIQUE,
  created_by TEXT NOT NULL,
  ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_unit (
  holder_id TEXT NOT NULL,
  ref_kind TEXT NOT NULL,
  ref_id TEXT NOT NULL,
  visible_props TEXT NOT NULL,
  belief TEXT,
  distortion TEXT,
  confidence REAL NOT NULL,
  source TEXT NOT NULL,
  acquired_at_story_time INTEGER,
  S REAL NOT NULL,
  D REAL NOT NULL,
  last_recall_story_time INTEGER,
  reps INTEGER NOT NULL DEFAULT 0,
  hard INTEGER NOT NULL DEFAULT 0,
  exempt INTEGER NOT NULL DEFAULT 0,
  suppressed INTEGER NOT NULL DEFAULT 0,
  derived_seq INTEGER NOT NULL,
  PRIMARY KEY (holder_id, ref_kind, ref_id)
);

-- 派生查询用的普通索引（不属于"表"）。
CREATE INDEX IF NOT EXISTS idx_world_fact_chapter ON world_fact(chapter_no);
CREATE INDEX IF NOT EXISTS idx_assertion_chapter ON assertion(chapter_no);
CREATE INDEX IF NOT EXISTS idx_event_chapter ON event(chapter_no);
CREATE INDEX IF NOT EXISTS idx_acquisition_holder ON acquisition(holder_id);
CREATE INDEX IF NOT EXISTS idx_acquisition_chapter ON acquisition(chapter_no);
CREATE INDEX IF NOT EXISTS idx_belief_holder ON belief_event(holder_id);
CREATE INDEX IF NOT EXISTS idx_belief_chapter ON belief_event(chapter_no);
CREATE INDEX IF NOT EXISTS idx_belief_ref ON belief_event(holder_id, ref_kind, ref_id);
CREATE INDEX IF NOT EXISTS idx_ledger_cmd ON ledger(cmd_id);
