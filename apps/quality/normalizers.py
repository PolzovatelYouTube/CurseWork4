import re
from .validators import digits
LEGAL_FORMS = ("ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ", "АКЦИОНЕРНОЕ ОБЩЕСТВО", "ООО", "АО", "ПАО", "ИП")

def normalize_text(value):
    return re.sub(r"\s+", " ", (value or "").strip().upper().replace("Ё", "Е"))

def normalize_name(value):
    value = normalize_text(value)
    for form in LEGAL_FORMS:
        value = re.sub(rf"\b{re.escape(form)}\b", " ", value)
    return re.sub(r"[^0-9A-ZА-Я]+", " ", value).strip()

def normalize_phone(value):
    value = digits(value)
    if len(value) == 11 and value[0] in "78":
        return "+7" + value[1:]
    return "+" + value if value else ""

def normalize_email(value):
    return (value or "").strip().lower()

def normalize_record(row):
    return {"name": normalize_name(row.get("name")), "inn": digits(row.get("inn")), "kpp": normalize_text(row.get("kpp")), "ogrn": digits(row.get("ogrn")), "address": normalize_text(row.get("address")), "phone": normalize_phone(row.get("phone")), "email": normalize_email(row.get("email")), "status": normalize_text(row.get("status"))}
