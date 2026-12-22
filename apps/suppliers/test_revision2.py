from difflib import SequenceMatcher
from types import SimpleNamespace
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied,ValidationError
from django.test import SimpleTestCase,TestCase
from django.urls import reverse
from django.utils import timezone
from apps.audit.models import AuditEvent
from apps.audit.services import verify_chain
from apps.sources.models import DataSource,ImportBatch,SourceRecord
from apps.quality.normalizers import normalize_record
from apps.quality.validators import valid_ogrn
from .models import GoldenSupplier,GoldenSupplierVersion,MergeCandidate
from .services import match_score,text_similarity,matching_pair_selection,find_merge_candidates,promote_source_record


class RevisedMatchingTests(SimpleTestCase):
    def record(self,pk,**values):return SimpleNamespace(pk=pk,normalized=values)

    def test_canonical_id_order_makes_argument_reversal_reproducible(self):
        left=self.record(2,name="TIDE",address="ABAB")
        right=self.record(1,name="DIET",address="BABA")
        self.assertEqual(match_score(left,right),match_score(right,left))
        self.assertEqual(match_score(left,right)[1],text_similarity("DIET","TIDE"))

    def test_token_permutation_with_valid_contact_is_detected(self):
        left=self.record(1,name="ТОРГОВЫЙ ДОМ АТЛАС",email="atlas@example.invalid")
        right=self.record(2,name="АТЛАС ТОРГОВЫЙ ДОМ",email="atlas@example.invalid")
        score,name,reasons=match_score(left,right)
        self.assertEqual((score,name,reasons),(1.0,1.0,["email"]))

    def test_valid_ogrn_is_independent_of_abbreviated_name(self):
        self.assertTrue(valid_ogrn("1027700132195"))
        left=self.record(1,name="ТД АТЛАС",ogrn="1027700132195")
        right=self.record(2,name="ТОРГОВЫЙ ДОМ АТЛАС",ogrn="1027700132195")
        score,_,reasons=match_score(left,right)
        self.assertGreaterEqual(score,.9);self.assertEqual(reasons,["ogrn"])

    def test_different_valid_inns_override_even_matching_ogrn(self):
        left=self.record(1,name="АЛЬФА",inn="7707083893",ogrn="1027700132195")
        right=self.record(2,name="АЛЬФА",inn="7736050003",ogrn="1027700132195")
        self.assertEqual(match_score(left,right)[0],0)

    def test_homonym_name_without_independent_support_is_rejected(self):
        left=self.record(1,name="ВЕКТОР",address="МОСКВА 1")
        right=self.record(2,name="ВЕКТОР",address="ХАБАРОВСК 99")
        self.assertEqual(match_score(left,right)[0],0)

    def test_fuzzy_name_with_matching_address_has_explicit_support(self):
        left=self.record(1,name="АЛЬФА СТАЛЬ",address="МОСКВА ТВЕРСКАЯ 1")
        right=self.record(2,name="СТАЛЬ АЛЬФА",address="ТВЕРСКАЯ МОСКВА 1")
        self.assertEqual(match_score(left,right),(1.0,1.0,["similar_name","supporting_address"]))

    def test_blocking_stream_is_unique_and_retains_supported_pairs(self):
        records=[self.record(1,name="АТЛАС",inn="7707083893"),self.record(2,name="ДРУГОЕ",inn="7707083893"),
                 self.record(3,name="ТОРГОВЫЙ ДОМ АТЛАС",email="atlas@example.invalid"),
                 self.record(4,name="АТЛАС ТОРГОВЫЙ ДОМ",email="atlas@example.invalid"),
                 self.record(5,name="НЕСВЯЗАННЫЙ")]
        pairs,report=matching_pair_selection(records,exhaustive_limit=0)
        selected=[(a.pk,b.pk) for a,b in pairs]
        self.assertEqual(len(selected),len(set(selected)))
        self.assertTrue({(1,2),(3,4)}.issubset(selected))
        self.assertEqual(report["mode"],"blocking")
        self.assertLess(report["compared_pairs"],report["eligible_pairs"])

    def test_small_pool_fallback_and_batch_boundary_count(self):
        records=[self.record(i,name=str(i)) for i in range(1,5)]
        pairs,report=matching_pair_selection(records,current_ids={3,4})
        self.assertEqual({(a.pk,b.pk) for a,b in pairs},{(1,3),(2,3),(1,4),(2,4),(3,4)})
        self.assertEqual((report["mode"],report["compared_pairs"],report["eligible_pairs"]),("exhaustive",5,5))


class SourcePromotionTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user("promotion-steward")
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.source=DataSource.objects.create(name="Promotion control",code="promotion-control",kind="csv",owner=self.user)
        self.batch=ImportBatch.objects.create(source=self.source,uploaded_by=self.user,original_name="control.csv",checksum_sha256="promotion",status="completed")
        self.record=self.make_record()

    def make_record(self,**changes):
        values={"name":"Контрольный поставщик","inn":"7707083893","kpp":"770701001","status":"active","email":"control@example.invalid"}
        values.update(changes)
        from apps.sources.services import projected_row
        projected,_=projected_row(values)
        return SourceRecord.objects.create(source=self.source,batch=self.batch,normalized=normalize_record(values),raw_payload=values.copy(),**projected)

    def test_promotion_preserves_raw_links_version_and_field_lineage(self):
        before=self.record.raw_payload.copy()
        golden=promote_source_record(self.record.pk,self.user,"Проверен контрольный ввод")
        self.record.refresh_from_db()
        self.assertEqual((self.record.golden_record_id,self.record.raw_payload),(golden.pk,before))
        self.assertEqual(golden.versions.get().version,1)
        event=AuditEvent.objects.get(action="SOURCE_PROMOTED")
        self.assertEqual(event.metadata["field_sources"]["inn"],{"record_id":self.record.pk,"source_id":self.source.pk})
        self.assertEqual(verify_chain(),(True,None))
        self.assertEqual(promote_source_record(self.record.pk,self.user).pk,golden.pk)
        self.assertEqual(GoldenSupplierVersion.objects.count(),1)

    def test_service_and_view_deny_owner_and_auditor(self):
        for role in ("Владелец данных","Аудитор"):
            user=get_user_model().objects.create_user("promotion-"+role)
            user.groups.add(Group.objects.get_or_create(name=role)[0])
            with self.assertRaises(PermissionDenied):promote_source_record(self.record.pk,user)
            self.client.force_login(user)
            self.assertEqual(self.client.post(reverse("source_promote",args=[self.record.pk]),{}).status_code,403)

    def test_invalid_identifiers_and_overlong_input_cannot_be_promoted(self):
        for values in ({"inn":"0000000000"},{"inn":"7707083894"},{"kpp":"123456789012"},{"name":""}):
            record=self.make_record(**values)
            with self.subTest(values=values),self.assertRaises(ValidationError):promote_source_record(record.pk,self.user)
        self.assertFalse(GoldenSupplier.objects.exists())

    def test_archived_deleted_or_unfinished_batch_blocks_promotion(self):
        for field,value in (("archived_at",timezone.now()),("file_deleted_at",timezone.now()),("status","processing")):
            old=getattr(self.batch,field);setattr(self.batch,field,value);self.batch.save()
            with self.subTest(field=field),self.assertRaises(ValidationError):promote_source_record(self.record.pk,self.user)
            setattr(self.batch,field,old);self.batch.save()

    def test_pending_candidate_and_existing_inn_require_reconciliation(self):
        other=self.make_record(name="Другая строка")
        candidate=MergeCandidate.objects.create(left_record=self.record,right_record=other,confidence=.9)
        with self.assertRaisesMessage(ValidationError,"кандидаты"):promote_source_record(self.record.pk,self.user)
        candidate.state="rejected";candidate.save()
        promote_source_record(other.pk,self.user)
        with self.assertRaisesMessage(ValidationError,"уже существует"):promote_source_record(self.record.pk,self.user)

    def test_audit_failure_rolls_back_golden_version_and_source_link(self):
        with patch("apps.suppliers.services.append_event",side_effect=RuntimeError("control failure")):
            with self.assertRaises(RuntimeError):promote_source_record(self.record.pk,self.user)
        self.record.refresh_from_db()
        self.assertIsNone(self.record.golden_record_id)
        self.assertFalse(GoldenSupplier.objects.exists());self.assertFalse(GoldenSupplierVersion.objects.exists())

    def test_get_is_read_only_and_post_requires_explicit_confirmation(self):
        self.client.force_login(self.user)
        url=reverse("source_promote",args=[self.record.pk])
        self.assertContains(self.client.get(url),"Создать эталон из исходной записи")
        self.client.post(url,{"comment":"Проверено"})
        self.assertFalse(GoldenSupplier.objects.exists())
        response=self.client.post(url,{"comment":"Проверено","confirmed":"on"})
        self.assertEqual(response.status_code,302)
        self.assertEqual(GoldenSupplier.objects.count(),1)
