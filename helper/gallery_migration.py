"""Gallery schema upgrades. Caller owns the transaction, including startup recovery."""

import json


JOBS = """CREATE TABLE IF NOT EXISTS gallery_jobs (
    config_id INTEGER PRIMARY KEY AUTOINCREMENT, group_id INTEGER NOT NULL,
    config TEXT NOT NULL, next_at REAL NOT NULL, running_id INTEGER,
    last_error TEXT, updated_at TEXT NOT NULL)"""
STATS = """CREATE TABLE IF NOT EXISTS gallery_stats (
    config_id INTEGER NOT NULL, bucket INTEGER NOT NULL, counts TEXT NOT NULL,
    PRIMARY KEY(config_id,bucket))"""
RUNS = """CREATE TABLE IF NOT EXISTS gallery_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, config_id INTEGER NOT NULL, group_id INTEGER NOT NULL,
    title TEXT NOT NULL, model TEXT NOT NULL, prompt TEXT NOT NULL,
    created_at TEXT NOT NULL, finished_at TEXT, latency_ms INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL, kind TEXT, mime TEXT, content TEXT, error TEXT, diagnostic TEXT,
    storage_bytes INTEGER NOT NULL DEFAULT 0, round_id INTEGER,
    reasoning_effort TEXT NOT NULL DEFAULT 'default')"""


def _columns(db, table):
    return {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}


def prepare_schema(db):
    # Python sqlite3 does not start a transaction for DDL. Never use executescript
    # here: it can commit a partially migrated database before recovery succeeds.
    db.execute('BEGIN IMMEDIATE')
    old_jobs = _columns(db, 'gallery_jobs')
    legacy = bool(old_jobs and 'config_id' not in old_jobs)
    if legacy:
        db.execute('ALTER TABLE gallery_jobs RENAME TO gallery_jobs_legacy')
    db.execute(JOBS)
    if legacy:
        db.execute('''INSERT INTO gallery_jobs(config_id,group_id,config,next_at,running_id,last_error,updated_at)
                      SELECT group_id,group_id,config,next_at,running_id,last_error,updated_at FROM gallery_jobs_legacy''')
        db.execute('DROP TABLE gallery_jobs_legacy')

    # Existing configurations keep their schedules. New or changed setups need
    # an explicit successful preview before they can run periodically.
    if 'requires_test' not in _columns(db, 'gallery_jobs'):
        db.execute('ALTER TABLE gallery_jobs ADD COLUMN requires_test INTEGER NOT NULL DEFAULT 0')
    db.execute('''CREATE TABLE IF NOT EXISTS gallery_test_passes (
        setup TEXT PRIMARY KEY NOT NULL, tested_at TEXT NOT NULL)''')

    db.execute(RUNS)
    columns = _columns(db, 'gallery_runs')
    if 'config_id' not in columns:
        # Keep run IDs (and their AUTOINCREMENT high-water mark) in place.
        db.execute('ALTER TABLE gallery_runs ADD COLUMN config_id INTEGER NOT NULL DEFAULT 0')
        db.execute('UPDATE gallery_runs SET config_id=group_id')
    for name, definition in [('round_id', 'INTEGER'), ('reasoning_effort', "TEXT NOT NULL DEFAULT 'default'"), ('diagnostic', 'TEXT')]:
        if name not in columns:
            db.execute(f'ALTER TABLE gallery_runs ADD COLUMN {name} {definition}')
    # Feed summaries must not open the prompt or artwork to determine preview size.
    # The sentinel also picks up rows an older release inserted after a downgrade.
    if 'body_bytes' not in columns:
        db.execute('ALTER TABLE gallery_runs ADD COLUMN body_bytes INTEGER NOT NULL DEFAULT -1')
    db.execute('UPDATE gallery_runs SET body_bytes=coalesce(length(CAST(content AS BLOB)),0) WHERE body_bytes=-1')
    db.execute('DROP INDEX IF EXISTS gallery_group_history')
    db.execute('CREATE INDEX IF NOT EXISTS gallery_config_history ON gallery_runs(config_id,id DESC)')
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS gallery_single_running ON gallery_runs((1)) WHERE status='running'")

    if 'group_id' in _columns(db, 'gallery_stats'):
        db.execute('ALTER TABLE gallery_stats RENAME TO gallery_stats_legacy')
        db.execute(STATS)
        db.execute('INSERT INTO gallery_stats SELECT group_id,bucket,counts FROM gallery_stats_legacy')
        db.execute('DROP TABLE gallery_stats_legacy')
    else:
        db.execute(STATS)
    db.execute('''CREATE TABLE IF NOT EXISTS gallery_comparison (
        id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, next_at REAL NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS gallery_rounds (
        id INTEGER PRIMARY KEY AUTOINCREMENT, prompt TEXT NOT NULL,
        items TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT)''')
    if legacy:
        comparison = db.execute('SELECT config FROM gallery_comparison WHERE id=1').fetchone()
        if comparison:
            cfg = json.loads(comparison[0])
            cfg['config_ids'] = cfg.pop('group_ids')
            db.execute('UPDATE gallery_comparison SET config=? WHERE id=1', (json.dumps(cfg),))
        for row in db.execute('SELECT id,items FROM gallery_rounds').fetchall():
            items = json.loads(row['items'])
            for item in items:
                item['config_id'] = item['group_id']
            db.execute('UPDATE gallery_rounds SET items=? WHERE id=?', (json.dumps(items), row['id']))
