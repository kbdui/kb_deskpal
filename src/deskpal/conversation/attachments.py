"""Project workspace files from committed, host-generated tool results."""

import json
from pathlib import PurePosixPath
import sqlite3
from typing import Any

_FILE_TOOLS = frozenset({"write_text", "python_to_file", "plot_chart", "create_document",
                        "document_copy", "document_move", "screenshot_capture", "document_delete"})
_DOCUMENT_SUFFIXES = frozenset({".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".pdf", ".docx", ".xlsx",
                                ".pptx", ".odt", ".ods", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})


def workspace_files(conn: sqlite3.Connection, task_id: str) -> list[dict[str, Any]]:
    files: dict[str, dict[str, Any]] = {}
    for row in conn.execute("""SELECT id,status,result FROM attempt WHERE task_id=? AND result IS NOT NULL
            AND status IN ('Succeeded','Failed') ORDER BY step_index""", (task_id,)):
        result = json.loads(row['result'])
        if not isinstance(result, dict):
            continue
        output = result.get('output')
        tool = result.get('tool_name')
        if not isinstance(tool, str) or tool not in _FILE_TOOLS or result.get('outcome') != 'known' or not isinstance(output, dict):
            continue
        success = row['status'] == 'Succeeded' and result.get('success') is True
        if tool == 'document_move' and success and isinstance(output.get('source'), str):
            files.pop(output['source'], None)
        path = output.get('path')
        if not isinstance(path, str) or not path or len(path.encode('utf-8')) > 1024:
            continue
        if tool == 'document_delete':
            if success:
                files.pop(path, None)
            continue
        if not success and not (tool == 'document_move' and output.get('destination_created') is True):
            continue
        name = PurePosixPath(path).name
        files[path] = {'id': row['id'], 'path': path, 'name': name,
                       'openable': PurePosixPath(name).suffix.lower() in _DOCUMENT_SUFFIXES}
        if tool == "plot_chart" and isinstance(output.get("chart_sha256"), str):
            files[path]["chart_sha256"] = output["chart_sha256"]
            files[path]["chart_title"] = output.get("title", name)
    return list(files.values())[:16]
