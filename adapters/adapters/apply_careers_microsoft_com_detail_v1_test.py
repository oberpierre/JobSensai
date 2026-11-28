import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApplyCareersMicrosoftComDetailMapping(
    DetailMappingSnapshotTest, unittest.TestCase
):
    basename = "apply_careers_microsoft_com_detail_v1"
