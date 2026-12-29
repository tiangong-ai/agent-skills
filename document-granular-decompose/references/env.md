# Environment Variables

This skill reads these environment variables:

- `UNSTRUCTURED_API_BASE_URL` (required): Base URL of the asynchronous TianGong Unstructured gateway, for example `https://your-unstructured-host:7770`. Do not append `/mineru_with_images`, `/mineru`, or `/two_stage`.
- `UNSTRUCTURED_AUTH_TOKEN` (required): Gateway Bearer API key for `Authorization: Bearer <token>` (project-scoped policy on cluster gateways; separately configured Bearer auth on single-node deployments). Legacy synchronous-route tokens are rejected with HTTP 401.
- `UNSTRUCTURED_MODE` (optional): Default async workflow mode (`parse`, `two-stage`, or `images`; defaults to `parse`, matching the default newly created gateway project policy). Overridden by `--mode` (or explicit task endpoint in `--api-url`).
- `UNSTRUCTURED_TIER` (optional): Default MinerU parsing tier (`flash`, `basic`, `standard`, or `advanced`; defaults to `advanced`). Overridden by `--tier`.
- `UNSTRUCTURED_PRIORITY` (optional): Default queue priority (`normal` or `urgent`; defaults to `normal`). Overridden by `--priority`.

Example:

```bash
export UNSTRUCTURED_API_BASE_URL="https://your-unstructured-host:7770"
export UNSTRUCTURED_AUTH_TOKEN="your-gateway-bearer-api-key"
# Optional overrides (defaults: parse, advanced, normal)
# export UNSTRUCTURED_MODE="parse"
# export UNSTRUCTURED_TIER="advanced"
# export UNSTRUCTURED_PRIORITY="normal"
```
