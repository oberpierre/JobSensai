import unittest

from adapters.adapters.jobs_nvidia_com_extraction_v1 import (
    JobsNvidiaComExtractionAdapter,
)
from adapters.adapters.snapshot import ExtractionSnapshotTest


class TestJobsNvidiaComExtractionAdapter(ExtractionSnapshotTest, unittest.TestCase):
    adapter_cls = JobsNvidiaComExtractionAdapter
    fixture_dir = "jobs_nvidia_com_extraction_v1"
