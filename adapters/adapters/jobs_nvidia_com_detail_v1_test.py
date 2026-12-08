import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestJobsNvidiaComDetailMapping(DetailMappingSnapshotTest, unittest.TestCase):
    basename = "jobs_nvidia_com_detail_v1"
