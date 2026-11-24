"""Run from the cs541-eval-nl2sql root. Offline preflight by default; --live calls the API."""
import argparse
import csv
import hashlib
import json
import sqlite3
import sys
import threading
import tempfile
import time
from collections import Counter
from pathlib import Path
import duckdb
import sqlglot
from sqlglot import exp
from sql_check_memory.llm import OpenAIClient, _extract_response_text, _make_api_request, _send_api_request

sys.path.insert(0, str(Path("src").resolve()))
from verify_store_1_duckdb import type_for_duckdb, quote_identifier as quote

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--live", action="store_true")
args = parser.parse_args()
source = Path("data/raw/store_1/store_1.sqlite").resolve()
golden = Path("data/examples/store_1_golden_verified.jsonl")
questions = [json.loads(line) for line in golden.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
folder = Path("data/runs/store_1_baseline")
model = "gpt-6.1-sol"


class Generator(OpenAIClient):
    # Reuse the original generate_sql prompt while retaining API telemetry.
    def chat(self, system, user, json_mode=False):
        body = dict(model=self.model, instructions=system, input=user, store=False)
        req = _make_api_request(self.base_url, self.api_key, body)
        start = time.perf_counter()
        response = _send_api_request(req, self.timeout, self.base_url)
        self.api_ms = (time.perf_counter()-start)*1000
        self.usage = response["usage"]
        return _extract_response_text(response)


def atomic_save(path, text):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def execute(db, sql, tables):
    statements = sqlglot.parse(sql, read="duckdb")
    if len(statements) != 1 or not isinstance(statements[0], (exp.Select, exp.SetOperation)):
        raise ValueError("Expected one SELECT query")
    tree = statements[0]
    allowed = tables | {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        if table.db or table.catalog or not isinstance(table.this, exp.Identifier) or table.name.lower() not in allowed:
            raise ValueError("Query references an unsupported relation")
    timer = threading.Timer(5, db.interrupt)
    timer.start()
    try:
        start = time.perf_counter()
        rows = db.execute(sql).fetchall()
        return rows, (time.perf_counter()-start)*1000, bool(tree.args.get("order"))
    finally:
        timer.cancel()
        timer.join()


def main():
    client = Generator(model=model)
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = str(Path(tmp)/"store.duckdb")
        src = sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        schema, relations = [], []
        with duckdb.connect(snapshot) as dst:
            for name in sorted(tables):
                table = quote(name)
                cols = src.execute(f"PRAGMA table_info({table})").fetchall()
                defs = [(c[1], type_for_duckdb(c[2])) for c in cols]
                dst.execute(f"CREATE TABLE {table} ("+", ".join(f"{quote(col)} {typ}" for col,typ in defs)+")")
                rows = src.execute(f"SELECT * FROM {table}").fetchall()
                if rows:
                    dst.executemany(f"INSERT INTO {table} VALUES ("+",".join("?" for _ in cols)+")", rows)
                schema.append(name+"("+", ".join(f"{col} {typ}" for col,typ in defs)+")")
                for fk in src.execute(f"PRAGMA foreign_key_list({table})"):
                    relations.append(f"{name}.{fk[3]} = {fk[2]}.{fk[4]}")
        src.close()
        prompt_schema = "\n".join(schema)+"\nRelationships: "+"; ".join(relations)
        with duckdb.connect(snapshot, read_only=True, config={"enable_external_access":"false","threads":"1","memory_limit":"512MB"}) as db:
            references = {q["id"]: execute(db,q["reference_sql"],tables) for q in questions}
            print(f"Validated {len(references)} references on {len(tables)} tables and {len(relations)} declared relationships.",flush=True)
            if not args.live:
                return
            folder.mkdir(parents=True,exist_ok=True)
            scores=[]
            for q in questions:
                path=folder/(q["id"]+".json")
                signature=hashlib.sha256(json.dumps([model,client.base_url,prompt_schema,q["question"],source_hash]).encode()).hexdigest()
                if path.exists():
                    record=json.loads(path.read_text())
                    if record["signature"]!=signature:
                        raise ValueError(f"Cached input differs: {path}")
                else:
                    if not client.api_key:
                        raise SystemExit("Set OPENAI_API_KEY in this terminal.")
                    sql=client.generate_sql(q["question"],prompt_schema)
                    record=dict(id=q["id"],model=model,question=q["question"],candidate_sql=sql,signature=signature,
                                input_tokens=client.usage["input_tokens"],output_tokens=client.usage["output_tokens"],api_ms=client.api_ms)
                    atomic_save(path,json.dumps(record,indent=2))
                gold,_,ordered=references[q["id"]]
                try:
                    rows,ms,_=execute(db,record["candidate_sql"],tables)
                    ok=rows==gold if ordered else Counter(map(repr,rows))==Counter(map(repr,gold))
                    error=""
                except (ValueError,duckdb.Error,sqlglot.errors.SqlglotError) as exc:
                    ok,ms,error=False,None,str(exc)
                record.update(reference_sql=q["reference_sql"],strict_match=ok,execution_ms=ms,error=error,review_note=q.get("review_note",""))
                atomic_save(path,json.dumps(record,indent=2))
                scores.append(record)
                print(f"{q['id']}: {'MATCH' if ok else 'REVIEW'}",flush=True)
            with (folder/"results.csv").open("w",newline="") as out:
                writer=csv.DictWriter(out,fieldnames=list(scores[0]))
                writer.writeheader()
                writer.writerows(scores)
            print(f"store_1 strict execution matches: {sum(r['strict_match'] for r in scores)}/{len(scores)}")
            print(f"Results: {folder}/results.csv")


if __name__=="__main__":
    source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    main()
