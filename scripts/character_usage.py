"""按 UTC 日期和阶段统计已有诊断。只读本地工作流库，不启动应用或连接模型。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def summarize(path: Path, days: int):
    if not 1 <= days <= 366:
        raise ValueError('days must be 1..366')
    # 只取计量和固定类别。没有服务端用量的请求单独计数，不能按零成本理解。
    query = """
        SELECT date(d.started_at) AS day, a.purpose AS stage, count(*) AS calls,
               count(DISTINCT a.task_id) AS tasks,
               sum(CASE WHEN a.status <> 'finished' THEN 1 ELSE 0 END) AS unfinished,
               sum(CASE WHEN json_extract(d.metadata,'$.error_code') IS NOT NULL
                          OR coalesce(json_extract(d.metadata,'$.processing_code'),'ok') <> 'ok'
                        THEN 1 ELSE 0 END) AS errors,
               sum(CASE WHEN json_extract(d.metadata,'$.planning_outcome') = 'expand_catalog'
                        THEN 1 ELSE 0 END) AS catalog_loads,
               sum(CASE WHEN json_extract(d.metadata,'$.planning_attempt') > 1
                          OR json_extract(d.metadata,'$.learning_attempt') > 1
                        THEN 1 ELSE 0 END) AS additional_attempts,
               sum(CASE WHEN json_extract(d.metadata,'$.input_tokens') IS NULL
                          OR json_extract(d.metadata,'$.output_tokens') IS NULL
                        THEN 1 ELSE 0 END) AS missing_usage,
               sum(json_extract(d.metadata,'$.input_tokens')) AS input_tokens,
               sum(json_extract(d.metadata,'$.cached_tokens')) AS cached_tokens,
               sum(json_extract(d.metadata,'$.output_tokens')) AS output_tokens,
               sum(json_extract(d.metadata,'$.reasoning_tokens')) AS reasoning_tokens,
               sum(json_extract(d.metadata,'$.elapsed_ms')) AS elapsed_ms
          FROM model_call_diagnostic d JOIN task_call_attempt a ON a.id = d.call_id
         WHERE date(d.started_at) BETWEEN date('now', ?) AND date('now')
         GROUP BY day, stage ORDER BY day, stage
    """
    uri = path.resolve(strict=True).as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        return [dict(row) for row in db.execute(query, (f'-{days - 1} days',))]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database', type=Path)
    parser.add_argument('--days', type=int, default=30)
    args = parser.parse_args()
    for row in summarize(args.database, args.days):
        print(json.dumps(row, ensure_ascii=False))
