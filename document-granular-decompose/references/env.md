# Environment Variables

This skill reads these environment variables:

- `UNSTRUCTURED_API_BASE_URL` (required): Base URL of the asynchronous TianGong Unstructured gateway, for example `https://your-unstructured-host:7770`. Do not append `/mineru_with_images`.
- `UNSTRUCTURED_AUTH_TOKEN` (required): Gateway Bearer API key for `Authorization: Bearer <token>`. Legacy synchronous-route tokens are rejected with HTTP 401.
- `UNSTRUCTURED_TIER` (optional): Default MinerU parsing tier (`flash`, `basic`, `standard`, or `advanced`; defaults to `advanced`). Overridden by `--tier`.
- `UNSTRUCTURED_PRIORITY` (optional): Default queue priority (`normal` or `urgent`; defaults to `normal`). Overridden by `--priority`.

Example:

```bash
export UNSTRUCTURED_API_BASE_URL="https://your-unstructured-host:7770"
export UNSTRUCTURED_AUTH_TOKEN="your-gateway-bearer-api-key"
# Optional overrides (defaults: advanced, normal)
# export UNSTRUCTURED_TIER="advanced"
# export UNSTRUCTURED_PRIORITY="normal"
```
