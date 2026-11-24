"""Extract authentic Spider 1.0 store_1 question/SQL pairs and audit locally.

Run from repository root:
    python src/build_store_1_golden.py
Optional:
    python src/build_store_1_golden.py --source data/raw/train_spider.json
    python src/build_store_1_golden.py --max-pairs 25

Outputs: data/examples/store_1_golden_candidates.jsonl
         data/examples/store_1_audit.csv

Execution success is not equivalent to verified semantic correctness.
"""
import argparse
import csv
import json
import re
import sqlite3
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / 'data/raw/store_1/store_1.sqlite'
DEFAULT_SOURCE = ROOT / 'data/raw/train_spider.json'
OUTPUT = ROOT / 'data/examples/store_1_golden_candidates.jsonl'
AUDIT = ROOT / 'data/examples/store_1_audit.csv'
SOURCE_URL = 'https://huggingface.co/datasets/Chinastark/spider_datasets/resolve/main/train_spider.json'


def read_spider(source):
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        print(f'Downloading Spider question/SQL pairs from {SOURCE_URL}')
        try:
            urllib.request.urlretrieve(SOURCE_URL, source)
        except Exception as exc:
            raise SystemExit(
                f'Could not download the dataset: {exc}\n'
                'Download train_spider.json from https://huggingface.co/datasets/Chinastark/spider_datasets/tree/main '
                'and save it to data/raw/train_spider.json, then run again.'
            )
    with source.open(encoding='utf-8-sig') as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise SystemExit('Expected a JSON list of Spider examples.')
    result = [x for x in data if x.get('db_id') == 'store_1']
    if not result:
        raise SystemExit('No store_1 questions found. Check that you downloaded original Spider train_spider.json.')
    return result

def category(sql):
    s = re.sub(r'\s+', ' ', sql.upper())
    if re.search(r'\bINTERSECT\b|\bEXCEPT\b|\bUNION\b', s): return 'set_operation'
    if re.search(r'\bSELECT\b.*\bSELECT\b', s): return 'subquery'
    if ' HAVING ' in f' {s} ': return 'having'
    if ' GROUP BY ' in f' {s} ': return 'group_by'
    if ' JOIN ' in f' {s} ' or s.count(' FROM ') > 0 and re.search(r'\bFROM\b[^;]+,',s): return 'join'
    if ' ORDER BY ' in f' {s} ': return 'order_by'
    if re.search(r'\bCOUNT\s*\(|\bSUM\s*\(|\bAVG\s*\(|\bMAX\s*\(|\bMIN\s*\(',s): return 'aggregate'
    if ' WHERE ' in f' {s} ': return 'filter'
    return 'simple'


def normalize_sql(sql):
    """Normalize formatting for deduplication (not semantic equivalence)."""
    return re.sub(r"\s+", " ", sql.strip().rstrip(";")).casefold()


def select_balanced(items, limit):
    """Pick unique reference SQL, rotating through SQL categories.

    This removes duplicate SQL text/paraphrases, NOT logically equivalent SQL.
    """
    buckets = {}
    seen = set()
    duplicates = 0
    for idx, item in enumerate(items):
        sql = item.get('query', '')
        if not isinstance(sql, str) or not item.get('question'):
            continue
        normalized = normalize_sql(sql)
        if normalized in seen:
            duplicates += 1
            continue
        seen.add(normalized)
        buckets.setdefault(category(sql), []).append((idx, item))

    # Start with categories most relevant to check generation and evaluation.
    priority = ['join', 'subquery', 'having', 'group_by', 'set_operation',
                'aggregate', 'filter', 'order_by', 'simple']
    order = [c for c in priority if c in buckets]
    selected = []
    while len(selected) < limit and any(buckets.values()):
        for cat in order:
            if buckets[cat] and len(selected) < limit:
                idx, item = buckets[cat].pop(0)
                selected.append((idx, item, cat))
    return selected, len(seen), duplicates


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--source', type=Path, default=DEFAULT_SOURCE)
    ap.add_argument('--max-pairs', type=int, default=25)
    args=ap.parse_args()
    if not DB_PATH.is_file():
        raise SystemExit(f'Missing database: {DB_PATH}')
    with DB_PATH.open('rb') as f:
        if not f.read(16).startswith(b'SQLite format 3'):
            raise SystemExit(f'Not a valid SQLite file: {DB_PATH}')
    candidates=read_spider(args.source)
    if args.max_pairs < 1:
        raise SystemExit("--max-pairs must be at least 1")
    selected, unique_sql_count, duplicate_count = select_balanced(candidates,args.max_pairs)
    if not selected:
        raise SystemExit("No usable questions with unique SQL found")
    conn=sqlite3.connect(f'{DB_PATH.as_uri()}?mode=ro',uri=True)
    conn.execute('PRAGMA query_only=ON')
    records=[]; audits=[]
    for idx,item,cat in selected:
        sql=item['query'].strip()
        # Original Spider references are SELECT statements. No writes are permitted.
        status='success'; error=''; rows=0; preview=''
        if not re.match(r'^\s*(SELECT|WITH)\b',sql,re.I) or ';' in sql.rstrip(';'):
            status='skipped_unsafe_sql'; error='Not a single SELECT/WITH query'
        else:
            try:
                cursor=conn.execute(sql)
                fetched=cursor.fetchall()
                rows=len(fetched)
                preview=repr(fetched[:3])[:500]
                if rows==0: status='empty_result'
            except sqlite3.Error as exc:
                status='execution_error';error=str(exc)
        qid=f'store_1_spider_train_{idx:05d}'
        records.append({'id':qid, 'database_id':'store_1', 'question':item['question'],
                        'reference_sql':sql, 'source':'Spider 1.0 train_spider.json',
                        'split':'unassigned', 'verification_status':'pending_semantic_review'})
        audits.append({'id':qid,'sql_category':cat,'question':item['question'],
                       'reference_sql':sql,'execution_status':status,'row_count':rows,
                       'result_preview':preview,'error_message':error,
                       'semantic_verification':'pending_review','notes':''})
        print(f'{qid} [{cat}] {status}: {item["question"][:90]}')
    conn.close()
    OUTPUT.parent.mkdir(parents=True,exist_ok=True)
    with OUTPUT.open('w',encoding='utf-8') as f:
        for r in records: f.write(json.dumps(r,ensure_ascii=False)+'\n')
    with AUDIT.open('w',newline='',encoding='utf-8-sig') as f:
        writer=csv.DictWriter(f,fieldnames=list(audits[0]));writer.writeheader();writer.writerows(audits)
    print(f'\nSource store_1 pairs found: {len(candidates)}')
    print(f'Unique reference SQL candidates: {unique_sql_count} | Duplicates excluded: {duplicate_count}')
    print(f'Selected unique SQL: {len(records)} | Executed successfully: {sum(a["execution_status"]=="success" for a in audits)}')
    print(f'Empty: {sum(a["execution_status"]=="empty_result" for a in audits)} | Errors/skips: {sum(a["execution_status"] not in ("success","empty_result") for a in audits)}')
    print(f'Candidates saved: {OUTPUT}\nAudit saved: {AUDIT}')
    print('IMPORTANT: Pending manual semantic review. Do NOT call these verified yet.')

if __name__=='__main__': main()