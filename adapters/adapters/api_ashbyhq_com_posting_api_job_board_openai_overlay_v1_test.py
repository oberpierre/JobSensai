import unittest

from adapters.adapters.snapshot import DetailMappingSnapshotTest


class TestApiAshbyhqComPostingApiJobBoardOpenaiOverlayMapping(
    DetailMappingSnapshotTest, unittest.TestCase
):
    basename = "api_ashbyhq_com_posting_api_job_board_openai_overlay_v1"
