from django.test import SimpleTestCase
from .normalizers import normalize_email, normalize_name, normalize_phone
from .validators import valid_email, valid_inn, valid_kpp, valid_phone
class ValidationTests(SimpleTestCase):
    def test_valid_inn(self): self.assertTrue(valid_inn("7707083893"))
    def test_invalid_inn(self): self.assertFalse(valid_inn("7707083894"))
    def test_fields(self):
        self.assertTrue(valid_kpp("770701001")); self.assertTrue(valid_email("a@b.ru")); self.assertTrue(valid_phone("+7 495 111-22-33"))
    def test_normalization(self):
        self.assertEqual(normalize_name(' ООО  "Альфа-Сталь" '), "АЛЬФА СТАЛЬ")
        self.assertEqual(normalize_email(" INFO@X.RU "), "info@x.ru")
        self.assertEqual(normalize_phone("8 (495) 111-22-33"), "+74951112233")

from types import SimpleNamespace
from apps.suppliers.services import match_score
class MatchTests(SimpleTestCase):
    def test_fuzzy_name_without_exact_id(self):
        left = SimpleNamespace(normalized={"name": "АЛЬФА СТАЛЬ", "address": "МОСКВА ТВЕРСКАЯ 1", "inn": "", "email": "", "phone": ""})
        right = SimpleNamespace(normalized={"name": "АЛЬФА СТАЛЬ", "address": "МОСКВА ТВЕРСКАЯ ДОМ 1", "inn": "", "email": "", "phone": ""})
        confidence, _, reasons = match_score(left, right)
        self.assertGreaterEqual(confidence, 0.72)
        self.assertIn("similar_name", reasons)
