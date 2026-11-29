"""The mapping engine's next page, against synthetic documents."""

import unittest

from adapters.adapters.mapping import MappedDetail, MappedIndex, MappingError

_PAGED = {
    "version": 1,
    "type": "index",
    "domains": ["api.example.com"],
    "jmespath": {"postings": "jobs[]", "posting_url": "url"},
    "pagination": {
        "param": "start",
        "offset": "to_number(request_param('start')) || `0`",
        "step": "length(jobs)",
    },
}


def _index(**pagination):
    return MappedIndex({**_PAGED, "pagination": {**_PAGED["pagination"], **pagination}})


class NextPageUrlTest(unittest.TestCase):
    def test_offset_advances_by_the_step_keeping_every_other_parameter(self):
        mapping = MappedIndex(_PAGED)

        url = mapping.next_page_url(
            {"jobs": [{}, {}, {}]}, "https://api.example.com/jobs?q=a%20b&start=10&z=1"
        )

        self.assertEqual(url, "https://api.example.com/jobs?q=a%20b&start=13&z=1")

    def test_a_request_without_the_parameter_starts_at_the_offset_expression(self):
        url = MappedIndex(_PAGED).next_page_url(
            {"jobs": [{}, {}]}, "https://api.example.com/jobs?q=a"
        )

        self.assertEqual(url, "https://api.example.com/jobs?q=a&start=2")

    def test_a_first_page_without_the_parameter_gets_it_appended_last(self):
        url = MappedIndex(_PAGED).next_page_url(
            {"jobs": [{}, {}, {}]}, "https://api.example.com/jobs?z=1&q=a%20b"
        )

        self.assertEqual(url, "https://api.example.com/jobs?z=1&q=a%20b&start=3")

    def test_every_copy_of_the_parameter_is_replaced_by_exactly_one(self):
        url = MappedIndex(_PAGED).next_page_url(
            {"jobs": [{}, {}]}, "https://api.example.com/jobs?start=1&q=a&start=5"
        )

        self.assertEqual(url, "https://api.example.com/jobs?start=7&q=a")

    def test_a_bracketed_parameter_name_keeps_the_encoding_it_had(self):
        mapping = _index(
            param="page[offset]", offset="to_number(request_param('page[offset]'))"
        )

        url = mapping.next_page_url(
            {"jobs": [{}] * 10},
            "https://api.example.com/jobs?q=a+b&page%5Boffset%5D=0&z=%7E",
        )

        self.assertEqual(
            url, "https://api.example.com/jobs?q=a+b&page%5Boffset%5D=10&z=%7E"
        )

    def test_a_name_with_delimiters_is_encoded_when_appended(self):
        mapping = _index(param="a&b=c")

        url = mapping.next_page_url({"jobs": [{}]}, "https://api.example.com/jobs?q=1")

        self.assertEqual(url, "https://api.example.com/jobs?q=1&a%26b%3Dc=1")

    def test_a_mapping_without_pagination_has_no_next_page(self):
        mapping = MappedIndex({k: v for k, v in _PAGED.items() if k != "pagination"})

        self.assertIsNone(mapping.next_page_url({"jobs": [{}]}, "https://a.example/j"))

    def test_a_literal_step_is_allowed(self):
        url = _index(step="`10`").next_page_url({}, "https://a.example/j?start=0")

        self.assertEqual(url, "https://a.example/j?start=10")

    def test_pagination_must_declare_exactly_param_offset_and_step(self):
        document = {**_PAGED, "pagination": {"param": "start"}}

        with self.assertRaises(MappingError):
            MappedIndex(document)

    def test_a_detail_document_cannot_paginate(self):
        document = {
            "version": 1,
            "type": "detail",
            "domains": ["a.example"],
            "jmespath": {"title": "title"},
            "pagination": _PAGED["pagination"],
        }

        with self.assertRaises(MappingError):
            MappedDetail(document)


class IndexExpressionRequestParamTest(unittest.TestCase):
    def test_posting_url_and_content_url_read_the_request_urls_parameters(self):
        mapping = MappedIndex(
            {
                **_PAGED,
                "jmespath": {
                    "postings": "jobs[]",
                    "posting_url": "join('', [request_param('base'), id])",
                    "content_url": "join('', ['/d/', request_param('lang'), id])",
                },
            }
        )

        refs = mapping.references(
            {"jobs": [{"id": "7"}]},
            "https://api.example.com/jobs?base=https://x.example/p/&lang=en",
        )

        self.assertEqual(refs[0].url, "https://x.example/p/7")
        self.assertEqual(refs[0].content_url, "https://api.example.com/d/en7")


class InvalidPagingTest(unittest.TestCase):
    def _assert_ends_with_warning(self, mapping, document, expected_text):
        with self.assertLogs("adapters.adapters.mapping", level="WARNING") as logs:
            url = mapping.next_page_url(document, "https://a.example/j?start=0")

        self.assertIsNone(url)
        self.assertIn(expected_text, logs.output[0])

    def test_a_negative_offset_ends_paging_with_a_warning(self):
        self._assert_ends_with_warning(_index(offset="`-1`"), {"jobs": [{}]}, "offset")

    def test_an_offset_that_is_not_a_number_ends_paging_with_a_warning(self):
        self._assert_ends_with_warning(_index(offset="'abc'"), {"jobs": [{}]}, "offset")

    def test_a_step_of_zero_ends_paging_with_a_warning(self):
        self._assert_ends_with_warning(_index(step="`0`"), {}, "step")

    def test_a_step_that_is_not_a_number_ends_paging_with_a_warning(self):
        self._assert_ends_with_warning(_index(step="missing"), {}, "step")

    def test_a_non_finite_offset_ends_paging_with_a_warning(self):
        mapping = _index(offset="to_number(request_param('start'))")
        for text in ("nan", "inf", "1e400"):
            with self.subTest(text=text):
                with self.assertLogs(
                    "adapters.adapters.mapping", level="WARNING"
                ) as logs:
                    url = mapping.next_page_url(
                        {"jobs": [{}]}, f"https://a.example/j?start={text}"
                    )

                self.assertIsNone(url)
                self.assertIn("offset", logs.output[0])

    def test_a_non_finite_step_ends_paging_with_a_warning(self):
        mapping = _index(step="size")
        for size in (float("nan"), float("inf")):
            with self.subTest(size=size):
                with self.assertLogs(
                    "adapters.adapters.mapping", level="WARNING"
                ) as logs:
                    url = mapping.next_page_url(
                        {"size": size}, "https://a.example/j?start=0"
                    )

                self.assertIsNone(url)
                self.assertIn("step", logs.output[0])

    def test_an_expression_that_raises_ends_paging_with_a_warning(self):
        # length() refuses null, so a response without `jobs` makes the step raise.
        self._assert_ends_with_warning(_index(), {}, "Paging ended")

    def test_an_offset_of_zero_is_valid(self):
        url = _index(offset="`0`", step="`5`").next_page_url(
            {}, "https://a.example/j?start=0"
        )

        self.assertEqual(url, "https://a.example/j?start=5")


if __name__ == "__main__":
    unittest.main()
