from django import forms
from apps.quality.validators import valid_inn, valid_kpp, valid_ogrn, valid_phone
from apps.quality.normalizers import digits
from .models import GoldenSupplier


class GoldenSupplierForm(forms.ModelForm):
    class Meta:
        model = GoldenSupplier
        fields = ("name", "inn", "kpp", "ogrn", "address", "phone", "email", "bank_details", "status")

    def clean_inn(self):
        value = digits(self.cleaned_data["inn"])
        if not valid_inn(value):
            raise forms.ValidationError("Некорректный ИНН.")
        return value

    def clean(self):
        data = super().clean()
        for field, validator in (("kpp", valid_kpp), ("ogrn", valid_ogrn), ("phone", valid_phone)):
            if data.get(field) and not validator(data[field]):
                self.add_error(field, "Некорректное значение.")
        return data


class SourcePromotionForm(forms.Form):
    comment = forms.CharField(label="Основание проверки", max_length=500, widget=forms.Textarea(attrs={"rows":3}))
    confirmed = forms.BooleanField(label="Проверены реквизиты исходной записи и отсутствие нерешённых кандидатов")
