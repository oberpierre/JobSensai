import json
import unittest
import uuid
from collections import Counter
from pathlib import Path
from unittest.mock import MagicMock, patch

from scrapy.http import TextResponse
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from adapters.adapters.mapping import MappedDetail, MappedIndex
from scraper.models import (
    START_URL_TYPE_API,
    Base,
    JobPosting,
    RawJobPosting,
    StartUrl,
)
from scraper.silver_worker import SilverWorker, SilverWorkerConfig
from scraper.spiders.discovery_spider import DiscoverySpider
from scraper.worker import JobWorker, WorkerConfig

_RESPONSES = json.loads(
    (Path(__file__).parent / "fixtures" / "eightfold_responses.json").read_text()
)

_HOST = "https://careers.example.com"
_SEARCH = (
    f"{_HOST}/api/pcsx/search?domain=example.com&location={{}}"
    "&start=0&sort_by=timestamp"
)
_DETAILS = f"{_HOST}/api/pcsx/position_details?domain=example.com&position_id={{}}"

_INDEX_MAPPING = {
    "version": 1,
    "type": "index",
    "domains": ["careers.example.com"],
    "jmespath": {
        "postings": "data.positions[]",
        "posting_url": "positionUrl",
        "content_url": (
            "join('', ['/api/pcsx/position_details?domain=example.com&position_id=',"
            " to_string(id)])"
        ),
    },
    "pagination": {
        "param": "start",
        "offset": "to_number(request_param('start'))",
        "step": "length(data.positions)",
    },
}

_DETAIL_MAPPING = {
    "version": 1,
    "type": "detail",
    "domains": ["careers.example.com"],
    "jmespath": {
        "title": "data.name",
        "company_name": "'Example Corp'",
        "locations": "data.locations",
        "categories": "[data.department]",
        "description": "markdown(data.jobDescription)",
    },
}


# sqlite has no JSONB/UUID types, and Base.metadata.create_all() would fail
# against it otherwise. Rendering them as TEXT is safe because only row
# persistence is under test here, not the columns' real types.
@compiles(JSONB, "sqlite")
@compiles(UUID, "sqlite")
def _render_as_text_on_sqlite(element, compiler, **kw):
    return "TEXT"


class TestPagedBoardIngest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        self.SessionLocal = sessionmaker(bind=engine)

        for target in (
            "scraper.spiders.discovery_spider.SessionLocal",
            "scraper.worker.SessionLocal",
            "scraper.silver_worker.SessionLocal",
            "scraper.ingest_events.SessionLocal",
        ):
            patcher = patch(target, self.SessionLocal)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.board_names = {uuid.uuid4(): name for name in ("Singapore", "Switzerland")}
        session = self.SessionLocal()
        session.add_all(
            StartUrl(
                id=board_id,
                name=name,
                url=_SEARCH.format(name),
                type=START_URL_TYPE_API,
            )
            for board_id, name in self.board_names.items()
        )
        session.commit()
        session.close()

        self.spider = DiscoverySpider()
        self.spider.redis_client = MagicMock()
        index_mapping = MappedIndex(_INDEX_MAPPING)
        self.spider.registry.get_index_mapping = lambda url: index_mapping

        self.bronze = JobWorker(
            WorkerConfig(
                redis_host="localhost",
                redis_port=6379,
                queue_name="raw_job_items",
                silver_queue_name="silver_generation_tasks",
                log_level="ERROR",
            )
        )
        self.bronze.redis = MagicMock()

        self.silver = SilverWorker(
            SilverWorkerConfig(
                redis_host="localhost",
                redis_port=6379,
                queue_name="silver_generation_tasks",
                log_level="ERROR",
            )
        )
        self.silver.redis = MagicMock()
        detail_mapping = MappedDetail(_DETAIL_MAPPING)
        self.silver.registry.get_detail_mapping = lambda url: detail_mapping

    def _crawl(self) -> None:
        run_id = str(uuid.uuid4())
        pending = list(self.spider.start_requests())
        while pending:
            request = pending.pop(0)
            response = TextResponse(
                url=request.url,
                body=json.dumps(_RESPONSES[request.url]).encode(),
                headers={"Content-Type": "application/json"},
                request=request,
            )
            for result in request.callback(response):
                if hasattr(result, "callback"):
                    pending.append(result)
                    continue
                self.bronze.process_message(
                    json.dumps({"type": "ITEM", "run_id": run_id, "item": dict(result)})
                )

    def _refine(self) -> None:
        for call in self.bronze.redis.lpush.call_args_list:
            self.silver.process_message(call.args[1])

    def _rows(self, model):
        session = self.SessionLocal()
        try:
            return session.query(model).all()
        finally:
            session.close()

    def test_paged_board_ingests_every_page_from_recorded_responses(self):
        self._crawl()
        self._refine()

        bronze = self._rows(RawJobPosting)
        self.assertEqual(
            Counter(self.board_names[row.start_url_id] for row in bronze),
            {"Switzerland": 3, "Singapore": 4},
        )
        for row in bronze:
            position_id = row.url.rsplit("/", 1)[1]
            self.assertEqual(row.url, f"{_HOST}/careers/job/{position_id}")
            self.assertEqual(row.source_url, _DETAILS.format(position_id))
        self.assertEqual(
            sorted(row.title for row in self._rows(JobPosting)),
            [
                "Cloud Architect",
                "Data Engineer",
                "Product Designer",
                "Program Manager",
                "Sales Engineer",
                "Security Analyst",
                "Support Lead",
            ],
        )


if __name__ == "__main__":
    unittest.main()
