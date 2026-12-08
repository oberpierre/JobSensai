import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestJobsNvidiaComOverlayMapping(DetailMappingSnapshotTest, unittest.TestCase):
    basename = "jobs_nvidia_com_overlay_v1"
