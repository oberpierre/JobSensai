import unittest

from adapters.adapters.jobs_apple_com_extraction_v1 import JobsAppleComExtractionAdapter
from adapters.adapters.snapshot import ExtractionSnapshotTest


class TestJobsAppleComExtractionAdapter(ExtractionSnapshotTest, unittest.TestCase):
    adapter_cls = JobsAppleComExtractionAdapter
    fixture_dir = "jobs_apple_com_extraction_v1"
