import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApiLeverCoDetailMapping(DetailMappingSnapshotTest, unittest.TestCase):
    basename = "api_lever_co_detail_v1"
