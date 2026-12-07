---
name: google-patents-fetch
description: Search global Google Patents, extract full claims and specification descriptions, and download structurally verified patent PDFs directly via patents.google.com (local Chromium headless rendering for search, HTTP microdata for details and PDF links) with optional bounded fallback to SEARCHAPI_API_KEY or SERPAPI_API_KEY. Use for patent discovery, technical full-text inspection, and PDF acquisition; do not use for CAPTCHA circumvention, OCR, or cross-source LCA synthesis.
---

# Google Patents Fetch

Use the unified CLI-owned `google-patents.patents` capability (`download-pdf`,
`fetch-details`, and `search`). It runs web-first with zero required API keys
and optionally routes to a configured bounded API key (`SEARCHAPI_API_KEY` or
`SERPAPI_API_KEY`) when direct web access is unavailable or rate-limited.

This Skill owns intent routing, directory discipline, and anti-abuse boundaries;
the CLI TypeScript runtime owns local Chromium detection, 1.5s request pacing,
`google-src-text` translation cleanup, traffic-challenge detection, API fallback
routing, `%PDF-`/`%%EOF`/`pdf-lib` validation, transactional staging, and
receipts.

## Before running

1. Read `references/tiangong-data-requirement.json`.
2. Use the caller- or workspace-resolved stable CLI. Confirm the required
   operation contract majors and features: `google-patents.web-primary`,
   `google-patents.pdf-verification`, `google-patents.description-fetch`, and
   `google-patents.api-fallback`.
3. Run `data describe` and `data doctor` (`data doctor --live` verifies public
   detail access and checks whether Chrome/Edge/Chromium is installed locally):

```bash
tiangong-ai data describe google-patents.patents --json
tiangong-ai data doctor google-patents.patents --json
```

## Prepare and run the 3 atomic operations

### Operation 1: `download-pdf` (`operations[0]`)

Requires an empty, non-symlink existing directory passed out-of-band via
`--artifact-dir`. Never place any filesystem path inside request JSON. Defaults
to `provider: "auto"` and `renderMode: "http"` against public Google Patents
pages, falling back to a configured API key only if needed.

```json
{
  "schemaVersion": "tiangong.data.run-request.v1",
  "capabilityId": "google-patents.patents",
  "capabilityVersion": "<describe.manifest.capabilityVersion>",
  "operationId": "download-pdf",
  "operationVersion": "<describe.manifest.operations[0].operationVersion>",
  "input": {
    "patentIds": ["CN112574829B"],
    "language": "en",
    "provider": "auto",
    "renderMode": "http",
    "maxFiles": 1,
    "maxTotalBytes": 25000000
  }
}
```

```bash
tiangong-ai data run google-patents.patents download-pdf \
  --input /absolute/path/to/download-request.json \
  --artifact-dir /absolute/path/to/empty-artifact-directory \
  --json
```

### Operation 2: `fetch-details` (`operations[1]`)

Retrieves normalized claims, full specification description text, citations,
classifications, family links, and PDF/figure URLs. Defaults to `provider: "auto"`
with fast `renderMode: "http"` over public HTML microdata; set
`"renderMode": "browser"` for headless Chromium rendering, or pin `"web"` /
`"searchapi"` / `"serpapi"`.

```json
{
  "schemaVersion": "tiangong.data.run-request.v1",
  "capabilityId": "google-patents.patents",
  "capabilityVersion": "<describe.manifest.capabilityVersion>",
  "operationId": "fetch-details",
  "operationVersion": "<describe.manifest.operations[1].operationVersion>",
  "input": {
    "patentId": "CN112574829B",
    "language": "en",
    "provider": "auto",
    "renderMode": "http",
    "includeDescription": true,
    "maxDescriptionChars": 200000
  }
}
```

```bash
tiangong-ai data run google-patents.patents fetch-details \
  --input /absolute/path/to/details-request.json --json
```

### Operation 3: `search` (`operations[2]`)

Defaults to `provider: "auto"`, running direct local Chromium rendering
(`--headless=new --dump-dom`) first and falling back to a configured
`SEARCHAPI_API_KEY` or `SERPAPI_API_KEY` if no browser is available or Google
Patents returns a traffic challenge. Pin `provider: "web"` to disallow paid API
calls, or `"searchapi"` / `"serpapi"` to force an API gateway. Filter `language`
uses uppercase names (`ENGLISH`, `CHINESE`, `GERMAN`, etc.).

```json
{
  "schemaVersion": "tiangong.data.run-request.v1",
  "capabilityId": "google-patents.patents",
  "capabilityVersion": "<describe.manifest.capabilityVersion>",
  "operationId": "search",
  "operationVersion": "<describe.manifest.operations[2].operationVersion>",
  "input": {
    "query": "nitrate solar salt purification",
    "provider": "auto",
    "country": ["CN", "US"],
    "language": "ENGLISH",
    "status": "GRANT",
    "patentType": "PATENT",
    "after": "publication:20180101",
    "sort": "new",
    "dups": "language",
    "page": 1,
    "pageSize": 10,
    "maxPages": 1,
    "renderWaitMs": 12000
  }
}
```

```bash
tiangong-ai data run google-patents.patents search \
  --input /absolute/path/to/search-request.json --json
```

## Compliance and result boundaries

- If Google Patents returns a traffic verification challenge and no optional API
  fallback key is configured, the CLI stops cleanly with `rate-limited`
  (`userActionRequired: true`). Never attempt CAPTCHA solving or stealth evasion.
- Bounded search hits are candidate evidence rather than exhaustive
  freedom-to-operate clearance.
- Scanned older patent PDFs pass structural checks without an embedded text
  layer; route scanned PDFs to an external OCR workflow when text is missing.
