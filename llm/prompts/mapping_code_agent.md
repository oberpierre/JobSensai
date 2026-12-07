# Write the `jmespath` block for a $mapping_type mapping

You are an expert at JMESPath, a query language for JSON. Below is a real job-board API response. Write the `jmespath` block of a mapping document that finds every posting in it.

## Document shape

A finished mapping document looks like this:

```json
{
  "version": 1,
  "type": "index",
  "domains": ["careers-api.example.org"],
  "jmespath": {
    "postings": "results.vacancies[]",
    "posting_url": "links.public_page"
  }
}
```

Every value under `jmespath` is a JMESPath expression. `postings` is evaluated against the whole response and must select the list of posting elements. `posting_url` is evaluated against one posting element and must select that posting's URL.

A posting that is fetched from another address than the one it is identified by adds an optional `content_url` expression, evaluated against one posting element like `posting_url`. A response that is one page of a paged list adds an optional `pagination` block beside `jmespath`. Offset paging looks like this:

```json
{
  "jmespath": {
    "postings": "data.positions[]",
    "posting_url": "positionUrl",
    "content_url": "join('', ['https://careers.example.org/api/details?id=', to_string(id)])"
  },
  "pagination": {
    "param": "start",
    "offset": "to_number(request_param('start') || '0')",
    "step": "length(data.positions)"
  }
}
```

Page-number paging differs only in its `pagination` block: `{"param": "page", "offset": "to_number(request_param('page') || '1')", "step": "`1`"}`.

`param` is the literal name of the paging query parameter, whatever the request URL uses. `offset` and `step` are expressions evaluated against the whole response, and `request_param('<name>')` reads a query parameter of the request URL as a string, so wrap it in `to_number`. The next page is the request URL with that parameter set to offset plus step. Each `offset` defaults when the request URL lacks the parameter: offset paging to `0`, and page-number paging to the board's first page. The next offset advances by the postings the response shows, so derive `step` from them, as in `length(data.positions)`, and never write it as a literal. Page-number paging steps by the literal `1`.

## Requirements

- `postings` and `posting_url` are both required, and `content_url` is the only other key the `jmespath` object may hold. Write `content_url` whenever the response or what you know of the platform gives where a posting's content is served, and `pagination` only on a paging signal: a next link, a total-pages key or a cursor in the response, or a paging parameter in the request URL. A response cut to fit and a total of postings are never paging signals. Otherwise omit them.
- `version`, `type` and `domains` are written by the orchestrator, not by you. Do not include them. Anything you put there is discarded.
- The domains this mapping will serve: $domains
- The request URL the response below answered: `$url`. Name `pagination`'s `param` after the paging parameter this URL carries.

## Output

Return **only** a JSON object, in exactly this shape, with no prose and no markdown fences:

{"jmespath": {"postings": "...", "posting_url": "..."}}

Add `"content_url"` inside `jmespath` and a sibling `"pagination": {"param": "...", "offset": "...", "step": "..."}` where they apply.

## Response

$trim_notice

$body
