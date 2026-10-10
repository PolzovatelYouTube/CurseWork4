from django import template

register = template.Library()

LABELS = {
    "lifecycle": "По состоянию хранения", "active": "Активные файлы", "archive": "Архивные файлы",
    "volume": "Объём", "redundancy": "Отсутствие дубликатов", "relevance": "Актуальность", "quality": "Качество",
    "kind": "По типу", "category": "По категории", "department": "По подразделению", "role": "По роли копии",
    "original": "Исходные наборы", "backup": "Резервные копии", "derived": "Производные копии",
    "csv": "CSV", "excel": "Excel", "api": "API",
    "duplicate": "Избыточные записи", "current": "Актуальные записи", "stale": "Устаревшие записи",
    "unknown_date": "Неизвестная дата", "future_date": "Дата из будущего", "incomplete": "Неполные записи",
    "invalid": "Невалидные записи", "conflict": "Противоречивые записи", "anomaly": "Аномальные записи",
    "unknown_fingerprint": "Неизвестный отпечаток", "zero_identifier_anomaly": "Нулевые идентификаторы",
    "redundant_only": "Только избыточные", "stale_only": "Только неактуальные", "both": "Избыточные и неактуальные",
    "other": "Остальные файлы", "version": "Версия", "name": "Название", "created_by": "Автор (ID)",
    "created_at": "Создание версии", "weights": "Веса компонентов", "quality_weights": "Веса качества",
    "volume_budget_bytes": "Бюджет, байт", "stale_days": "Порог устаревания, суток", "unused_days": "Порог обращений, суток",
    "price_per_gb": "Руб./ГБ", "energy_per_gb": "кВт·ч/ГБ", "coefficient_source": "Источник коэффициентов",
    "gb_bytes": "Байт в ГБ", "period_days": "Период, суток", "currency": "Валюта", "energy_unit": "Единица энергии",
    "rules_version": "Версия предметных правил",
}


@register.filter
def metric_label(value):
    return LABELS.get(value, value)
