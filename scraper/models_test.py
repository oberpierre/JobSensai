import unittest
import uuid

from sqlalchemy import Numeric, Text

from scraper.models import (
    START_URL_TYPE_API,
    START_URL_TYPE_HTML_CRAWL,
    IngestEvent,
    JobPosting,
    RawJobPosting,
    StartUrl,
)


class TestModels(unittest.TestCase):
    def test_start_url_creation(self):
        start_url = StartUrl(
            id=uuid.uuid4(),
            name="Google Careers",
            url="https://www.google.com/about/careers/applications/jobs/results/",
            type=START_URL_TYPE_HTML_CRAWL,
        )

        self.assertEqual(start_url.name, "Google Careers")
        self.assertEqual(start_url.type, START_URL_TYPE_HTML_CRAWL)

    def test_start_url_type_constants_are_distinct(self):
        self.assertNotEqual(START_URL_TYPE_HTML_CRAWL, START_URL_TYPE_API)

    def test_raw_job_posting_carries_its_start_url_id(self):
        start_url_id = uuid.uuid4()
        posting = RawJobPosting(
            id=uuid.uuid4(),
            url="https://example.com/job/1",
            raw_content="<html/>",
            source_url="https://example.com/job/1",
            start_url_id=start_url_id,
        )

        self.assertEqual(posting.start_url_id, start_url_id)

    def test_job_posting_creation(self):
        job_posting = JobPosting(
            id=uuid.uuid4(),
            url="http://example.com/job/1",
            title="Software Engineer III, Generative AI",
            company_name="Google",
            employment_type="Full time",
            locations=["Remote", "Seattle, WA"],
            categories=["Engineering"],
            description="A great job.",
        )

        self.assertEqual(job_posting.title, "Software Engineer III, Generative AI")
        self.assertEqual(job_posting.company_name, "Google")
        self.assertEqual(job_posting.employment_type, "Full time")
        self.assertEqual(job_posting.locations, ["Remote", "Seattle, WA"])
        self.assertEqual(job_posting.categories, ["Engineering"])

    def test_pay_columns_are_nullable(self):
        columns = JobPosting.__table__.c

        for name in ("pay_min", "pay_max", "pay_currency", "pay_period"):
            self.assertTrue(columns[name].nullable, name)
        for name in ("pay_min", "pay_max"):
            self.assertIsInstance(columns[name].type, Numeric)
            self.assertEqual(columns[name].type.precision, 12)
            self.assertEqual(columns[name].type.scale, 2)
        for name in ("pay_currency", "pay_period"):
            self.assertIsInstance(columns[name].type, Text)


class TestStartUrlDeletion(unittest.TestCase):
    def test_start_url_id_declares_on_delete_set_null(self):
        column = RawJobPosting.__table__.columns["start_url_id"]
        (foreign_key,) = column.foreign_keys

        self.assertEqual(foreign_key.ondelete, "SET NULL")
        self.assertTrue(column.nullable)


class TestRawJobPostingBronzeColumns(unittest.TestCase):
    def test_content_type_is_not_null_and_defaults_to_text_html(self):
        column = RawJobPosting.__table__.columns["content_type"]

        self.assertFalse(column.nullable)
        self.assertEqual(column.default.arg, "text/html")

    def test_source_url_is_not_null(self):
        column = RawJobPosting.__table__.columns["source_url"]

        self.assertFalse(column.nullable)


class TestStartUrlActive(unittest.TestCase):
    def test_active_column_is_not_null_and_defaults_true(self):
        column = StartUrl.__table__.columns["active"]

        self.assertFalse(column.nullable)
        self.assertTrue(column.default.arg)
        self.assertEqual(str(column.server_default.arg), "true")


class TestStartUrlRequiresRendering(unittest.TestCase):
    def test_requires_rendering_is_not_null_and_defaults_false(self):
        column = StartUrl.__table__.columns["requires_rendering"]

        self.assertFalse(column.nullable)
        self.assertFalse(column.default.arg)
        self.assertEqual(str(column.server_default.arg), "false")


class TestIngestEventColumns(unittest.TestCase):
    def test_domain_is_not_null_and_indexed(self):
        column = IngestEvent.__table__.columns["domain"]

        self.assertFalse(column.nullable)
        self.assertTrue(column.index)

    def test_start_url_id_is_nullable_with_on_delete_set_null(self):
        column = IngestEvent.__table__.columns["start_url_id"]
        (foreign_key,) = column.foreign_keys

        self.assertTrue(column.nullable)
        self.assertEqual(foreign_key.ondelete, "SET NULL")

    def test_required_and_optional_columns(self):
        columns = IngestEvent.__table__.columns

        for name in ("occurred_at", "source_url", "stage", "reason"):
            self.assertFalse(columns[name].nullable, name)
        for name in ("posting_url", "detail"):
            self.assertTrue(columns[name].nullable, name)


if __name__ == "__main__":
    unittest.main()
