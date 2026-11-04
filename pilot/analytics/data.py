from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import time
import urllib.request

import duckdb

from pilot import PROJECT_ROOT
from .common import append_json, experiment_dir, reference_queries, save_json, sha256


def prepare(plan: dict) -> dict:
    directory = experiment_dir(plan)
    raw = directory / 'raw'
    raw.mkdir(parents=True, exist_ok=True)
    database = directory / 'taxi.duckdb'
    manifest_path = directory / 'data_manifest.json'
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text())
        if sha256(database) != manifest['database_sha256']:
            raise ValueError('Existing database differs from manifest')
        for item in manifest['files']:
            if sha256(raw / item['name']) != item['sha256']:
                raise ValueError('Existing download differs from manifest')
        return manifest
    if database.exists():
        raise FileExistsError('Database without a manifest; inspect it before recovery')
    files = []
    for url in plan['dataset']['urls']:
        target = raw / url.rsplit('/', 1)[1]
        item = {'url': url, 'name': target.name}
        if not target.exists():
            print(f'Downloading {target.name}', flush=True)
            started = time.time()
            try:
                with urllib.request.urlopen(url, timeout=120) as response, target.with_suffix(target.suffix + '.part').open('wb') as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
                target.with_suffix(target.suffix + '.part').replace(target)
            except Exception as error:
                append_json(directory / 'setup_attempts.jsonl', dict(item, status='download_failed', error=repr(error)))
                raise
            item['downloaded_utc'] = datetime.fromtimestamp(started, timezone.utc).isoformat()
        else:
            item['downloaded_utc'] = None
            item['source_status'] = 'existing_setup_download_verified_by_database_reader'
        item.update(bytes=target.stat().st_size, sha256=sha256(target))
        files.append(item)
        append_json(directory / 'setup_attempts.jsonl', dict(item, status='download_ready'))
    temporary = directory / 'build.duckdb'
    if temporary.exists():
        raise FileExistsError('Interrupted build exists; inspect before recovery')
    con = duckdb.connect(str(temporary))
    try:
        sql = (PROJECT_ROOT / plan['build_sql']).read_text()
        con.execute(sql)
        zone_ids = [r[0] for r in con.execute('SELECT location_id FROM zones').fetchall()]
        if len(zone_ids) != len(set(zone_ids)) or not set(range(1, 264)) <= set(zone_ids):
            raise ValueError('Zone IDs missing or duplicated')
        calendar = dict(con.execute('SELECT day_type, count(*) FROM calendar GROUP BY 1').fetchall())
        if calendar != {'weekday': 65, 'weekend': 26}:
            raise ValueError(f'Unexpected calendar: {calendar}')
        row = con.execute('SELECT count(*), min(pickup_time), max(pickup_time) FROM trips').fetchone()
        if row[0] <= 0:
            raise ValueError('Filtered trips are empty')
        if con.execute('SELECT count(*) FROM trips t LEFT JOIN zones z ON t.pickup_zone_id=z.location_id WHERE z.location_id IS NULL').fetchone()[0]:
            raise ValueError('Unmatched pickup zones')
        raw_rows = {}
        for item in files:
            if item['name'].endswith('.parquet'):
                raw_rows[item['name']] = con.execute('SELECT count(*) FROM read_parquet(?)', [str(raw / item['name'])]).fetchone()[0]
        con.execute('CHECKPOINT')
    finally:
        con.close()
    temporary.replace(database)
    manifest = {'dataset_id': plan['dataset_id'], 'files': files, 'raw_rows': raw_rows,
                'filtered_rows': row[0], 'min_pickup': str(row[1]), 'max_pickup': str(row[2]),
                'zone_rows': len(zone_ids), 'calendar': calendar, 'database_bytes': database.stat().st_size,
                'database_sha256': sha256(database), 'build_sql_sha256': sha256(PROJECT_ROOT / plan['build_sql']),
                'duckdb': duckdb.__version__, 'python': platform.python_version()}
    save_json(manifest_path, manifest)
    return manifest


def make_reference(plan: dict) -> dict:
    directory = experiment_dir(plan)
    manifest = json.loads((directory / 'data_manifest.json').read_text())
    if sha256(directory / 'taxi.duckdb') != manifest['database_sha256']:
        raise ValueError('Database hash mismatch')
    answers = {}
    with duckdb.connect(str(directory / 'taxi.duckdb'), read_only=True) as con:
        for task_id, section, sql in reference_queries(plan):
            cursor = con.execute(sql)
            columns = [d[0] for d in cursor.description]
            rows = [dict(zip(columns, r)) for r in cursor.fetchall()]
            answers.setdefault(task_id, {})[section] = rows[0] if section == 'peak_hour' else rows
    payload = {'database_sha256': manifest['database_sha256'], 'answers': answers}
    path = directory / 'reference' / 'answers.json'
    if path.exists() and json.loads(path.read_text()) != payload:
        raise ValueError('Reference changed; inspect before replacing')
    if not path.exists():
        save_json(path, payload)
    return payload
