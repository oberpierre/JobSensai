import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApiAshbyhqComPostingApiJobBoardMistralAiOverlayMapping(
    DetailMappingSnapshotTest, unittest.TestCase
):
    basename = "api_ashbyhq_com_posting_api_job_board_mistral_ai_overlay_v1"
