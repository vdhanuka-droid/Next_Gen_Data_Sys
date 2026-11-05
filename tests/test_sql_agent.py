from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

import duckdb

from pilot.analytics.agent import run_trial
from pilot.analytics.common import load_plan, reference_queries, tasks, union_s
from pilot import PROJECT_ROOT
from pilot.analytics.database import Database, validate_sql
from pilot.analytics.evaluation import evaluate, reviewed_success
from pilot.analytics.replay import equivalent_result
from pilot.analytics.report import paired


def make_fixture(path):
    con=duckdb.connect(str(path))
    con.execute('CREATE TABLE zones(location_id INTEGER, borough VARCHAR, zone VARCHAR)')
    con.execute("INSERT INTO zones VALUES (1,'Borough A','Zone A'),(2,'Borough B','Zone B')")
    con.execute('CREATE TABLE trips(pickup_time TIMESTAMP,dropoff_time TIMESTAMP,pickup_zone_id INTEGER,dropoff_zone_id INTEGER,distance_miles DOUBLE,fare_amount DOUBLE,total_amount DOUBLE,payment_type INTEGER)')
    con.execute("INSERT INTO trips VALUES ('2024-01-01 08:00','2024-01-01 08:30',1,2,10,10,12,2),('2024-01-01 09:00','2024-01-01 09:30',1,2,20,20,22,1),('2024-01-06 08:00','2024-01-06 08:30',2,1,30,30,32,2),('2024-01-07 09:00','2024-01-07 09:30',2,1,40,40,42,1)")
    con.execute("CREATE TABLE calendar AS SELECT CAST(d AS DATE) AS trip_date, CASE WHEN isodow(d) IN (6,7) THEN 'weekend' ELSE 'weekday' END AS day_type FROM generate_series(DATE '2024-01-01',DATE '2024-03-31',INTERVAL 1 DAY) g(d)")
    con.close()


