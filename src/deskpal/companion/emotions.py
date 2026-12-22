"""少量并存的短期事件。读取不写入，不因其他事件变化而重置时间。"""
from copy import deepcopy
import math
from .errors import CompanionStorageError


def active(events, now, allow_restricted):
    result = []
    for event in events:
        if (event['expires_at'] is not None and event['expires_at'] <= now
                or not allow_restricted and event['use_policy'] == 'local_only'):
            continue
        emotion = deepcopy(event)
        # 时间只减弱影响，不改写事件含义，不把担忧事项当作已经解决。
        timing = emotion['source']
        since = timing.get('emotion_updated_at', 0.0)
        half_life = timing.get('emotion_half_life_seconds', 21600.0)
        if (type(since) not in (int, float) or not math.isfinite(since)
                or type(half_life) not in (int, float) or not math.isfinite(half_life)
                or not 900 <= half_life <= 604800):
            raise CompanionStorageError('companion_emotion_timing_invalid')
        emotion['influence_weight'] = 2.0 ** (-min(1074.0, max(0.0, now - since) / half_life))
        expiry = emotion.get('expires_at')
        if expiry is not None and expiry > since:
            emotion['influence_weight'] *= min(1.0, max(0.0, (expiry - now) / (expiry - since)))
        emotion['elapsed_seconds'] = max(0.0, now - since)
        result.append(emotion)
    return result


def put(events, entry, now):
    retained = [row for row in events if row['id'] != entry['id']
                and (row['expires_at'] is None or row['expires_at'] > now)]
    if len(retained) >= 4:
        # 不为腾位置而清除其他访问范围下的资料。
        candidates = [row for row in active(retained, now, True) if row['use_policy'] == entry['use_policy']]
        if not candidates:
            raise CompanionStorageError('emotion_capacity')
        weakest = min(reversed(candidates), key=lambda row: row['influence_weight'])
        retained = [row for row in retained if row['id'] != weakest['id']]
    return [entry, *retained]
