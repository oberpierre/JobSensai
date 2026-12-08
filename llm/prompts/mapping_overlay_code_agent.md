# Write the `jmespath` block for a company's overlay

You are an expert at JMESPath, a query language for JSON. A host mapping already reads postings from this API into the Silver schema, but for the posting below its result differs from what the posting states. Write an overlay: a `jmespath` block holding an expression for each field named below, which replaces that field of the host mapping for this company alone.

## The host mapping

Its `jmespath` block:

```json
$host_mapping
```

Its result on the posting:

```json
$host_result
```

## What the posting states

```json
$grounded
```

## Requirements

- Write an expression for every one of these fields, and for no other: $fields
- Every value is a JMESPath expression evaluated against the posting, and must evaluate to what the posting states for that field. `locations` and `categories` must each evaluate to a list of strings.
- `company_name` reads the field of the posting that states the company. When the posting states none, write the company you infer from the posting's source URL, shown below, as a JMESPath string literal, such as `'Acme'`. When you cannot infer one, omit the key.
- Two functions exist beyond JMESPath's own. `unescape(s)` decodes HTML entities once, and `markdown(s)` converts HTML to markdown. `pay` must evaluate to an object with exactly `min`, `max`, `currency` and `period`, or to null.
- `version`, `type`, `extends` and `company_keys` are written by the orchestrator, not by you. Do not include them.

## What categories and metadata mean

$silver_field_definitions

## Output

Return **only** `{"jmespath": {...}}`, with no prose and no markdown fences.

## Posting

Its source URL: $url

$body
