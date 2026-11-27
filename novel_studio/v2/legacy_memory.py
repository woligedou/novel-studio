"""将签收规则库的人物认知接到作者侧查询；只重放任务时点之前的版本。"""
from __future__ import annotations

from .. import memory, repo
from ..util import canonical_json, sha256_text
from . import attribution


def character_records(conn, data_dir, pid, before, characters, *, exclude_chapters=()):
    # 不能直接读取包含未来章节的最新快照；部分旧角色档案和关系并非时态表。
    prefix, _ = repo.committed_sources(conn, pid, before)
    boundary = next((i for i, row in enumerate(prefix) if row['chapter_id'] in exclude_chapters), len(prefix))
    prefix = prefix[:boundary]
    if not prefix:
        return []
    versions = [repo.version_payload(row) for row in prefix]
    for version in versions:
        binding = attribution.binding(conn, pid, version)
        version['dialogue_attributions'] = attribution.memory_records(version['content'], binding, characters)
    result = []
    with memory.staging(data_dir, versions, purpose='agent-read') as (vault, _):
        chapter = versions[-1]['number']
        for character in memory._char_list(vault):
            holder = character['id']
            view = vault.view_character(holder, chapter)
            if not view['units']:
                continue
            units = []
            for unit in view['units']:
                item = dict(unit)
                # 引用不等于全知：只展开已获知属性的事实，不展开事件的全知摘要。
                if (unit['ref_kind'] == 'world_fact' and unit.get('retrievable')
                        and unit.get('belief') is None and unit.get('distortion') is None):
                    fact = vault.conn.execute('SELECT * FROM world_fact WHERE fact_id=?', (unit['ref_id'],)).fetchone()
                    if fact and fact['prop_key'] in unit.get('visible_props', []):
                        item['known_fact'] = {key: fact[key] for key in ('subject', 'predicate', 'object', 'prop_key')}
                units.append(item)
            content = canonical_json({'holder': holder, 'as_of_chapter': chapter, 'units': units,
                'meaning': '签收规则库的角色认知；belief/distortion 不是世界事实，frozen/suppressed 不等于可准确复述；未列出不等于明确不知。'})
            result.append({'id': 'vault:' + holder, 'title': character['name'] + ' · 签收规则认知',
                           'content': content, 'kind': 'knowledge', 'holder': holder,
                           'revision': sha256_text(content), 'source': 'signed-vault', 'chapter_number': chapter})
    return result
