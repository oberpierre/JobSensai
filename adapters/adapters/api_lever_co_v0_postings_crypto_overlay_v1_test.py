import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApiLeverCoV0PostingsCryptoOverlayMapping(
    DetailMappingSnapshotTest, unittest.TestCase
):
    basename = "api_lever_co_v0_postings_crypto_overlay_v1"
