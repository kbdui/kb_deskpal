"""长期倾向的归属由模型提出，宿主限制用户要求能改动的范围。"""

PERSONAL = frozenset({'value', 'interest', 'practice'})
RELATIONAL = frozenset({'preference', 'agreement'})
CATEGORIES = PERSONAL | RELATIONAL | {'legacy', 'self_model'}


def category(row: dict) -> str:
    # 旧推断可能混合双方信息，保留原话，不按词面猜测归属。
    return row.get('category') or ('preference' if row.get('nature') == 'explicit' else 'legacy')


def grouped(rows: list[dict]) -> dict:
    result = dict(personal_traits=[], relationship=[], unclassified=[], self_model=None)
    for row in rows:
        kind = category(row)
        if kind == 'self_model':
            result['self_model'] = row
        elif kind in PERSONAL:
            result['personal_traits'].append(row)
        elif kind in RELATIONAL:
            result['relationship'].append(row)
        else:
            result['unclassified'].append(row)
    return result
