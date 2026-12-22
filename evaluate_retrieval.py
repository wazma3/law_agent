"""Evaluate the small demonstration corpus against fixed relevance labels.

Run: python -B evaluate_retrieval.py [--k 5]
Metrics are diagnostic for this toy set, not production quality claims.
"""
import argparse
import json
from pathlib import Path

from retrieval import DATA, docs, search, visible

ROOT = Path(__file__).resolve().parent
DEFAULT_DAY = '2025-01-01'


def reciprocal_rank(results, relevant):
    for rank, row in enumerate(results, 1):
        if row['id'] in relevant:
            return 1 / rank
    return 0.0


def evaluate(k=5):
    cases = json.loads((DATA / 'retrieval_eval.json').read_text('utf-8'))
    corpus = docs()
    totals = {'precision': 0.0, 'recall': 0.0, 'mrr': 0.0}
    report = []
    for case in cases:
        relevant = set(case['relevant_ids'])
        pool = visible(corpus, case['domain'], 'public', DEFAULT_DAY)
        found, trace = search(case['query'], pool, k)
        found_ids = [row['id'] for row in found]
        hits = len(relevant.intersection(found_ids))
        precision = hits / k
        recall = hits / len(relevant) if relevant else 0.0
        mrr = reciprocal_rank(found, relevant)
        totals['precision'] += precision
        totals['recall'] += recall
        totals['mrr'] += mrr
        report.append({
            'query': case['query'], 'domain': case['domain'],
            'relevant_ids': sorted(relevant), 'retrieved_ids': found_ids,
            'precision_at_k': precision, 'recall_at_k': recall,
            'reciprocal_rank': mrr, 'trace': trace,
        })
    n = max(1, len(cases))
    return {
        'k': k, 'queries': len(cases),
        'macro_precision_at_k': totals['precision'] / n,
        'macro_recall_at_k': totals['recall'] / n,
        'mrr': totals['mrr'] / n,
        'results': report,
        'notice': 'Tiny hand-labelled demo set; diagnostic only, not a production metric.',
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--k', type=int, default=5, help='cutoff for Precision@k and Recall@k (default: 5)')
    parser.add_argument('--json', action='store_true', help='print machine-readable JSON')
    args = parser.parse_args()
    if not 1 <= args.k <= 30:
        parser.error('--k must be between 1 and 30')
    report = evaluate(args.k)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"Queries: {report['queries']}  |  k={report['k']}")
    print(f"Macro Precision@{args.k}: {report['macro_precision_at_k']:.3f}")
    print(f"Macro Recall@{args.k}:    {report['macro_recall_at_k']:.3f}")
    print(f"MRR:                      {report['mrr']:.3f}")
    print('\nPer-query results:')
    for row in report['results']:
        print(f"- {row['query']}: retrieved={','.join(row['retrieved_ids']) or '(none)'}; relevant={','.join(row['relevant_ids'])}; RR={row['reciprocal_rank']:.3f}")
    print('\n' + report['notice'])


if __name__ == '__main__':
    main()
