import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApiAshbyhqComDetailMapping(DetailMappingSnapshotTest, unittest.TestCase):
    basename = "api_ashbyhq_com_detail_v1"
