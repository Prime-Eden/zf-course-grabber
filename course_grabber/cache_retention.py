"""仅选择缓存淘汰键；锁、保护集合和实际删除由调用方负责。"""

import math
from collections.abc import Collection, Hashable, Mapping
from typing import TypeVar, TypedDict


Key = TypeVar('Key', bound=Hashable)


class CacheMetadata(TypedDict):
    last_used: float
    valid: bool


def select_evictions(
    metadata: Mapping[Key, CacheMetadata], pinned: Collection[Key], limit: int
) -> tuple[list[Key], int]:
    """返回 (有序淘汰键, 删除后仍超预算的条目数)，不改动输入。

    limit 是条目数量预算，不是字节或 RSS。保护项始终保留，包括失效的
    失败回落数据；其余先淘汰失效项，再淘汰最久未用项，同优先级沿用输入顺序。
    last_used 由调用方提供，必须是有限数值；本函数不读取时钟。
    """
    if type(limit) is not int or limit < 0:
        raise ValueError('limit must be a non-negative integer')
    protected = set(pinned)
    candidates = []
    for key, entry in metadata.items():
        used, valid = entry['last_used'], entry['valid']
        if (type(used) not in (int, float)
                or (type(used) is float and not math.isfinite(used))
                or type(valid) is not bool):
            raise ValueError('metadata requires finite last_used and boolean valid')
        if key not in protected:
            candidates.append((key, valid, used))
    required = max(0, len(metadata) - limit)
    if not required:
        return [], 0
    candidates.sort(key=lambda item: (item[1], item[2]))
    evict_keys = [item[0] for item in candidates[:required]]
    return evict_keys, required - len(evict_keys)
