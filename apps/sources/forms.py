from pathlib import Path
from zipfile import BadZipFile, ZipFile
from django import forms
from .models import DataSource, ImportBatch, RetentionRule
from apps.common.permissions import visible_sources, can_manage_data
class UploadForm(forms.Form):
    source = forms.ModelChoiceField(queryset=DataSource.objects.filter(active=True), label="Источник")
    file = forms.FileField(label="CSV или Excel")
    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            sources = DataSource.objects.filter(active=True)
            self.fields["source"].queryset = sources if can_manage_data(user) else sources.filter(owner=user)
    def clean_file(self):
        file = self.cleaned_data["file"]
        if Path(file.name).suffix.lower() not in {".csv", ".xlsx"}:
            raise forms.ValidationError("Поддерживаются только CSV и XLSX.")
        if file.size > 25 * 1024 * 1024:
            raise forms.ValidationError("Размер файла не должен превышать 25 МБ.")
        if not file.size:
            raise forms.ValidationError("Файл пуст.")
        if Path(file.name).suffix.lower() == ".xlsx":
            try:
                with ZipFile(file) as archive:
                    entries = archive.infolist()
                    names = [entry.filename for entry in entries]
                    if (len(entries) > 2000 or len(names) != len(set(names))
                            or sum(entry.file_size for entry in entries) > 100 * 1024 * 1024
                            or any(entry.flag_bits & 1 for entry in entries)
                            or not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names)):
                        raise forms.ValidationError("Недопустимая структура или распакованный размер XLSX.")
            except BadZipFile:
                raise forms.ValidationError("Файл не является корректным XLSX.")
            finally:
                file.seek(0)
        return file

class DataSourceForm(forms.ModelForm):
    class Meta:
        model = DataSource
        fields = ("name", "code", "kind", "owner", "endpoint_url", "active", "retention_days", "category", "department")

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None and not can_manage_data(user):
            self.fields.pop("owner")
            self.fields.pop("retention_days")
            self.instance.owner = user

    def clean(self):
        data = super().clean()
        if data.get("kind") == DataSource.Kind.API and not data.get("endpoint_url"):
            self.add_error("endpoint_url", "Укажите URL API.")
        return data

class BatchMetadataForm(forms.ModelForm):
    class Meta:
        model = ImportBatch
        fields = ("source_created_at", "source_modified_at")
        labels = {"source_created_at": "Создано в источнике", "source_modified_at": "Изменено в источнике"}
        widgets = {field: forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M") for field in fields}

    def clean(self):
        data = super().clean()
        if data.get("source_created_at") and data.get("source_modified_at") and data["source_created_at"] > data["source_modified_at"]:
            raise forms.ValidationError("Дата изменения раньше даты создания.")
        return data


class RetentionRuleForm(forms.ModelForm):
    class Meta:
        model = RetentionRule
        fields = ("category", "retention_days", "enabled", "reason")
        labels = {"category": "Категория", "retention_days": "Срок, суток", "enabled": "Автоматическое архивирование", "reason": "Основание изменения"}
