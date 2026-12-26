import { useEffect, useState } from "react";
import { ArrowDown, ArrowUp, Plus, Trash2, X } from "lucide-react";
import { draftRows } from "@/ui/draft-rows";
import { Button, Icon, Textarea } from "@/ui/atoms";
import { IconButton, Select } from "@/ui/molecules";
import { line, type Line, type Role } from "@/features/playground/model";
import type { MessagesProps } from "./options";

export function Messages({
  lines,
  change,
  focus,
  busy,
}: Readonly<MessagesProps>) {
  const [parts] = useState(draftRows);
  const [role, setRole] = useState<Role>("system");
  const [active, setActive] = useState(focus);
  useEffect(() => setActive(focus), [focus]);
  useEffect(() => {
    if (active) document.getElementById("pg-edit-" + active)?.focus();
  }, [active]);
  function move(index: number, offset: number) {
    const next = lines.slice();
    next.splice(index + offset, 0, ...next.splice(index, 1));
    change(next);
  }
  function edit(item: Line, patch: Partial<Line>) {
    change(
      lines.map((m) =>
        m.id === item.id ? { ...item, ...patch, originalParts: undefined } : m,
      ),
    );
  }
  const roles = (
    <>
      <option value="system">System</option>
      <option value="developer">Developer</option>
      <option value="user">User</option>
      <option value="assistant">Assistant</option>
    </>
  );
  return (
    <div className="pg-editor">
      <h3>Conversation context</h3>
      <small>
        Reorder or edit the messages for the next request. Saved turns stay
        unchanged. Empty messages are skipped.
      </small>
      {lines.map((m, i) => (
        <div key={m.id} className="pg-line-editor">
          <div className="pg-editor-tools">
            <Select
              aria-label={"Role for message " + (i + 1)}
              value={m.role}
              disabled={busy || !!m.parts?.length}
              onChange={(e) => edit(m, { role: e.target.value as Role })}
            >
              {roles}
            </Select>
            <IconButton
              variant="quiet"
              label={"Move message " + (i + 1) + " up"}
              icon={ArrowUp}
              disabled={busy || i === 0}
              onClick={() => move(i, -1)}
            />
            <IconButton
              variant="quiet"
              label={"Move message " + (i + 1) + " down"}
              icon={ArrowDown}
              disabled={busy || i === lines.length - 1}
              onClick={() => move(i, 1)}
            />
            <IconButton
              variant="quiet"
              label={"Remove message " + (i + 1)}
              icon={Trash2}
              disabled={busy}
              onClick={() => change(lines.filter((n) => n !== m))}
            />
          </div>
          {m.partial && (
            <small>
              Partial reply. Edit to include it in your next request.
            </small>
          )}
          <Textarea
            id={"pg-edit-" + m.id}
            aria-label={"Message " + (i + 1)}
            placeholder="Enter message content"
            value={m.text}
            rows={4}
            disabled={busy}
            onChange={(e) => edit(m, { text: e.target.value, partial: false })}
          />
          {m.parts?.map((p, j) => (
            <small key={parts.key(p)}>
              {p.file?.filename || p.type}
              <IconButton
                label={"Remove " + (p.file?.filename || p.type)}
                icon={X}
                variant="quiet"
                disabled={busy}
                onClick={() =>
                  edit(m, { parts: m.parts?.filter((_, n) => j !== n) })
                }
              />
            </small>
          ))}
        </div>
      ))}
      <div className="pg-editor-tools">
        <Select
          aria-label="New message role"
          disabled={busy}
          value={role}
          onChange={(e) => setRole(e.target.value as Role)}
        >
          {roles}
        </Select>
        <Button
          disabled={busy}
          onClick={() => {
            const m = line(role, "");
            change(
              role === "system" || role === "developer"
                ? [m, ...lines]
                : [...lines, m],
            );
            setActive(m.id);
          }}
        >
          <Icon icon={Plus} />
          Add message
        </Button>
      </div>
    </div>
  );
}
