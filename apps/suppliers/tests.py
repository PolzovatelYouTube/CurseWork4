from difflib import SequenceMatcher
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings

from apps.quality.validators import valid_inn
from apps.sources.models import DataSource, ImportBatch, SourceRecord
from .models import MergeCandidate
from .services import approve_candidate, find_merge_candidates, match_score, reject_candidate
from django.core.exceptions import ValidationError
from unittest.mock import patch
from .models import GoldenSupplier, GoldenSupplierVersion
from apps.audit.models import AuditEvent


class MergeConflictTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("synthetic-steward")
        self.source = DataSource.objects.create(name="Synthetic", code="synthetic", kind=DataSource.Kind.CSV, owner=self.user)
        batch = ImportBatch.objects.create(source=self.source, uploaded_by=self.user, original_name="synthetic.csv", checksum_sha256="merge")
        self.left = SourceRecord.objects.create(source=self.source, batch=batch, name="Alpha", inn="7707083893", email="left@example.invalid", raw_payload={})
        self.right = SourceRecord.objects.create(source=self.source, batch=batch, name="Beta", inn="7707083893", email="right@example.invalid", raw_payload={})
        self.candidate = MergeCandidate.objects.create(left_record=self.left, right_record=self.right, confidence=.9)
        self.choices = {"name": "right", "email": "left"}

    def assert_unchanged(self):
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.state, MergeCandidate.State.PENDING)
        self.left.refresh_from_db()
        self.right.refresh_from_db()
        self.assertIsNone(self.left.golden_record_id)
        self.assertIsNone(self.right.golden_record_id)
        self.assertFalse(GoldenSupplierVersion.objects.exists())
        self.assertFalse(AuditEvent.objects.filter(action="MERGE_APPROVED").exists())

    def test_selected_fields_version_and_provenance(self):
        golden = approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assertEqual((golden.name, golden.email), ("Beta", "left@example.invalid"))
        self.assertEqual(golden.versions.get().snapshot["name"], "Beta")
        event = AuditEvent.objects.get(action="MERGE_APPROVED")
        self.assertEqual(event.metadata["field_sources"]["name"]["record_id"], self.right.pk)
        self.left.refresh_from_db()
        self.right.refresh_from_db()
        self.assertEqual(self.left.golden_record_id, self.right.golden_record_id)

    def test_missing_or_forged_choice_is_rejected(self):
        for choices in ({}, {"name": "forged"}, {"unknown": "left"}):
            with self.subTest(choices=choices), self.assertRaises(ValidationError):
                approve_candidate(self.candidate.pk, self.user, choices=choices)
            self.assert_unchanged()

    def test_invalid_inn_is_rejected(self):
        self.left.inn = self.right.inn = "7707083894"
        self.left.save(); self.right.save()
        with self.assertRaises(ValidationError):
            approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assert_unchanged()

    def test_unique_inn_conflict_is_rejected(self):
        GoldenSupplier.objects.create(name="Existing", inn="7707083893", created_by=self.user, updated_by=self.user)
        with self.assertRaises(ValidationError):
            approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assert_unchanged()

    def test_failure_after_version_rolls_back_entire_merge(self):
        with patch("apps.suppliers.services.append_event", side_effect=RuntimeError("Synthetic audit failure")):
            with self.assertRaises(RuntimeError):
                approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assert_unchanged()
        self.assertFalse(GoldenSupplier.objects.exists())

    def test_two_existing_goldens_preserve_history_and_transfer_links(self):
        for record, inn in ((self.left, "7707083893"), (self.right, "7707083894")):
            record.golden_record = GoldenSupplier.objects.create(name=record.name, inn=inn, created_by=self.user, updated_by=self.user)
            record.save(update_fields=["golden_record"])
        donor_id = self.right.golden_record_id
        GoldenSupplierVersion.objects.create(golden=self.right.golden_record, version=1, snapshot={"name": "Beta"}, changed_by=self.user, reason="Synthetic original")
        extra = SourceRecord.objects.create(source=self.source, batch=self.left.batch, name="Extra", raw_payload={}, golden_record=self.right.golden_record)
        survivor = approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assertEqual(survivor.pk, self.left.golden_record_id)
        donor = GoldenSupplier.objects.get(pk=donor_id)
        self.assertEqual(donor.merged_into_id, survivor.pk)
        self.assertEqual(donor.versions.get().snapshot, {"name": "Beta"})
        extra.refresh_from_db()
        self.assertEqual(extra.golden_record_id, survivor.pk)
        with self.assertRaises(ValidationError):
            donor.save()

    def test_http_invalid_choice_reports_error(self):
        from django.contrib.auth.models import Group
        from django.urls import reverse
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.client.force_login(self.user)
        response = self.client.post(reverse("decide_candidate", args=[self.candidate.pk, "approve"]), {"choose_name": "forged"})
        self.assertEqual(response.status_code, 302)
        self.assert_unchanged()

    def test_conflict_page_shows_source_and_choices(self):
        from django.contrib.auth.models import Group
        from django.urls import reverse
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.client.force_login(self.user)
        response = self.client.get(reverse("candidates"))
        self.assertContains(response, "Synthetic")
        self.assertContains(response, 'name="choose_name"')
        self.assertContains(response, 'name="choose_email"')

    def test_unique_race_returns_message_and_rolls_back(self):
        from django.contrib.auth.models import Group
        from django.contrib.messages import get_messages
        from django.db import IntegrityError
        from django.urls import reverse
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.client.force_login(self.user)
        with patch("apps.suppliers.services.GoldenSupplier.save", side_effect=IntegrityError("Synthetic uniqueness race")):
            response = self.client.post(reverse("decide_candidate", args=[self.candidate.pk, "approve"]),
                {"choose_name": "right", "choose_email": "left"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(any("конфликт уникальности" in str(message) for message in get_messages(response.wsgi_request)))
        self.assert_unchanged()

    def test_repeat_decision_does_not_create_another_version(self):
        approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        with self.assertRaises(MergeCandidate.DoesNotExist):
            approve_candidate(self.candidate.pk, self.user, choices=self.choices)
        self.assertEqual(GoldenSupplierVersion.objects.count(), 1)


@override_settings(FUZZY_MATCH_THRESHOLD=0.72)
class FindMergeCandidatesTests(TestCase):
    def test_candidate_pages_reach_pairs_beyond_previous_200_limit(self):
        from django.contrib.auth.models import Group
        from django.urls import reverse
        self.user.groups.add(Group.objects.get_or_create(name="Data Steward")[0])
        self.client.force_login(self.user)
        left = self.make_record(self.previous)
        rights = SourceRecord.objects.bulk_create([SourceRecord(batch=self.current, source=self.source,
                      name=f"Synthetic {i}", inn="7707083893", raw_payload={}) for i in range(201)])
        MergeCandidate.objects.bulk_create([MergeCandidate(left_record=left,right_record=right,confidence=.9) for right in rights])
        response = self.client.get(reverse("candidates"), {"page":9})
        self.assertEqual(response.context["page"].paginator.count,201)
        self.assertEqual(len(response.context["candidates"]),1)
        self.assertEqual(response.context["candidates"][0].right_record_id,rights[-1].pk)
        self.assertContains(response,"9 / 9")

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="synthetic-steward")
        self.source = DataSource.objects.create(
            name="Synthetic source", code="synthetic", kind=DataSource.Kind.CSV,
            owner=self.user,
        )
        self.previous = self.make_batch("previous")
        self.current = self.make_batch("current")

    def make_batch(self, label):
        return ImportBatch.objects.create(
            source=self.source, uploaded_by=self.user, original_name=label + ".csv",
            checksum_sha256=label, status=ImportBatch.Status.COMPLETED,
        )

    def make_record(self, batch, name="SYNTHETIC ALPHA", inn="7707083893", address="TEST STREET"):
        return SourceRecord.objects.create(
            batch=batch, source=self.source, name=name, inn=inn,
            normalized={"name": name, "inn": inn, "address": address},
            raw_payload={}, fingerprint="synthetic", is_valid=True,
        )

    def make_cross_batch_pair(self):
        old = self.make_record(self.previous)
        new = self.make_record(self.current)
        find_merge_candidates(self.current.pk)
        candidate = MergeCandidate.objects.get()
        self.assertEqual((candidate.left_record_id, candidate.right_record_id), (old.pk, new.pk))
        return candidate

    def test_equal_valid_inn_across_sequential_batches(self):
        self.assertTrue(valid_inn("7707083893"))
        candidate = self.make_cross_batch_pair()
        self.assertEqual(candidate.exact_reasons, ["inn"])
        self.assertEqual(candidate.confidence, 1.0)

    def test_repeated_search_in_both_directions_creates_one_pair(self):
        candidate = self.make_cross_batch_pair()
        for batch in (self.current, self.previous, self.current):
            find_merge_candidates(batch.pk)
        self.assertEqual(list(MergeCandidate.objects.values_list("pk", flat=True)), [candidate.pk])

    def assert_decision_preserved(self, decide):
        candidate = self.make_cross_batch_pair()
        decide(candidate.pk, self.user, "Synthetic decision")
        before = MergeCandidate.objects.values().get(pk=candidate.pk)
        record = candidate.right_record
        record.normalized = {"name": "ZZZZ", "inn": "7707083893", "address": "OTHER"}
        record.save(update_fields=["normalized"])
        find_merge_candidates(self.current.pk)
        find_merge_candidates(self.previous.pk)
        self.assertEqual(MergeCandidate.objects.count(), 1)
        self.assertEqual(MergeCandidate.objects.values().get(pk=candidate.pk), before)

    def test_repeated_search_preserves_approved_candidate(self):
        self.assert_decision_preserved(approve_candidate)

    def test_repeated_search_preserves_rejected_candidate(self):
        self.assert_decision_preserved(reject_candidate)

    def test_same_batch_compares_each_distinct_pair_once(self):
        records = [self.make_record(self.current) for _ in range(3)]
        find_merge_candidates(self.current.pk)
        find_merge_candidates(self.current.pk)
        self.assertEqual(
            set(MergeCandidate.objects.values_list("left_record_id", "right_record_id")),
            {(records[0].pk, records[1].pk), (records[0].pk, records[2].pk), (records[1].pk, records[2].pk)},
        )

    def test_search_compares_all_other_batches(self):
        old = self.make_record(self.previous)
        new = self.make_record(self.current)
        later = self.make_record(self.make_batch("later"))
        find_merge_candidates(self.current.pk)
        self.assertEqual(
            set(MergeCandidate.objects.values_list("left_record_id", "right_record_id")),
            {(old.pk, new.pk), (new.pk, later.pk)},
        )

    def test_below_threshold_does_not_create_candidate(self):
        self.make_record(self.previous, name="AAAA", inn="", address="AAAA")
        self.make_record(self.current, name="ZZZZ", inn="", address="ZZZZ")
        find_merge_candidates(self.current.pk)
        self.assertFalse(MergeCandidate.objects.exists())

    def test_empty_or_unknown_batch_does_not_create_candidate(self):
        self.make_record(self.previous)
        find_merge_candidates(self.current.pk)
        find_merge_candidates(999999)
        self.assertFalse(MergeCandidate.objects.exists())


class MatchScoreRegressionTests(SimpleTestCase):
    def score(self, left, right):
        return match_score(SimpleNamespace(normalized=left), SimpleNamespace(normalized=right))

    def test_empty_values_and_invalid_exact_values_are_not_evidence(self):
        for payload in ({}, {"name": "", "address": ""}, {"inn": "0000000000"},
                        {"email": "invalid"}, {"phone": "+12"}):
            with self.subTest(payload=payload):
                score, similarity, reasons = self.score(payload, payload)
                self.assertEqual((score, similarity, reasons), (0.0, 0.0, []))

    def test_different_valid_inns_override_shared_contacts_and_identical_name(self):
        self.assertTrue(valid_inn("7736050003"))
        left = {"name": "АЛЬФА", "inn": "7707083893", "email": "shared@example.invalid", "phone": "+74950000000"}
        right = {**left, "inn": "7736050003"}
        self.assertEqual(self.score(left, right)[0], 0)

    def test_shared_valid_contact_requires_name_support(self):
        for field, value in (("email", "shared@example.invalid"), ("phone", "+74950000000")):
            self.assertEqual(self.score({field: value}, {field: value})[0], 0)

    def test_empty_address_does_not_add_similarity(self):
        score, _, _ = self.score({"name": "ALPHA"}, {"name": "ALPHA"})
        self.assertEqual(score, 0)

    def test_existing_score_formula_for_all_branches(self):
        left = {"name": "SYNTHETIC ALPHA", "address": "TEST STREET"}
        right = {"name": "SYNTHETIC ALFA", "address": "TEST ROAD"}
        from .services import text_similarity
        name = text_similarity(left["name"], right["name"])
        address = text_similarity(left["address"], right["address"])
        cases = [
            ("inn", "7707083893", 0.90 + 0.10 * name, ["inn"]),
            ("email", "synthetic@example.invalid", 0.75 + 0.25 * name, ["email"]),
            ("phone", "+74950000000", 0.65 + 0.25 * name + 0.10 * address, ["phone"]),
            (None, None, 0.0, []),
        ]
        for field, value, expected, reasons in cases:
            with self.subTest(field=field):
                ln, rn = left.copy(), right.copy()
                if field:
                    ln[field] = rn[field] = value
                confidence, similarity, actual_reasons = match_score(
                    SimpleNamespace(normalized=ln), SimpleNamespace(normalized=rn),
                )
                self.assertAlmostEqual(confidence, expected)
                self.assertAlmostEqual(similarity, name)
                self.assertEqual(actual_reasons, reasons)