def call(sql):
    return {'id':'test','function':{'name':'run_sql','arguments':{'sql':sql}}}


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'fixture.duckdb'
        make_fixture(self.path)
        self.db=Database(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_reference_queries(self):
        expected=[
            [('weekday',2,round(2/65,6),15.,15.),('weekend',2,round(2/26,6),35.,35.)],
            [(1,'Zone A',2,15.,15.),(2,'Zone B',2,35.,35.)],
            [('Borough A',2,15.,15.),('Borough B',2,35.,35.)],
            [(1,2,50.,30.),(2,2,50.,20.)],[(8,2)],
            [(1,'Zone A',1,10.),(2,'Zone B',1,30.)]]
        for (_,_,query), rows in zip(reference_queries(load_plan()),expected):
            self.assertEqual(self.db.root.execute(query).fetchall(),rows)
            validate_sql(self.db.root,query)

    def test_build_sql_filters_real_parquet_fixture(self):
        raw=Path(self.temp.name)/'raw'
        raw.mkdir()
        builder=duckdb.connect()
        builder.execute("CREATE TABLE source(tpep_pickup_datetime TIMESTAMP,tpep_dropoff_datetime TIMESTAMP,PULocationID INTEGER,DOLocationID INTEGER,trip_distance DOUBLE,fare_amount DOUBLE,total_amount DOUBLE,payment_type INTEGER)")
        valid=['2024-01-01 08:00','2024-01-01 08:30',1,2,10,10,12,1]
        rows=[valid]
        for index,value in [(0,'2023-12-31 08:00'),(0,'2024-04-01 08:00'),(1,'2024-01-01 07:00'),(1,'2024-01-01 13:00'),(2,264),(3,264),(4,0),(4,101),(5,0),(5,501),(6,0),(6,1001),(7,3)]:
            invalid=valid.copy();invalid[index]=value;rows.append(invalid)
        builder.executemany('INSERT INTO source VALUES (?,?,?,?,?,?,?,?)',rows)
        for month in (1,2,3):
            path=raw/f'yellow_tripdata_2024-{month:02d}.parquet'
            if month>1:
                builder.execute('DELETE FROM source')
                builder.execute('INSERT INTO source VALUES (?,?,?,?,?,?,?,?)',[f'2024-{month:02d}-01 08:00',f'2024-{month:02d}-01 08:30',1,2,10,10,12,1])
            builder.execute('COPY source TO ? (FORMAT PARQUET)',[str(path)])
        (raw/'taxi_zone_lookup.csv').write_text('LocationID,Borough,Zone,service_zone\n'+''.join(f'{i},Borough,Zone {i},Yellow\n' for i in range(1,266)))
        sql=(PROJECT_ROOT/'config/analytics_sql/build.sql').read_text().replace('external/analytics/taxi_q1_2024/raw/',str(raw)+'/')
        builder.execute(sql)
        self.assertEqual(builder.execute('SELECT count(*) FROM trips').fetchone()[0],3)
        self.assertEqual(dict(builder.execute('SELECT day_type,count(*) FROM calendar GROUP BY 1').fetchall()),{'weekday':65,'weekend':26})
        builder.close()

    def test_revised_guard_accepts_date_and_actual_schema(self):
        validate_sql(self.db.root,"SELECT DATE(pickup_time) FROM trips")
        validate_sql(self.db.root,"SELECT strftime(pickup_time, '%w') FROM trips")
        schema=self.db.schema_text()
        self.assertIn('pickup_time TIMESTAMP',schema)
        self.assertNotIn('trip_id',schema)
        self.assertIn('zone VARCHAR',schema)

    def test_canonical_unordered_results_keep_original_engine_evidence(self):
        self.db.row_order='canonical_unordered'
        result=self.db.execute(call('SELECT 2 AS n UNION ALL SELECT 1'),'sort',0,0)
        self.assertEqual(result['result']['rows'],[[1],[2]])
        self.assertEqual(result['engine_rows'],[[2],[1]])
        self.assertTrue(result['rows_reordered'])

    def test_explicit_sql_order_preserved(self):
        self.db.row_order='canonical_unordered'
        result=self.db.execute(call('SELECT 2 AS n UNION ALL SELECT 1 ORDER BY n DESC'),'ordered',0,0)
        self.assertEqual(result['result']['rows'],[[2],[1]])
        self.assertFalse(result['rows_reordered'])

    def test_truncated_results_not_resorted(self):
        self.db.row_order='canonical_unordered'
        self.db.max_rows=1
        result=self.db.execute(call('SELECT 2 AS n UNION ALL SELECT 1'),'capped',0,0)
        self.assertTrue(result['result']['truncated'])
        self.assertEqual(result['result']['rows'],[[2]])
        self.assertFalse(result['rows_reordered'])

    def test_query_guard(self):
        forbidden=["CREATE TABLE bad(x INTEGER)","SELECT 1; SELECT 2", "SET threads=8",
                   "SELECT * FROM read_csv_auto('/etc/passwd')", "SELECT * FROM '/etc/passwd'",
                   "SELECT * FROM information_schema.tables", "SELECT current_setting('memory_limit')",
                   "COPY trips TO '/private/tmp/forbidden.csv'", "SELECT * FROM duckdb_tables()",
                   "SELECT getenv('HOME')", "WITH x AS (SELECT * FROM read_parquet('x')) SELECT * FROM x"]
        for sql in forbidden:
            with self.subTest(sql=sql),self.assertRaises(Exception):
                validate_sql(self.db.root,sql)
        validate_sql(self.db.root,'WITH x AS (SELECT count(*) AS n FROM trips) SELECT * FROM x')

    def test_unknown_tools_and_malformed_arguments(self):
        bad=[{'function':{'name':'execute_bash','arguments':{'command':'ls'}}},
             {'function':{'name':'run_sql','arguments':'not json'}},
             {'function':{'name':'run_sql','arguments':{'sql':'SELECT 1','extra':True}}}]
        for c in bad:
            self.assertEqual(self.db.execute(c,'x',0,0)['status'],'rejected_sql')

    def test_results_order_and_row_cap(self):
        self.db.max_rows=1
        origin=time.perf_counter()
        rows=self.db.execute_response([call('SELECT 1 AS x'),call('SELECT * FROM zones ORDER BY location_id')],0,origin,True)
        self.assertEqual(rows[0]['result']['rows'],[[1]])
        self.assertTrue(rows[1]['result']['truncated'])
        self.assertIsNone(rows[1]['result']['row_count'])
        self.assertEqual(len(rows[1]['result']['rows']),1)

    def test_serial_no_overlap_and_sql_errors_preserved(self):
        origin=time.perf_counter()
        rows=self.db.execute_response([call('SELECT count(*) FROM trips'),call('SELECT missing FROM trips')],0,origin,False)
        self.assertGreaterEqual(rows[1]['start_s'],rows[0]['end_s'])
        self.assertEqual(rows[1]['status'],'sql_error')

    def test_deadline_interrupt_and_recovery(self):
        self.db.timeout_s=0.001
        sql='WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x WHERE n<1000000000) SELECT sum(n) FROM x'
        result=self.db.execute(call(sql),'timeout',0,0)
        self.assertEqual(result['status'],'timeout')
        self.db.timeout_s=60
        self.assertEqual(self.db.execute(call('SELECT count(*) FROM trips'),'recovered',0,0)['result']['rows'],[[4]])


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.task=tasks(load_plan())['taxi_q1_2024_t01']
        self.reference={'day_type_stats':[{'day_type':'weekday','trips':2,'avg_daily_trips':round(2/65,6),'avg_distance':15.,'avg_fare':15.},
                                          {'day_type':'weekend','trips':2,'avg_daily_trips':round(2/26,6),'avg_distance':35.,'avg_fare':35.}],
                        'top_pickup_zones':[{'location_id':1,'zone':'Zone A','trips':2,'avg_distance':15.,'avg_fare':15.},
                                            {'location_id':2,'zone':'Zone B','trips':2,'avg_distance':35.,'avg_fare':35.}]}
        self.answer=dict(deepcopy(self.reference),interpretation='Weekend trips were longer in this fixture.')

    def test_correct_and_group_order(self):
        self.answer['day_type_stats'].reverse()
        self.assertTrue(evaluate(json.dumps(self.answer),self.task,self.reference)['numeric_correct'])

    def test_missing_duplicate_and_bad_rank(self):
        for mutation in ('missing','duplicate','rank'):
            answer=deepcopy(self.answer)
            if mutation=='missing':del answer['day_type_stats'][0]['trips']
            if mutation=='duplicate':answer['day_type_stats'][0]=answer['day_type_stats'][1]
            if mutation=='rank':answer['top_pickup_zones'].reverse()
            self.assertFalse(evaluate(json.dumps(answer),self.task,self.reference)['numeric_correct'])

    def test_no_boolean_or_nan_numbers(self):
        for value in (True,float('nan'),float('inf'),2.0):
            answer=deepcopy(self.answer)
            answer['day_type_stats'][0]['trips']=value
            self.assertFalse(evaluate(json.dumps(answer),self.task,self.reference)['numeric_correct'])

    def test_tolerance_and_bad_json(self):
        self.answer['day_type_stats'][0]['avg_fare']+=0.000001
        self.assertTrue(evaluate(json.dumps(self.answer),self.task,self.reference)['numeric_correct'])
        self.answer['day_type_stats'][0]['avg_fare']+=0.01
        self.assertFalse(evaluate(json.dumps(self.answer),self.task,self.reference)['numeric_correct'])
        self.assertFalse(evaluate('```json {} ```',self.task,self.reference)['numeric_correct'])

    def test_duplicate_json_keys_rejected(self):
        self.assertFalse(evaluate('{"interpretation":"a","interpretation":"b"}',self.task,self.reference)['numeric_correct'])

    def test_explicit_assistant_review_can_verify_revised_protocol(self):
        review={'label_source':'assistant_review','evidence_ok':True,'interpretation_ok':True}
        self.assertFalse(reviewed_success({'success_auto':True},review))
        self.assertTrue(reviewed_success({'success_auto':True},review,['human','assistant_review']))

    def test_reviews_are_not_automatic_passes(self):
        self.assertFalse(reviewed_success({'success_auto':True},None))
        self.assertFalse(reviewed_success({'success_auto':True},{'label_source':'assistant','evidence_ok':True,'interpretation_ok':True}))
        self.assertTrue(reviewed_success({'success_auto':True},{'label_source':'human','evidence_ok':True,'interpretation_ok':True}))


class StatisticsTests(unittest.TestCase):
    def test_union_handles_multiple_batches(self):
        self.assertEqual(union_s([{'start_s':0,'end_s':2},{'start_s':1,'end_s':3},{'start_s':5,'end_s':6}]),4)

    def test_paired_and_failure_denominators(self):
        rows=[{'trial_id':'b1_A','condition':'A','total_latency_s':10,'success':True},
              {'trial_id':'b1_C','condition':'C','total_latency_s':8,'success':False},
              {'trial_id':'b2_A','condition':'A','total_latency_s':20,'success':True},
              {'trial_id':'b2_C','condition':'C','total_latency_s':10,'success':True}]
        result=paired(rows,'A','C','success')
        self.assertEqual(result['n_pairs'],2)
        self.assertEqual(result['matched_success_blocks'],1)
        self.assertEqual(result['paired_median_difference_s'],-6)
        self.assertEqual(result['paired_median_reduction_pct'],35)

    def test_unordered_replay_respects_multisets(self):
        a={'columns':['n'],'rows':[[1],[2]],'truncated':False,'error':None}
        b=dict(a,rows=[[2],[1]])
        self.assertFalse(equivalent_result(a,b))
        self.assertTrue(equivalent_result(a,b,ordered=False))
        self.assertFalse(equivalent_result(a,dict(b,rows=[[1],[1]]),ordered=False))

    def test_replay_float_tolerance(self):
        a={'columns':['n'],'rows':[[1.0]],'truncated':False,'error':None}
        self.assertTrue(equivalent_result(a,dict(a,rows=[[1.0000005]])))
        self.assertFalse(equivalent_result(a,dict(a,rows=[[1.01]])))


class ScriptedModel:
    def __init__(self, messages):
        self.messages=iter(messages)
    def chat(self, messages, tools=None):
        stamp=time.perf_counter()
        if tools is None:
            return {'message':{'content':'ready'}},stamp,stamp
        return {'message':next(self.messages),'eval_count':5,'prompt_eval_count':50,'done_reason':'stop'},stamp,stamp


class TrialTests(unittest.TestCase):
    def test_revised_prompt_uses_actual_schema_and_direct_answer_example(self):
        from pilot.analytics.agent import system_prompt
        plan=load_plan('config/execution_plans/e2e_taxi_q1_2024_v2.json')
        task=tasks(plan)['taxi_q1_2024_t01']
        prompt=system_prompt(plan,task,'B','ACTUAL_SCHEMA_MARKER')
        self.assertIn('ACTUAL_SCHEMA_MARKER',prompt)
        self.assertIn('COUNT(*)',prompt)
        self.assertIn('zones.zone',prompt)
        self.assertNotIn('"fields":',prompt)
        self.assertNotIn('"kind":',prompt)
        self.assertIn('"top_pickup_zones": [',prompt)
        c=system_prompt(plan,task,'C','ACTUAL_SCHEMA_MARKER')
        self.assertEqual(prompt,c)

    def test_loop_saves_raw_results_and_fails_incomplete_answer(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'fixture.duckdb';make_fixture(path)
            plan=load_plan()
            db=Database(path)
            model=ScriptedModel([{'content':'','tool_calls':[call('SELECT count(*) AS n FROM trips'),call('SELECT count(*) AS n FROM zones')]},
                                 {'content':'{"interpretation":"There were four trips."}'}])
            with patch('pilot.analytics.agent.new_database',return_value=db):
                result=run_trial(plan,'taxi_q1_2024_t01','C','fixture_C','smoke',Path(temp)/'out',model,
                                 evaluation_test_reference())
            self.assertFalse(result['success_auto'])
            self.assertIsNone(result['success_reviewed'])
            self.assertEqual(result['tool_calls_per_response'],[2,0])
            self.assertEqual(len(result['tools']),2)
            self.assertTrue((Path(temp)/'out/fixture_C/requests.json').exists())


def evaluation_test_reference():
    example=EvaluationTests();example.setUp();return example.reference


class SnapshotTests(unittest.TestCase):
    def test_snapshot_rejects_later_source_changes(self):
        from unittest.mock import patch
        from pilot.analytics.protocol import freeze_snapshot,assert_frozen
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/'input.py').write_text('x=1\n')
            plan={'freeze_method':'source_snapshot'}
            with patch('pilot.analytics.protocol.PROJECT_ROOT',root), \
                 patch('pilot.analytics.protocol.experiment_dir',return_value=root/'out'), \
                 patch('pilot.analytics.protocol.dataset_manifest',return_value={'database_sha256':'dbhash'}), \
                 patch('pilot.analytics.protocol.tracked_inputs',return_value=['input.py']), \
                 patch('pilot.analytics.protocol.subprocess.check_output',return_value='basecommit\n'):
                freeze_snapshot('input.py',plan)
                self.assertEqual(assert_frozen('input.py',plan)['dataset_sha256'],'dbhash')
                (root/'input.py').write_text('x=2\n')
                with self.assertRaises(ValueError):assert_frozen('input.py',plan)


if __name__=='__main__':
    unittest.main()
