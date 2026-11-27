# Extract the ground-truth snapshot for a $mapping_type API response

You are extracting the **ground truth** from a real job-board API response so an automated test can check a mapping against it. Read the response below and report exactly which posting URLs it carries.

## Task

List every job-posting URL the response carries. Then state two optional facts, each only when you can ground it:

- **Content URLs.** When a posting's own page is not where its content is served, such as a JavaScript shell with a separate details endpoint, give for each posting URL the address its content is fetched from. Infer it from the response or from what you know of the platform. Leave `content_urls` out when postings are fetched from their own URL.
- **Next page.** When the response is one page of a paged list, give the absolute URL of the following page: the response URL with only its paging parameter advanced. For offset paging the next page is offset plus the postings shown, so count the postings you see even when the response was cut to fit, because the mapping is checked against that same cut response. For page-number paging it is the page number plus one. When the response URL lacks the paging parameter, write the next URL with the parameter appended at the end with its next value and every other query pair as written. Leave `next_page_url` out when the response is the whole list.

## Output

Return **only** a JSON object: no prose, no explanation, no markdown fences.

{"job_links": ["<absolute url>", ...], "content_urls": {"<posting url>": "<absolute content url>", ...}, "next_page_url": "<absolute url>"}

`content_urls` and `next_page_url` are optional.

Rules:

- URLs must be **absolute**. Resolve relative URLs against the response URL: `$url`.
- Return JSON only. No markdown fences.
- Except for `content_urls`, report only what the response actually contains. Do not invent or guess values.
- Use an empty list when the response carries no posting URLs at all. Reply
  `{"job_links": []}`, never `{}` and never prose saying there are none.

## Response

$trim_notice

$body
