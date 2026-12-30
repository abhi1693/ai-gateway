# Validate a quote before accepting a model response

For the `extract` alias, the first model must return a quote from the supplied text. If the quote is missing or invented, the gateway tries the second model once.

Replace `a` and `b` with your provider account names and `small` and `large` with model IDs that support the specified reasoning efforts. Save the policy on the alias and [create a token](https://docs.wardnai.dev/api-gateway/access-control/manage-tokens/) with access to `extract`. Set `API_TOKEN` to that token.

```json
{
  "description": "Extract a verbatim quotation from the supplied record",
  "strategy": "failover",
  "targets": [
    {"connection": "a", "model": "small", "reasoning_effort": "low"},
    {"connection": "b", "model": "large", "reasoning_effort": "high"}
  ],
  "validate_output": true,
  "output_schema": {
    "type": "object",
    "properties": {"quote": {"type": "string", "minLength": 1, "maxLength": 500}},
    "required": ["quote"],
    "additionalProperties": false
  },
  "send_schema": true,
  "checks": [{"path": "/quote", "operator": "grounded_in", "source": "/text"}],
  "max_attempts": 2,
  "escalate_on": ["schema_mismatch", "check_failed"],
  "deadline_ms": 45000,
  "max_total_tokens": 20000
}
```

Send the same body to `POST /v1/chat/completions/validate` for preflight and to `POST /v1/chat/completions` for inference. The latter can incur charges.

```sh
curl -sS -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
  http://localhost:4501/v1/chat/completions/validate \
  -d '{"model":"extract","messages":[{"role":"user","content":"{\"text\":\"The meeting starts at noon.\"}"}]}'
```

Look for `"valid": true` in the preflight response. HTTP 200 alone does not tell you whether the request is valid.
