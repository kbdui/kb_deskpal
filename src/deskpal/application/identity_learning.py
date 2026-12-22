"""自我档案只接受由多段经历支持、在本轮首次采用的角色认识。"""
from deskpal.companion.identity import category, RELATIONAL
from deskpal.memory.feedback import FeedbackValidationError


def changes(result, payload, items):
    rows = payload['role'].get('learned_habits', [])
    known = {row['id']: row for row in rows}
    for habit in result['habits']:
        old = known.get(habit['id'])
        if habit['id'] is not None:
            if (not old or category(old) == 'self_model'
                    or (habit['explicit'] and category(old) not in RELATIONAL | {'legacy'})
                    or (habit['category'] and category(old) not in ('legacy', habit['category']))):
                raise FeedbackValidationError('source_invalid', 'habits.id')
    profile = result.get('self_model')
    if not profile:
        return None
    basis = profile['basis_id']
    previous = next((row for row in rows if category(row) == 'self_model'), None)
    selected = next((row for row in payload['understandings'] if row['id'] == basis), None)
    review = next((row for row in result['reviews'] if row['id'] == basis), None)
    if (not selected or not selected.get('profile_eligible') or not review or review['decision'] != 'adopt'
            or review['destination'] != 'facts' or review['claim_type'] != 'hypothesis'
            or review['subject'] != 'character:' + payload['role']['role_id']
            or items[basis].draft.predicate != 'experience_synthesis'):
        raise FeedbackValidationError('source_invalid', 'self_model.basis_id')
    if previous and previous['content'] == profile['content'].strip():
        return None
    return dict(id=previous['id'] if previous else None, category='self_model', explicit=False,
                buffer_id=basis, content=profile['content'], reason=profile['reason'],
                uncertainty=profile['uncertainty'], sources=[selected['original_source_key']])
