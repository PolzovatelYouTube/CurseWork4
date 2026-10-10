from django import forms
from django.utils import timezone
import math
from .models import MetricConfiguration, FileAsset


class ConfigurationForm(forms.ModelForm):
    volume_weight = forms.FloatField(min_value=0, max_value=1, label="Вес объёма (0–1)", initial=.15)
    redundancy_weight = forms.FloatField(min_value=0, max_value=1, label="Вес отсутствия дубликатов (0–1)", initial=.25)
    relevance_weight = forms.FloatField(min_value=0, max_value=1, label="Вес актуальности (0–1)", initial=.20)
    quality_weight = forms.FloatField(min_value=0, max_value=1, label="Вес качества (0–1)", initial=.40)
    incomplete_weight = forms.FloatField(min_value=0, max_value=1, label="Вес полноты в качестве (0–1)", initial=.40)
    invalid_weight = forms.FloatField(min_value=0, max_value=1, label="Вес валидности в качестве (0–1)", initial=.30)
    conflict_weight = forms.FloatField(min_value=0, max_value=1, label="Вес отсутствия противоречий (0–1)", initial=.20)
    anomaly_weight = forms.FloatField(min_value=0, max_value=1, label="Вес отсутствия аномалий (0–1)", initial=.10)

    class Meta:
        model = MetricConfiguration
        fields = ("name", "volume_budget_bytes", "stale_days", "unused_days",
                  "price_per_gb", "energy_per_gb", "coefficient_source")
        labels = {"price_per_gb": "Руб./ГБ за 30 суток", "energy_per_gb": "кВт·ч/ГБ за 30 суток",
                  "coefficient_source": "Происхождение коэффициентов", "name": "Название версии",
                  "volume_budget_bytes": "Бюджет учтённых файлов, байт", "stale_days": "Порог устаревания записей, суток",
                  "unused_days": "Порог отсутствия обращений, суток"}

    def clean(self):
        data = super().clean()
        for attribute, keys in (("weights", self.instance.weights), ("quality_weights", self.instance.quality_weights)):
            weights = {key: data.get(key + "_weight") for key in keys}
            if all(value is not None for value in weights.values()):
                if not math.isclose(sum(weights.values()), 1, rel_tol=0, abs_tol=1e-9):
                    self.add_error(None, "Веса каждой группы должны давать сумму 1.")
                else:
                    setattr(self.instance, attribute, weights)
        return data


class FileAssetForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["batch"].queryset = self.fields["batch"].queryset.filter(archived_at__isnull=True)
        self.fields["retention_days"].min_value = 1

    class Meta:
        model = FileAsset
        fields = ("batch", "file", "role", "source_created_at", "source_modified_at", "last_accessed_at", "retention_days")
        labels = {"batch": "Исходный импорт", "file": "Отдельная копия", "role": "Роль копии",
                  "source_created_at": "Дата создания в источнике", "source_modified_at": "Дата изменения в источнике", "last_accessed_at": "Последнее подтверждённое обращение",
                  "retention_days": "Retention, суток"}

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > 25 * 1024 * 1024:
            raise forms.ValidationError("Размер копии не должен превышать 25 МБ.")
        return file

    def clean(self):
        data = super().clean()
        if data.get("retention_days") is not None and data["retention_days"] <= 0:
            self.add_error("retention_days", "Срок должен быть положительным.")
        for field in ("source_created_at", "source_modified_at", "last_accessed_at"):
            if data.get(field) and data[field] > timezone.now():
                self.add_error(field, "Дата не может быть в будущем.")
        if data.get("source_created_at") and data.get("source_modified_at") and data["source_created_at"] > data["source_modified_at"]:
            self.add_error("source_modified_at", "Изменение не может быть раньше создания.")
        return data
