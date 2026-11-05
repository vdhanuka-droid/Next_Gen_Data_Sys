from copy import deepcopy
import json
import unittest

from pilot.analytics.order_probe import construct_inputs, reference_from_evidence


def history(rows):
    return [{'role':'system','content':'fixed prompt'},
            {'role':'assistant','content':'','tool_calls':[{'id':'unchanged_id','function':{'name':'run_sql','arguments':{'sql':'SELECT borough FROM zones'}}}]},
            {'role':'tool','tool_name':'run_sql','content':json.dumps({'columns':['borough','trips'],'rows':rows,'error':None,'truncated':False,'row_count':len(rows)})},
            {'role':'tool','tool_name':'run_sql','content':json.dumps({'columns':['payment_type'],'rows':[[1],[2]],'error':None,'truncated':False,'row_count':2})}]


class OrderProbeTests(unittest.TestCase):
    def test_only_order_changes_and_inputs_are_not_mutated(self):
        base=history([['Queens',4],['Bronx',2],['Manhattan',8]])
        good=history([['Manhattan',8],['Queens',4],['Bronx',2]])
        saved=deepcopy(base)
        variants=construct_inputs(base,good)
        self.assertEqual(base,saved)
        self.assertEqual(variants['original'],base)
        self.assertEqual(json.loads(variants['sorted'][2]['content'])['rows'],[['Bronx',2],['Manhattan',8],['Queens',4]])
        self.assertEqual(variants['successful_order'][2],good[2])
        for case in variants.values():
            self.assertEqual(case[0],base[0]);self.assertEqual(case[1],base[1]);self.assertEqual(case[3],base[3])

    def test_information_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            construct_inputs(history([['Queens',4]]),history([['Queens',5]]))

    def test_duplicate_rows_preserved(self):
        h=history([['Queens',4],['Queens',4],['Bronx',2]])
        result=construct_inputs(h,history([['Bronx',2],['Queens',4],['Queens',4]]))
        self.assertEqual(len(json.loads(result['sorted'][2]['content'])['rows']),3)
        with self.assertRaises(ValueError):construct_inputs(h,history([['Queens',4],['Bronx',2]]))

    def test_missing_borough_result_rejected(self):
        with self.assertRaises(ValueError):construct_inputs([],[])

    def test_reference_requires_complete_successful_tool_evidence(self):
        task={'output_schema':{'stats':{'fields':['borough','trips']}}}
        tool={'status':'ok','result':{'columns':['borough','trips'],'rows':[['Queens',4]],'truncated':False}}
        self.assertEqual(reference_from_evidence({'tools':[tool]},task),{'stats':[{'borough':'Queens','trips':4}]})
        tool['result']['truncated']=True
        with self.assertRaises(ValueError):reference_from_evidence({'tools':[tool]},task)


if __name__=='__main__':
    unittest.main()
