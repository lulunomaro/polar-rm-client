"""按中英文名称、说明和设置搜索，返回原注册表对象。"""
from __future__ import annotations

from functools import lru_cache

from rm_client.ui.jello_locale import category_label, description_label, module_label, setting_label


@lru_cache(maxsize=256)
def _static_haystack(name: str, category: str, description: str, setting_names: tuple[str, ...]) -> str:
    words = [
        name,
        description,
        module_label(name, True),
        category_label(category, True),
        description_label(description, True),
    ]
    for setting_name in setting_names:
        words.extend((setting_name, setting_label(setting_name, True)))
    return " ".join(words).casefold()


def wiki_modules(registry, category: str | None, query: str):
    """搜索中文名、原 ID、说明及设置名，返回原 Module 对象。"""
    tokens = query.casefold().split()
    if not tokens:
        return tuple(module for module in registry.modules
                     if category is None or module.category == category)
    result = []
    for module in registry.modules:
        if category is not None and module.category != category:
            continue
        static_text = _static_haystack(
            module.name,
            module.category,
            module.description,
            tuple(setting.name for setting in module.settings),
        )
        missing = [token for token in tokens if token not in static_text]
        if not missing:
            result.append(module)
            continue
        values_text = " ".join(str(setting.value) for setting in module.settings).casefold()
        if all(token in values_text for token in missing):
            result.append(module)
    return tuple(result)
