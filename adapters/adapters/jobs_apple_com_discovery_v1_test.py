import unittest

from adapters.adapters.jobs_apple_com_discovery_v1 import JobsAppleComDiscoveryAdapter
from adapters.adapters.snapshot import DiscoverySnapshotTest


class TestJobsAppleComDiscoveryAdapter(DiscoverySnapshotTest, unittest.TestCase):
    adapter_cls = JobsAppleComDiscoveryAdapter
    fixture_dir = "jobs_apple_com_discovery_v1"
