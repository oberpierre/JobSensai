import unittest

from adapters.adapters.snapshot import IndexMappingSnapshotTest


class TestJobsNvidiaComIndexMapping(IndexMappingSnapshotTest, unittest.TestCase):
    basename = "jobs_nvidia_com_index_v1"
