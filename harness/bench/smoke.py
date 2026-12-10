"""Check that twelve natural requests retrieve expected source references."""
import json
from pathlib import Path
import sys

from harness import graph, query, repo


def main():
    root=repo.root_at(Path.cwd())
    cases=json.loads((root/'harness/bench/cases.json').read_text())
    known=set(repo.tracked(root))
    flows={f['id'] for f in graph.catalog(root,'flows')}
    results=[]
    for case in cases:
        prompt=case['prompt']
        found=[f['id'] for f in query.match_flows(root,prompt)[:3]]
        if case['flow'] not in flows or not case['expected'] or set(case['expected'])-known:
            raise ValueError(f'invalid benchmark oracle {case["id"]}')
        output=query.context(root,prompt,None,repo.CONFIG['context']['default_budget_bytes'])
        absent=[p for p in case['expected'] if p not in output]
        results.append({'id':case['id'],'expected_flow':case['flow'],'top_three':found,'missing_paths':absent,
                        'status':'PASS' if case['flow'] in found and not absent else 'FAIL'})
    if len(cases)!=12 or len({x['id'] for x in cases})!=12:
        raise ValueError('expected 12 distinct natural requests')
    print(json.dumps(results,ensure_ascii=False,indent=2))
    return int(any(r['status']!='PASS' for r in results))


if __name__=='__main__':
    sys.exit(main())
