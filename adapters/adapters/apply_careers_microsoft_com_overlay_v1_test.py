import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApplyCareersMicrosoftComOverlayMapping(
    DetailMappingSnapshotTest, unittest.TestCase
):
    basename = "apply_careers_microsoft_com_overlay_v1"
