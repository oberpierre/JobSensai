import unittest

from adapters.adapters.snapshot import IndexMappingSnapshotTest


class TestApiLeverCoIndexMapping(IndexMappingSnapshotTest, unittest.TestCase):
    basename = "api_lever_co_index_v1"
