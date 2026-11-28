import unittest

from adapters.adapters.snapshot import IndexMappingSnapshotTest


class TestApplyCareersMicrosoftComIndexMapping(
    IndexMappingSnapshotTest, unittest.TestCase
):
    basename = "apply_careers_microsoft_com_index_v1"
