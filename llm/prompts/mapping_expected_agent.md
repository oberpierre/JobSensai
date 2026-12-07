# Extract the ground-truth snapshot for a $mapping_type API response

You are extracting the **ground truth** from a real job-board API response so an automated test can check a mapping against it. Read the response below and report exactly which posting URLs it carries.

## Task

List every job-posting URL the response carries. Then state two optional facts, each only when you can ground it:

- **Content URLs.** When a posting's own page is not where its content is served, such as a JavaScript shell with a separate details endpoint, give for each posting URL the address its content is fetched from. Infer it from the response or from what you know of the platform. Leave `content_urls` out when postings are fetched from their own URL.
- **Next page.** Only on a paging signal: a next link, a total-pages key or a cursor in the response, or a paging parameter in the response URL. A response cut to fit and a total of postings are never paging signals. Give the absolute URL of the following page, the response URL with only its paging parameter advanced. For offset paging the next offset is the current offset plus the postings shown, and for page-number paging the page number plus one. When the response URL lacks the paging parameter, the next URL has it appended at the end with its next value and every other query pair as written. Name the signal in `next_page_evidence`, as a key path of the response or the name of a URL parameter. Leave both out when there is no signal.

## Output

Return **only** a JSON object: no prose, no explanation, no markdown fences.

{"job_links": ["<absolute url>", ...], "content_urls": {"<posting url>": "<absolute content url>", ...}, "next_page_url": "<absolute url>", "next_page_evidence": "<signal>"}

`content_urls`, `next_page_url` and `next_page_evidence` are optional.

Rules:

- URLs must be **absolute**. Resolve relative URLs against the response URL: `$url`.
- Return JSON only. No markdown fences.
- Except for `content_urls`, report only what the response actually contains. Do not invent or guess values.
- Use an empty list when the response carries no posting URLs at all. Reply
  `{"job_links": []}`, never `{}` and never prose saying there are none.

## Response

$trim_notice

$body
