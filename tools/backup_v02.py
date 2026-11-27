"""Create a recoverable source snapshot and consistent SQLite backup before v0.2."""
from datetime import datetime
from pathlib import Path
import json
import sqlite3
import zipfile

root = Path(__file__).resolve().parents[1]
target = root / 'data' / 'repair-backups' / ('before-v02-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
target.mkdir(parents=True, exist_ok=False)
excluded = {'node_modules', '__pycache__', 'data', '.git', 'dist'}
with zipfile.ZipFile(target / 'source.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
    for path in root.rglob('*'):
        rel = path.relative_to(root)
        if not any(part in excluded or part.startswith('.nstest-') for part in rel.parts) and path.is_file():
            archive.write(path, str(rel))
db_path = root / 'data' / 'novel_studio.db'
if db_path.exists():
    with sqlite3.connect(str(db_path)) as source, sqlite3.connect(str(target / 'novel_studio.db')) as dest:
        source.backup(dest)
        counts = {table: source.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                  for table in ('projects', 'chapters', 'chapter_versions', 'candidates', 'commits')}
else:
    counts = {}
(target / 'manifest.json').write_text(json.dumps({'created_at': datetime.now().isoformat(), 'root': str(root), 'counts': counts}, ensure_ascii=False, indent=2), encoding='utf-8')
print(json.dumps({'backup': str(target), 'counts': counts}, ensure_ascii=False))
