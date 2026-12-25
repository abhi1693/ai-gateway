import { CheckCheck, X } from "lucide-react";
import { Button, Icon, Textarea } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { Field } from "@/ui/molecules/fields";
import type { ChatDetail } from "@/lib/api/generated";
import type { Payload } from "@/components/playground/model";
import {
  tabs,
  type Tab,
  type SettingsProps,
  type MessagesProps,
} from "./options";
import { Metrics } from "./metrics";
import { Settings } from "./settings";
import { Messages } from "./messages";
import { JsonView } from "./json-view";
import { Frame } from "./frame";

type InspectorProps = MessagesProps &
  SettingsProps & {
    tab: Tab;
    select: (tab: Tab) => void;
    close: () => void;
    value: ChatDetail | null;
    request?: Payload;
    error: string;
    validation: Payload | null;
    validate: () => void;
    checking: boolean;
    raw: string | null;
    setRaw: (value: string | null) => void;
    canValidate: boolean;
  };

export function Inspector(props: InspectorProps) {
  const {
    tab,
    select,
    close,
    value,
    request,
    validation,
    validate,
    checking,
    raw,
    setRaw,
    error,
    canValidate,
  } = props;
  return (
    <Frame close={close}>
      <div className="pg-tabs">
        {tabs.map((name) => (
          <Button
            key={name}
            aria-pressed={name === tab}
            variant="quiet"
            onClick={() => select(name)}
          >
            {name}
          </Button>
        ))}
        <IconButton
          variant="quiet"
          icon={X}
          label="Close inspector"
          onClick={close}
        />
      </div>
      <div className="pg-inside" key={tab}>
        {(tab === "Settings" || tab === "Messages") && raw !== null ? (
          <p>
            JSON mode is active.{" "}
            <Button onClick={() => select("Request")}>Edit request</Button>
          </p>
        ) : null}
        {tab === "Settings" && raw === null && <Settings {...props} />}
        {tab === "Messages" && raw === null && <Messages {...props} />}
        {tab === "Request" && (
          <>
            <h3>
              POST /v1/{props.opts.responses ? "responses" : "chat/completions"}
            </h3>
            <small>
              The selected token’s permissions and limits apply. Copy includes
              inline files.
            </small>
            {raw !== null ? (
              <Field
                label="Request JSON"
                hint="Select the target in the toolbar. Omit model or use that same target."
              >
                {(fields) => (
                  <Textarea
                    {...fields}
                    className="pg-mono"
                    rows={14}
                    spellCheck={false}
                    value={raw}
                    disabled={props.busy}
                    onChange={(e) => setRaw(e.target.value)}
                  />
                )}
              </Field>
            ) : (
              request && <JsonView title="Next request" value={request} />
            )}
            {error && <p role="alert">{error}</p>}
            {!props.opts.responses && (
              <>
                <div className="pg-editor-tools">
                  <Button
                    disabled={props.busy}
                    onClick={() =>
                      setRaw(
                        raw !== null
                          ? null
                          : JSON.stringify(
                              request ?? { messages: [] },
                              null,
                              2,
                            ),
                      )
                    }
                  >
                    {raw !== null ? "Back to composer" : "Edit JSON"}
                  </Button>
                  <Button
                    disabled={!canValidate || checking}
                    onClick={validate}
                  >
                    <Icon icon={CheckCheck} />
                    {checking ? "Checking…" : "Validate"}
                  </Button>
                </div>
                <small>
                  Validate checks request compatibility without running
                  inference. Send from the composer.
                </small>
              </>
            )}
            {validation && <JsonView title="Validation" value={validation} />}
          </>
        )}
        {tab === "Response" &&
          (value ? (
            <>
              <Metrics value={value} details />
              {value.response && (
                <JsonView title="Response" value={value.response} />
              )}
              <JsonView title="Sent request" value={value.request} />
            </>
          ) : (
            <output className="status-block">
              Send a message to see the response, token usage and timing.
            </output>
          ))}
      </div>
    </Frame>
  );
}
