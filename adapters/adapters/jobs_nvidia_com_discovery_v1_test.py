import unittest

from adapters.adapters.jobs_nvidia_com_discovery_v1 import JobsNvidiaComDiscoveryAdapter
from adapters.adapters.snapshot import DiscoverySnapshotTest


class TestJobsNvidiaComDiscoveryAdapter(DiscoverySnapshotTest, unittest.TestCase):
    adapter_cls = JobsNvidiaComDiscoveryAdapter
    fixture_dir = "jobs_nvidia_com_discovery_v1"
