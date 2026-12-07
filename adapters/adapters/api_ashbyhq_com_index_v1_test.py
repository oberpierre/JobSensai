import unittest

from adapters.adapters.snapshot import IndexMappingSnapshotTest


class TestApiAshbyhqComIndexMapping(IndexMappingSnapshotTest, unittest.TestCase):
    basename = "api_ashbyhq_com_index_v1"
