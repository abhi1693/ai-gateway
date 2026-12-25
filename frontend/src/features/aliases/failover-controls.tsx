import type { Alias } from "@/lib/api/generated";
import { Fieldset, Label } from "@/ui/atoms";
import { Select } from "@/ui/molecules";
import { Checkbox } from "@/ui/molecules/fields";
import { automaticFailover, failoverMode } from "./policy";
import type { EditorProps } from "./controls";

type Condition = NonNullable<Alias["retry_on"]>[number];
const conditions: Record<Condition, string> = {
  connection_error: "Connection failures",
  server_error: "Server errors (5xx)",
  model_unavailable: "Unavailable models",
  upstream_failure: "Upstream failures (4xx)",
  empty_response: "Empty answers or streams",
};
const all = Object.keys(conditions) as Condition[];

export function FailoverControls({ alias, change }: Readonly<EditorProps>) {
  if (
    alias.targets.length === 1 &&
    !alias.targets[0].alias &&
    !alias.targets[0].catalog
  )
    return null;
  if (alias.strategy === "failover" && alias.require_primary) return null;
  const mode = failoverMode(alias);
  const selected = alias.retry_on ?? all;
  const customize = (values: Partial<Alias>) =>
    change({ retry_on: selected, ...values });
  return (
    <section className="alias-card">
      <h2>Failover</h2>
      <div className="alias-fields">
        <Label>
          Failover policy
          <Select
            value={mode}
            onChange={(event) => {
              const value = event.target.value;
              if (value === "automatic") change(automaticFailover);
              else if (value === "off") change({ failover_enabled: false });
              else customize({ failover_enabled: true });
            }}
          >
            <option value="automatic">Automatic</option>
            <option value="custom">Custom</option>
            <option value="off">Off</option>
          </Select>
        </Label>
        {mode !== "off" && (
          <Label>
            Maximum provider attempts
            <Select
              value={
                alias.failover_attempts ?? automaticFailover.failover_attempts
              }
              onChange={(e) =>
                customize({ failover_attempts: Number(e.target.value) })
              }
            >
              {[1, 2, 3, 4, 5, 6, 7].map((n) => (
                <option key={n} value={n}>
                  {n === 1 ? "1 · No retry" : String(n)}
                </option>
              ))}
            </Select>
          </Label>
        )}
      </div>
      {mode !== "off" && (
        <>
          <Fieldset legend="Try another target on">
            <div className="token-limits">
              <Checkbox
                checked={alias.retry_rate_limits !== false}
                onChange={(e) =>
                  customize({ retry_rate_limits: e.target.checked })
                }
              >
                Rate limits (429)
              </Checkbox>
              {all.map((key) => (
                <Checkbox
                  key={key}
                  checked={selected.includes(key)}
                  onChange={(e) =>
                    change({
                      retry_on: e.target.checked
                        ? [...selected, key]
                        : selected.filter((v) => v !== key),
                    })
                  }
                >
                  {conditions[key]}
                </Checkbox>
              ))}
            </div>
          </Fieldset>
          <Checkbox
            checked={alias.session_affinity !== false}
            onChange={(e) => customize({ session_affinity: e.target.checked })}
          >
            Keep conversations on the fallback
          </Checkbox>
          {(alias.failover_attempts ?? automaticFailover.failover_attempts) >
            1 && (
            <>
              <Checkbox
                checked={!!alias.retry_ambiguous}
                onChange={(e) =>
                  customize({ retry_ambiguous: e.target.checked })
                }
              >
                Retry timeouts and interrupted requests
              </Checkbox>
              {alias.retry_ambiguous && (
                <small>
                  The first provider may still finish and charge for the
                  request.
                </small>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
