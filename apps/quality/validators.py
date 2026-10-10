import re
from django.core.validators import validate_email
from django.core.exceptions import ValidationError

def digits(value):
    return re.sub(r"\D", "", value or "")

def valid_inn(value):
    value = digits(value)
    if not value or set(value) == {"0"}:
        return False
    if len(value) == 10:
        return int(value[9]) == sum(int(value[i]) * k for i, k in enumerate((2,4,10,3,5,9,4,6,8))) % 11 % 10
    if len(value) == 12:
        n11 = sum(int(value[i]) * k for i, k in enumerate((7,2,4,10,3,5,9,4,6,8))) % 11 % 10
        n12 = sum(int(value[i]) * k for i, k in enumerate((3,7,2,4,10,3,5,9,4,6,8))) % 11 % 10
        return int(value[10]) == n11 and int(value[11]) == n12
    return False

def valid_kpp(value):
    return bool(re.fullmatch(r"\d{4}[\dA-Z]{2}\d{3}", (value or "").upper()))

def valid_ogrn(value):
    value = digits(value)
    if not value or set(value) == {"0"}:
        return False
    if len(value) == 13:
        return int(value[-1]) == int(value[:-1]) % 11 % 10
    if len(value) == 15:
        return int(value[-1]) == int(value[:-1]) % 13 % 10
    return False

def valid_email(value):
    try:
        validate_email(value)
        return True
    except ValidationError:
        return False

def valid_phone(value):
    return 10 <= len(digits(value)) <= 15
