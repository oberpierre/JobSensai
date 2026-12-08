**Board**:
One start URL, fetched as one source per crawl. A source that filters and pages on its side gets one board per region, and a source that answers with everything at once gets a single board whose regions are repeated `filter.` values.
_Avoid_: site, career page, feed

**Start URL**:
A board's configured URL, as entered on the admin screen, `filter.` parameters included.
_Avoid_: board URL, feed URL

**Request URL**:
The URL a page of a board was requested at: the start URL without its `filter.` parameters for the first page, and the generated next-page URL after that.
_Avoid_: fetch URL

**Posting URL**:
A posting's identity, the page a candidate opens, stored as the `url` column in Bronze and Silver.
_Avoid_: job link, detail URL

**Content URL**:
Where an index mapping says a posting's content is fetched from, when that differs from its posting URL.
_Avoid_: detail URL, fetch URL

**Source URL**:
The response a Bronze row's content was taken from: the request URL for a posting already in a feed, otherwise the posting URL or content URL that was fetched.
_Avoid_: origin URL

**Host mapping**:
A detail mapping declaring `domains`, which serves every posting on its hosts. It never states a company as a literal.
_Avoid_: base mapping, global mapping

**Company key**:
A source URL's lowercase host and path, without its trailing slash, query or fragment, which names one company on a shared host. A company's regional boards share one company key.
_Avoid_: tenant, tenant key, board key, board path

**Overlay**:
A document that extends one host mapping for the company keys it lists, replacing only the fields it states, so the two together still make one detail mapping.
_Avoid_: override, patch, board mapping
