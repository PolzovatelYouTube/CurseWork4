from django import forms
from django.core.paginator import Paginator


class CatalogFilter(forms.Form):
    q = forms.CharField(required=False, label="Поиск")
    kind = forms.ChoiceField(required=False, choices=[("", "Все типы"), ("csv", "CSV"), ("excel", "Excel"), ("api", "API")], label="Тип")
    min_size = forms.IntegerField(required=False, min_value=0, label="Минимум байт")
    max_size = forms.IntegerField(required=False, min_value=0, label="Максимум байт")
    accessed_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}), label="Обращение с")
    accessed_to = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}), label="Обращение до")
    never_accessed = forms.BooleanField(required=False, label="Не было обращений")
    sort = forms.ChoiceField(required=False, label="Сортировка")

    def __init__(self, *args, sorts, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["sort"].choices = [("", "По умолчанию")] + [(key, label) for key, (_, label) in sorts.items()]

    def clean(self):
        data = super().clean()
        if data.get("min_size") is not None and data.get("max_size") is not None and data["min_size"] > data["max_size"]:
            raise forms.ValidationError("Минимальный объём превышает максимальный.")
        if data.get("accessed_from") and data.get("accessed_to") and data["accessed_from"] > data["accessed_to"]:
            raise forms.ValidationError("Начало периода позже окончания.")
        return data


def filter_metadata(rows, data, size_field, accessed_field):
    for key, lookup in (("min_size", "gte"), ("max_size", "lte")):
        if data.get(key) is not None:
            rows = rows.filter(**{f"{size_field}__{lookup}": data[key]})
    for key, lookup in (("accessed_from", "gte"), ("accessed_to", "lte")):
        if data.get(key):
            rows = rows.filter(**{f"{accessed_field}__date__{lookup}": data[key]})
    if data.get("never_accessed"):
        rows = rows.filter(**{f"{accessed_field}__isnull": True})
    return rows


def page_context(request, rows, form):
    params = request.GET.copy()
    params.pop("page", None)
    return {"page": Paginator(rows, 30).get_page(request.GET.get("page")), "filter_form": form, "page_query": params.urlencode()}
