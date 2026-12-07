import unittest
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from scraper import sqlite_test_types  # noqa: F401
from scraper.models import Base, JobPosting, RawJobPosting, ScraperRun
from scraper.worker import JobWorker, WorkerConfig


class TombstoneSilverTest(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        self.session = sessionmaker(bind=engine)()
        self.addCleanup(self.session.close)
        self.worker = JobWorker(WorkerConfig(log_level="ERROR"))

    def _runs(self, spider: str) -> list[ScraperRun]:
        now = datetime.now(UTC)
        runs = [
            ScraperRun(
                id=uuid.uuid4(),
                spider_name=spider,
                started_at=now - timedelta(hours=hours),
            )
            for hours in (0, 1, 2, 3)
        ]
        self.session.add_all(runs)
        self.session.commit()
        return runs

    def _posting(
        self, url: str, run: ScraperRun | None, tombstoned: bool, raw: bool = True
    ) -> None:
        if raw:
            self.session.add(
                RawJobPosting(
                    url=url,
                    raw_content="<html></html>",
                    source_url=url,
                    last_seen_run_id=run.id if run else None,
                    deleted_at=datetime.now(UTC) if tombstoned else None,
                )
            )
        self.session.add(
            JobPosting(url=url, title="t", company_name="c", description="d")
        )
        self.session.commit()

    def _closed(self, url: str) -> bool:
        self.session.expire_all()
        row = self.session.query(JobPosting).filter_by(url=url).one()
        return row.deleted_at is not None

    def test_tombstoning_closes_the_silver_rows_of_tombstoned_postings(self) -> None:
        runs = self._runs("google")
        other = self._runs("unknown")
        self._posting("https://x/this-pass", runs[3], tombstoned=False)
        self._posting("https://x/earlier-pass", runs[3], tombstoned=True)
        self._posting("https://x/other-spider", other[3], tombstoned=True)
        self._posting("https://x/live", runs[0], tombstoned=False)
        self._posting("https://x/no-raw", None, tombstoned=False, raw=False)

        self.worker._perform_tombstoning(self.session, runs[0].id)

        self.assertTrue(self._closed("https://x/this-pass"))
        self.assertTrue(self._closed("https://x/earlier-pass"))
        self.assertTrue(self._closed("https://x/other-spider"))
        self.assertFalse(self._closed("https://x/live"))
        self.assertFalse(self._closed("https://x/no-raw"))


if __name__ == "__main__":
    unittest.main()
