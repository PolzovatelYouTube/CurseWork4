from pathlib import Path
from django import forms
from .models import DataSource
class UploadForm(forms.Form):
    source = forms.ModelChoiceField(queryset=DataSource.objects.filter(active=True), label="Источник")
    file = forms.FileField(label="CSV или Excel")
    def clean_file(self):
        file = self.cleaned_data["file"]
        if Path(file.name).suffix.lower() not in {".csv", ".xlsx"}:
            raise forms.ValidationError("Поддерживаются только CSV и XLSX.")
        if file.size > 25 * 1024 * 1024:
            raise forms.ValidationError("Размер файла не должен превышать 25 МБ.")
        return file
