from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from pathlib import Path
import threading
import time

import duckdb
import sqlglot
from sqlglot import exp

from .common import reference_queries

ALLOWED_TABLES = {'trips', 'zones', 'calendar'}
ALLOWED_FUNCTIONS = {
    'COUNT', 'SUM', 'AVG', 'MIN', 'MAX', 'ROUND', 'CAST', 'TRY_CAST',
    'DATE', 'TIME_TO_STR', 'EXTRACT', 'ISODOW', 'DAYOFWEEK_ISO', 'DAYOFWEEKISO', 'HOUR',
    'DATE_DIFF', 'DATEDIFF', 'DATE_TRUNC', 'TIMESTAMPDIFF', 'STRFTIME',
    'ABS', 'COALESCE', 'NULLIF', 'IF', 'CASE', 'LOWER', 'UPPER', 'CONCAT',
    'ROW_NUMBER', 'RANK', 'DENSE_RANK', 'PERCENT_RANK', 'NTILE',
    'MEDIAN', 'QUANTILE_CONT', 'STDDEV', 'STDDEV_SAMP', 'VARIANCE',
    'ARRAY_AGG', 'LIST', 'STRUCT_PACK', 'JSON_OBJECT', 'JSON_GROUP_ARRAY',
}


def validate_sql(connection, sql: str) -> exp.Query:
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 20000:
        raise ValueError('SQL must be a nonempty string of at most 20000 characters')
    statements = connection.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise ValueError('Exactly one read-only SELECT/WITH statement is required')
    tree = sqlglot.parse_one(sql, read='duckdb')
    if not isinstance(tree, exp.Query):
        raise ValueError('Only SELECT queries are supported')
    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier) or table.db or table.catalog:
            raise ValueError('Table functions and qualified/external tables are forbidden')
        if table.name.lower() not in ALLOWED_TABLES | ctes:
            raise ValueError(f'Table not allowed: {table.name}')
    for function in tree.find_all(exp.Func):
        name = function.name.upper() if isinstance(function, exp.Anonymous) else function.sql_name().upper()
        if name not in ALLOWED_FUNCTIONS:
            raise ValueError(f'Function not allowed: {name}')
    return tree


def json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return value


class Database:
    def __init__(self, path: Path, threads: int = 2, memory_limit: str = '2GiB', timeout_s: float = 60, max_rows: int = 100, row_order: str = 'engine'):
        if row_order not in ('engine', 'canonical_unordered'):
            raise ValueError('Unknown result row-order policy')
        self.row_order = row_order
        self.root = duckdb.connect(str(path), read_only=True, config={
            'threads': str(threads), 'memory_limit': memory_limit, 'enable_external_access': 'false'})
        self.timeout_s = timeout_s
        self.max_rows = max_rows

    def schema_text(self):
        rows = self.root.execute(
            "SELECT table_name,column_name,data_type FROM information_schema.columns "
            "WHERE table_schema='main' AND table_name IN ('trips','zones','calendar') "
            "ORDER BY table_name,ordinal_position").fetchall()
        tables = {}
        for table, column, kind in rows:
            tables.setdefault(table, []).append(f'{column} {kind}')
        if set(tables) != ALLOWED_TABLES:
            raise ValueError('Required experiment tables missing from actual database')
        return 'Actual database schema:\n'+'\n'.join(f'{table}({", ".join(columns)})' for table,columns in tables.items())

    def close(self):
        self.root.close()

    def warm(self, plan):
        for _, _, sql in reference_queries(plan):
            self.root.execute(sql).fetchall()

    def execute(self, call: dict, tag: str, origin: float, submitted: float) -> dict:
        started = time.perf_counter()
        connection = self.root.cursor()
        timer = None
        expired = threading.Event()
        status, db_s = 'ok', None
        engine_rows, reordered = None, False
        function = call.get('function', {})
        arguments = function.get('arguments', {})
        sql = None
        try:
            if function.get('name') != 'run_sql':
                raise ValueError('Unknown tool')
            if isinstance(arguments, str):
                arguments = json.loads(arguments)
            if not isinstance(arguments, dict) or set(arguments) != {'sql'}:
                raise ValueError('run_sql requires exactly one sql argument')
            sql = arguments['sql']
            parsed = validate_sql(connection, sql)
        except Exception as error:
            status = 'rejected_sql'
            result = {'columns': [], 'rows': [], 'row_count': 0, 'truncated': False, 'error': str(error)}
        else:
            def interrupt():
                expired.set()
                connection.interrupt()
            timer = threading.Timer(self.timeout_s, interrupt)
            timer.start()
            db_start = time.perf_counter()
            try:
                cursor = connection.execute(sql)
                columns = [column[0] for column in cursor.description]
                rows = [[json_value(v) for v in row] for row in cursor.fetchmany(self.max_rows + 1)]
                truncated = len(rows) > self.max_rows
                engine_rows = [list(row) for row in rows[:self.max_rows]]
                if self.row_order == 'canonical_unordered' and not parsed.args.get('order') and not truncated:
                    rows.sort(key=lambda row: json.dumps(row, sort_keys=True, allow_nan=False))
                    reordered = rows != engine_rows
                result = {'columns': columns, 'rows': rows[:self.max_rows],
                          'row_count': None if truncated else len(rows), 'truncated': truncated, 'error': None}
                json.dumps(result, allow_nan=False)
            except Exception as error:
                status = 'timeout' if expired.is_set() else 'sql_error'
                result = {'columns': [], 'rows': [], 'row_count': 0, 'truncated': False, 'error': str(error)}
            finally:
                timer.cancel()
                timer.join()
                db_s = time.perf_counter() - db_start
                if expired.is_set():
                    status = 'timeout'
                    result = {'columns': [], 'rows': [], 'row_count': 0, 'truncated': False, 'error': 'SQL deadline exceeded'}
        connection.close()
        content = json.dumps(result, allow_nan=False)
        ended = time.perf_counter()
        return {'call_id': call.get('id'), 'call_tag': tag, 'tool': function.get('name'),
                'sql': sql, 'arguments': arguments, 'submitted_s': submitted-origin,
                'start_s': started-origin, 'end_s': ended-origin, 'duration_s': ended-started,
                'queue_wait_s': started-submitted, 'db_wall_s': db_s, 'status': status,
                'result': result, 'content': content, 'engine_rows': engine_rows,
                'row_order_policy': self.row_order, 'rows_reordered': reordered}

    def execute_response(self, calls: list[dict], response_index: int, origin: float, concurrent: bool):
        submitted = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2 if concurrent else 1) as pool:
            futures = [pool.submit(self.execute, call, f'r{response_index}c{i}', origin, submitted)
                       for i, call in enumerate(calls)]
            records = [future.result() for future in futures]
        for record in records:
            record['response_index'] = response_index
        return records
